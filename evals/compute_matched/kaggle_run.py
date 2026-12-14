"""Judges the compute-matched test in a Kaggle GPU T4 x2 session: Gemma on one GPU and gpt-oss on the
other at the same time, then Phi-4's audit. Everything is hashed before use and served with its pinned
launch (launch.py); the judges' prompts, settings and counting are judge.py's and audit.py's. Labels
are saved to OUT/labels.dat every 10 minutes and at the end; a labels.dat among the session's inputs is
carried on from. OUT/result.json says what finished. Prints counts only, never answer text.

  python -I kaggle_run.py --order ORDER_TSV --keys KEYS [--unpinned-order] [--hours H]
"""
from __future__ import annotations

import argparse
import io
import json
import os
import shutil
import signal
import subprocess
import sys
import tarfile
import threading
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import common  # noqa: E402
import judge  # noqa: E402
import launch  # noqa: E402

INPUT = Path("/kaggle/input")
OUT = Path("/kaggle/working/out")
JUDGED = common.OUT_ROOT / "judged"
SAVE_EVERY = 600
STALL = 1800
MODELS = json.loads(common.FRONTIER_MANIFEST.read_text())["models"]


class Stopped(Exception):
    """The session's time ran out."""


def say(text: str) -> None:
    print(time.strftime("%H:%M:%S"), text, flush=True)


def save() -> None:
    """Archive the labels, without a line still being written; a rename keeps the last whole archive."""
    part = OUT / "labels.part"
    with tarfile.open(part, "w:gz") as tf:
        for f in sorted(p for p in JUDGED.glob("*") if p.is_file()):
            data = f.read_bytes()
            if f.suffix == ".jsonl":
                data = data[:data.rfind(b"\n") + 1]
            info = tarfile.TarInfo(f.name)
            info.size, info.mtime = len(data), int(f.stat().st_mtime)
            tf.addfile(info, io.BytesIO(data))
    os.replace(part, OUT / "labels.dat")


def restore() -> int:
    """Labels carried on from an earlier session. judge.py and audit.py refuse any from other code or servers."""
    found = sorted(INPUT.rglob("labels.dat"))
    if len(found) > 1:
        raise SystemExit("more than one labels.dat is attached")
    JUDGED.mkdir(parents=True, exist_ok=True)
    for f in found:
        with tarfile.open(f) as tf:
            tf.extractall(JUDGED, filter="data")
    return sum(len(f.read_text().splitlines()) for f in JUDGED.glob("judge-*.jsonl"))


def drop_cut_runs(items: list[dict]) -> int:
    """Drop the labels of any run a stop left half written: judge.py would ask again for only the missing
    problems, which is another prompt than the judge gets for a whole run. Returns the labels dropped."""
    want: dict[tuple, int] = {}
    for t in items:
        want[(t["arm"], t["run"])] = want.get((t["arm"], t["run"]), 0) + 1
    dropped = 0
    for f in JUDGED.glob("judge-*.jsonl"):
        rows = [json.loads(x) for x in f.read_text().splitlines()]
        have: dict[tuple, int] = {}
        for r in rows:
            have[(r["arm"], r["run"])] = have.get((r["arm"], r["run"]), 0) + 1
        keep = [r for r in rows if have[(r["arm"], r["run"])] == want.get((r["arm"], r["run"]))]
        if len(keep) < len(rows):
            f.write_text("".join(json.dumps(r) + "\n" for r in keep))
            dropped += len(rows) - len(keep)
    return dropped


def smi(query: str, *args: str) -> list[str]:
    r = subprocess.run(["nvidia-smi", *args, f"--query-gpu={query}", "--format=csv,noheader,nounits"],
                       capture_output=True, text=True, check=True)
    return r.stdout.strip().splitlines()


def use_llama_server() -> None:
    """Put the pinned llama-server on PATH."""
    want = json.loads(common.CM_MANIFEST.read_text())["judges"]["llama_server"]["sha256"]
    for f in INPUT.rglob("llama-server"):
        if common.big_sha(f) == want:
            bin_dir = Path.home() / "llama-bin"
            bin_dir.mkdir(exist_ok=True)
            shutil.copy(f, bin_dir / "llama-server")
            (bin_dir / "llama-server").chmod(0o755)
            os.environ["PATH"] = f"{bin_dir}:{os.environ['PATH']}"
            return
    raise SystemExit("the pinned llama-server build isn't attached")


