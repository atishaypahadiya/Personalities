"""Judges round two in a Kaggle GPU T4 x2 session with set 5's judges, prompts and audit: Gemma and gpt-oss each label
every run twice, pass 1 then pass 2 (judge.py's shuffle seed 20261209, then 20261215), into JUDGED/p1 and JUDGED/p2,
then Phi-4 audits 40 both-pass finds an arm into JUDGED/audit. Labels are saved to OUT/labels.dat every 10 minutes and
at the end, and a labels.dat among the inputs is carried on from. OUT/RESULT.json says whether every step worked; the
session ends normally either way. Prints counts only.

  python -I kaggle_judge2.py --order ORDER_TSV --keys KEYS [--hours H]
"""
from __future__ import annotations

import argparse
import io
import json
import os
import signal
import sys
import tarfile
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import cells  # noqa: E402
import round2  # noqa: E402

sys.path.insert(0, str(HERE.parents[1] / "kaggle"))
import memory_check  # noqa: E402

JUDGES = ("gemma", "gpt-oss")
PASSES = ("p1", "p2")


def save(kr) -> None:
    """Archive every label folder, without a line still being written; a rename keeps the last whole archive."""
    part = kr.OUT / "labels.part"
    with tarfile.open(part, "w:gz") as tf:
        for f in sorted(p for p in kr.JUDGED.rglob("*") if p.is_file()):
            data = f.read_bytes()
            if f.suffix == ".jsonl":
                data = data[:data.rfind(b"\n") + 1]
            info = tarfile.TarInfo(str(f.relative_to(kr.JUDGED)))
            info.size, info.mtime = len(data), int(f.stat().st_mtime)
            tf.addfile(info, io.BytesIO(data))
    os.replace(part, kr.OUT / "labels.dat")


def restore(kr) -> int:
    found = sorted(kr.INPUT.rglob("labels.dat"))
    if len(found) > 1:
        raise SystemExit("more than one labels.dat is attached")
    for d in (*PASSES, "audit"):
        (kr.JUDGED / d).mkdir(parents=True, exist_ok=True)
    for f in found:
        with tarfile.open(f) as tf:
            tf.extractall(kr.JUDGED, filter="data")
    return sum(len(f.read_text().splitlines()) for d in PASSES for f in (kr.JUDGED / d).glob("judge-*.jsonl"))


def drop_cut_runs(kr, items: list[dict]) -> int:
    """kaggle_run's rule in each pass's folder: a run a stop left half labelled is labelled again whole."""
    dropped, judged = 0, kr.JUDGED
    try:
        for d in PASSES:
            kr.JUDGED = judged / d
            dropped += kr.drop_cut_runs(items)
    finally:
        kr.JUDGED = judged
    return dropped


def run_step(session, kr, name: str, script: str, *rest: str) -> int:
    """kaggle_run's step, watching the label files in the pass and audit folders, where set 5's looks
    only at the top folder."""
    which, script = script.split(":")
    model = Path(kr.MODELS[name]["path"]).name
    watched = [kr.OUT / f"server-{name}.log", kr.JUDGED / "audit" / "audit-labels.jsonl",
               *(kr.JUDGED / d / f"judge-{model}.jsonl" for d in PASSES)]
    p = session.spawn([sys.executable, "-I", str(HERE / "with_round2.py"), which, script, *rest],
                         kr.OUT / f"{name}.log")
    server = session.servers.get(name)
    seen, since = -1, kr.time.monotonic()
    while p.poll() is None:
        kr.time.sleep(2)
        size = sum(f.stat().st_size for f in watched if f.exists())
        if size != seen:
            seen, since = size, kr.time.monotonic()
        dead = server is not None and server.poll() is not None
        if not session.over.is_set() and (dead or kr.time.monotonic() - since > kr.STALL):
            session.stop(p)
            raise RuntimeError(f"{name}'s server exited" if dead else f"{name}: nothing moved for 30 minutes")
    with session.lock:
        session.procs.discard(p)
    if session.over.is_set():
        raise kr.Stopped
    return p.returncode


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--order", type=Path, required=True)
    ap.add_argument("--keys", type=Path, required=True)
    ap.add_argument("--hours", type=float, default=9, help="stop and save after this long")
    ap.add_argument("--allow-unlabelled", action="store_true",
                    help="draw the audit though items stay unlabelled after every retry (a resumed session)")
    args = ap.parse_args()
    round2.setup(args.order)
    import kaggle_run as kr
    kr.OUT.mkdir(parents=True, exist_ok=True)
    result: dict = {"ok": False, "step": "setup", "error": "stopped before its first step ended"}

    def write() -> None:
        (kr.OUT / "RESULT.json").write_text(json.dumps(result, indent=1))
    write()
    try:
        judge_all(args, kr, result)
    except BaseException as e:
        result.update(ok=False, error=f"{type(e).__name__}: {e}"[:500])
        raise
    finally:
        write()
        print(json.dumps(result, indent=1))