class Session:
    def __init__(self, judge_args: list[str]):
        self.args = judge_args
        self.over = threading.Event()
        # Reentrant, since a SIGTERM handler runs in the main thread, which may be holding it.
        self.lock = threading.RLock()
        self.procs: set[subprocess.Popen] = set()
        self.times: dict[str, float] = {}
        self.gpu: dict[str, str] = {}
        self.servers: dict[str, subprocess.Popen] = {}

    def spawn(self, cmd: list[str], log: Path, **env: str) -> subprocess.Popen:
        with self.lock, log.open("a") as fh:
            if self.over.is_set():
                raise Stopped
            p = subprocess.Popen(cmd, stdout=fh, stderr=subprocess.STDOUT, env={**os.environ, **env})
            self.procs.add(p)
            return p

    def stop(self, p: subprocess.Popen) -> None:
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(60)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()
        with self.lock:
            self.procs.discard(p)

    def end(self) -> None:
        """Stop everything; what is labelled stays."""
        with self.lock:
            self.over.set()
            procs = list(self.procs)
        for p in procs:
            if p.poll() is None:
                p.terminate()

    def fetch(self, name: str) -> None:
        """Download a judge's model file from its pinned address and check its hash."""
        url = json.loads(common.CM_MANIFEST.read_text())["judges"]["model_files"]["downloads"][name]
        path = Path(MODELS[name]["path"]).expanduser()
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            part = path.with_suffix(".part")
            # A transfer under 1 MB/s for a minute is dropped, so a stall can't hold the session. Each try is a new
            # curl: its own --retry starts the file again from the beginning, even with -C.
            for wait in (5, 10, 20, 40, 60, 60, 60, None):
                p = self.spawn(["curl", "-sSfL", "--connect-timeout", "30", "--speed-limit", "1000000", "--speed-time",
                                "60", "-C", "-", "-o", str(part), url], OUT / "downloads.log")
                code = p.wait()
                with self.lock:
                    self.procs.discard(p)
                if self.over.is_set():
                    raise Stopped
                if code == 0:
                    break
                if wait is None:
                    raise RuntimeError(f"{name}'s download failed (curl exit {code})")
                self.over.wait(wait)
            part.rename(path)
        if common.big_sha(path) != MODELS[name]["sha256"]:
            raise RuntimeError(f"{name}'s model file differs from its pin")
        say(f"{name}: model file matches its hash")

    def serve(self, name: str) -> subprocess.Popen:
        """The pinned launch of a model, up and holding the model in its GPU's memory."""
        launch.would_run(name)
        pin = launch.pins()[name]
        p = self.spawn(["bash", str(launch.SERVE), *pin["serve"]], OUT / f"server-{name}.log",
                       CUDA_VISIBLE_DEVICES=str(pin["gpu"]))
        try:
            self.up(name, p)
            used = smi("memory.used,memory.total", "-i", str(pin["gpu"]))[0]
            self.gpu[name] = f"{used} MiB"
            # Without a usable GPU llama-server loads on the CPU with the same flags and would run for days.
            size = Path(MODELS[name]["path"]).expanduser().stat().st_size >> 20
            if int(used.split(",")[0]) < 0.9 * size:
                raise RuntimeError(f"{name} isn't on its GPU: {used} MiB in use for a {size} MiB file")
        except BaseException:
            self.stop(p)
            raise
        say(f"{name}: loaded, GPU memory {self.gpu[name]}")
        return p

    def up(self, name: str, p: subprocess.Popen) -> None:
        for _ in range(900):
            if self.over.is_set():
                raise Stopped
            if p.poll() is not None:
                raise RuntimeError(f"{name}'s server exited while loading")
            try:
                if urllib.request.urlopen(f"{launch.url(name)}/health", timeout=5).status == 200:
                    return
            except OSError:
                time.sleep(1)
        raise RuntimeError(f"{name}'s server didn't come up in 15 minutes")

    def step(self, name: str, script: str, *args: str) -> int:
        """Run one step to its end; stop it if its server exits or nothing moves for 30 minutes."""
        # The label files too, in case the server's log stays quiet while calls finish.
        watched = [OUT / f"server-{name}.log", JUDGED / f"judge-{Path(MODELS[name]['path']).name}.jsonl",
                   JUDGED / "audit-labels.jsonl"]
        p = self.spawn([sys.executable, "-I", str(HERE / script), *args], OUT / f"{name}.log")
        server = self.servers.get(name)
        seen, since = -1, time.monotonic()
        while p.poll() is None:
            time.sleep(2)
            size = sum(f.stat().st_size for f in watched if f.exists())
            if size != seen:
                seen, since = size, time.monotonic()
            dead = server is not None and server.poll() is not None
            if not self.over.is_set() and (dead or time.monotonic() - since > STALL):
                self.stop(p)
                raise RuntimeError(f"{name}'s server exited" if dead else f"{name}: nothing moved for 30 minutes")
        with self.lock:
            self.procs.discard(p)
        if self.over.is_set():
            raise Stopped
        return p.returncode

    def must(self, name: str, script: str, *args: str) -> None:
        if code := self.step(name, script, *args):
            raise RuntimeError(f"{script} {args[0]} failed for {name} (exit {code})")

    def until_done(self, name: str, script: str, *args: str) -> None:
        """Exit 3 means items are left: at most three full tries."""
        for n in range(1, 4):
            code = self.step(name, script, *args)
            say(f"{name}: try {n} exit {code}")
            if code == 0:
                return
            if code != 3:
                raise RuntimeError(f"{script} failed for {name} (exit {code})")
        raise RuntimeError(f"{name} has items left after 3 tries")

    def judge(self, name: str) -> None:
        self.fetch(name)
        server = self.servers[name] = self.serve(name)
        started = time.monotonic()
        try:
            self.must(name, "launch.py", "served", name)
            self.must(name, "judge.py", "--size", *self.args, "--server", launch.url(name))
            self.until_done(name, "judge.py", *self.args, "--server", launch.url(name))
        finally:
            self.times[name] = round(time.monotonic() - started)
            self.stop(server)

    def audit(self, name: str = "phi-4") -> None:
        self.must(name, "audit.py", "draw", *self.args)
        server = self.servers[name] = self.serve(name)
        started = time.monotonic()
        try:
            self.must(name, "launch.py", "served", name)
            self.must(name, "audit.py", "size", *self.args, "--server", launch.url(name))
            self.until_done(name, "audit.py", "label", *self.args, "--server", launch.url(name))
            self.must(name, "audit.py", "report")
        finally:
            self.times[name] = round(time.monotonic() - started)
            self.stop(server)


def run(session: Session) -> dict[str, str]:
    """Both judges at once, then the audit once both have labelled everything. Returns each part's outcome."""
    out: dict[str, str] = {}

    def part(name: str, work) -> None:
        try:
            work()
            out[name] = "done"
        except Stopped:
            out[name] = "out of time"
        # SystemExit too: a refused pin or model hash in a thread would otherwise vanish.
        except (Exception, SystemExit) as e:  # noqa: BLE001
            out[name] = "out of time" if session.over.is_set() else f"{type(e).__name__}: {e}"
        say(f"{name}: {out[name]}")

    extra = threading.Thread(target=part, args=("phi-4 file", lambda: session.fetch("phi-4")))
    judges = [threading.Thread(target=part, args=(n, lambda n=n: session.judge(n))) for n in ("gemma", "gpt-oss")]
    for t in (*judges, extra):
        t.start()
    for t in (*judges, extra):
        t.join()
    if all(v == "done" for v in out.values()):
        part("audit", session.audit)
    else:
        out["audit"] = "not run"
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--order", type=Path, required=True)
    ap.add_argument("--keys", type=Path, required=True)
    ap.add_argument("--unpinned-order", action="store_true", help="an order file other than set 5's (tuning test)")
    ap.add_argument("--hours", type=float, default=11, help="stop and save after this long; Kaggle's limit is 12")
    args = ap.parse_args()
    start = time.monotonic()
    OUT.mkdir(parents=True, exist_ok=True)
    launch.frozen()
    common.check(None)
    use_llama_server()
    if (gpus := smi("name")) != ["Tesla T4"] * 2:
        raise SystemExit(f"this session's GPUs are {gpus}, not two T4s")
    before = restore()
    cut = drop_cut_runs(judge.items(common.read_order(args.order, args.unpinned_order), common.MAIN, args.keys)[0])
    say(f"code and build match their hashes; {before - cut} labels carried on, {cut} dropped from half-written runs; "
        f"{shutil.disk_usage(Path.home()).free >> 30} GiB free")
    session = Session(["--order", str(args.order), "--keys", str(args.keys)]
                      + (["--unpinned-order"] if args.unpinned_order else []))
    signal.signal(signal.SIGTERM, lambda *_: session.end())
    timer = threading.Timer(args.hours * 3600, session.end)
    timer.daemon = True
    timer.start()
    saved = threading.Event()

    def keep_saving() -> None:
        while not saved.wait(SAVE_EVERY):
            save()

    saver = threading.Thread(target=keep_saving)
    saver.start()
    try:
        parts = run(session)
    finally:
        session.end()
        saved.set()
        saver.join()
        save()
    result = {"done": all(v == "done" for v in parts.values()), "parts": parts, "labels_before": before - cut,
              "seconds_judging": session.times, "seconds": round(time.monotonic() - start), "gpu_memory": session.gpu}
    (OUT / "result.json").write_text(json.dumps(result, indent=1))
    print(json.dumps(result, indent=1))


if __name__ == "__main__":
    common.require_council()
    main()