def judge_all(args: argparse.Namespace, kr, result: dict) -> None:
    import judge
    common, launch = cells.common, kr.launch
    base = ["--order", str(args.order), "--keys", str(args.keys), "--unpinned-order"]

    audit_as = "audit-any" if args.allow_unlabelled else "audit"

    def out(d: str) -> list[str]:
        return [*base, "--out", str(kr.JUDGED / d)]

    class Session(kr.Session):
        def step(self, name: str, script: str, *rest: str) -> int:
            return run_step(self, kr, name, script, *rest)

        def judge(self, name: str) -> None:
            self.fetch(name)
            server = self.servers[name] = self.serve(name)
            started = kr.time.monotonic()
            try:
                self.must(name, "1:launch.py", "served", name)
                for n, d in enumerate(PASSES, 1):
                    self.must(name, f"{n}:judge.py", "--size", *out(d), "--server", launch.url(name))
                    try:
                        self.until_done(name, f"{n}:judge.py", *out(d), "--server", launch.url(name))
                    except RuntimeError as e:
                        # The amendment leaves an item unlabelled once its calls fail set 5's retries, so the other
                        # pass still runs; the session reports it, and the audit waits unless told otherwise.
                        if not str(e).endswith("items left after 3 tries"):
                            raise
                        left[f"{name} pass {n}"] = "items left after 3 tries"
                    kr.say(f"{name}: pass {n} ended")
            finally:
                self.times[name] = round(kr.time.monotonic() - started)
                self.stop(server)

        def audit(self, name: str = "phi-4") -> None:
            self.must(name, f"{audit_as}:audit.py", "draw", *out("audit"))
            server = self.servers[name] = self.serve(name)
            started = kr.time.monotonic()
            try:
                self.must(name, "1:launch.py", "served", name)
                self.must(name, f"{audit_as}:audit.py", "size", *out("audit"), "--server", launch.url(name))
                self.until_done(name, f"{audit_as}:audit.py", "label", *out("audit"), "--server", launch.url(name))
                self.must(name, f"{audit_as}:audit.py", "report", *out("audit"))
            finally:
                self.times[name] = round(kr.time.monotonic() - started)
                self.stop(server)

    launch.frozen()
    common.check(None)
    kr.use_llama_server()
    if (gpus := kr.smi("name")) != ["Tesla T4"] * 2:
        raise SystemExit(f"this session's GPUs are {gpus}, not two T4s")
    rows = common.read_order(args.order, unpinned=True)
    items = judge.items(rows, common.MAIN, args.keys)[0]
    before = restore(kr)
    cut = drop_cut_runs(kr, items)
    kr.say(f"{len(items)} items in {len(common.ARMS)} arms, judged twice; {before - cut} labels carried on")
    session = Session(base)
    signal.signal(signal.SIGTERM, lambda *_: session.end())
    timer = threading.Timer(args.hours * 3600, session.end)
    timer.daemon = True
    timer.start()
    saved, parts, left = threading.Event(), {}, {}

    def part(name: str, work) -> None:
        try:
            work()
            parts[name] = "done"
        # SystemExit too: a refused pin or model hash in a thread would otherwise vanish.
        except (Exception, SystemExit) as e:  # noqa: BLE001
            parts[name] = "out of time" if session.over.is_set() else f"{type(e).__name__}: {e}"
        kr.say(f"{name}: {parts[name]}")

    def together(what: str, work) -> bool:
        threads = [threading.Thread(target=part, args=(f"{what} {n}", lambda n=n: work(n))) for n in JUDGES]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return all(parts[f"{what} {n}"] == "done" for n in JUDGES)

    def keep_saving() -> None:
        while not saved.wait(kr.SAVE_EVERY):
            try:
                save(kr)
            except Exception as e:  # noqa: BLE001 - one failed save must not stop the later ones
                kr.say(f"save failed, tried again in {kr.SAVE_EVERY} s: {type(e).__name__}: {e}")

    def room(names: tuple[str, ...]) -> None:
        pins = launch.pins()
        kr.say(memory_check.require_room({pins[n]["gpu"]: launch.would_run(n) for n in names}))

    saver = threading.Thread(target=keep_saving, daemon=True)
    saver.start()
    watch = memory_check.Watch(session.end)
    result["step"] = "judging"
    try:
        # The sizes are read from the files, so all three are here before any is loaded.
        if together("fetch", session.fetch):
            part("fetch phi-4", lambda: session.fetch("phi-4"))
            part("memory", lambda: room(JUDGES))
            if parts["memory"] == "done" and parts["fetch phi-4"] == "done":
                with watch:
                    if together("judge", session.judge):
                        result["step"] = "audit"
                        part("memory phi-4", lambda: room(("phi-4",)))
                        if parts["memory phi-4"] == "done":
                            part("audit", session.audit)
    finally:
        session.end()
        saved.set()
        saver.join()
        result["step"] = "saving the labels"
        save(kr)
    if watch.low:
        parts["memory"] = f"system RAM fell to {watch.lowest} MiB, so the judges were stopped"
    failed = {k: v for k, v in parts.items() if v not in ("done", "out of time")}
    result.clear()
    # Items left after every retry stay unlabelled under the amendment, so they're reported apart, not as a failure.
    result.update({"ok": not failed, "left": left, "unfinished": [k for k, v in parts.items() if v == "out of time"], "parts": parts,
                   "seconds_judging": session.times, "gpu_memory": session.gpu, "ram_lowest_mib": watch.lowest})
    if failed:
        result["step"], result["error"] = next(iter(failed.items()))


if __name__ == "__main__":
    cells.common.require_council()
    main()
