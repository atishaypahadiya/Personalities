"""The rest of round two on the Mac (amendment of 16 December): one model at a time, each loaded only once its
estimated size plus 1 GiB fits in free memory with at least 40% free (waiting up to 30 minutes). A logger writes free
memory and swap every 10 seconds, and free memory under 4% for 15 seconds stops the server and the run. A model that
doesn't load stops the run; no smaller settings are tried. LOG/RESULT.json says how it went.

  python -I mac_run2.py generate --code MAIN --commit SHA --chunks EVAL:SEED,... --log LOG
  python -I mac_run2.py judge --order ORDER_TSV --keys KEYS --out JUDGED --log LOG [--allow-unlabelled]

generate resumes planned evals with Qwen served as on Kaggle less the T4-only flags, with set 5's cap of 8 context
checkpoints per slot. judge runs from an unpacked judging bundle: both judges' two passes, then the Phi-4 audit.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

HERE = Path(__file__).resolve().parent
MARGIN_MIB, MIN_FREE_PCT, ROOM_WAIT = 1024, 40, 1800
LOW_PCT, LOW_SECONDS = 4, 15
STALL, UP_WAIT = 1800, 900
# The commit the Kaggle sessions' llama-server was built from.
LLAMA_COMMIT = "b1b770d90"
FIT_LINE = re.compile(r"^\S+ (\d+) (\d+) (\d+)\s*$", re.M)
QWEN = ["--model", "~/models/Qwen3.5-9B-Q6_K.gguf", "--slots", "4", "--port", "8080", "--", "--ctx-checkpoints", "8"]
# Measured for Qwen on this Mac before set 5 (its launch pin); the judges run with no checkpoints.
CHECKPOINT_MIB = 50.25


class Refused(Exception):
    """A model didn't load, or the memory guard stopped the run."""


def sysctl(name: str) -> int:
    return int(subprocess.check_output(["sysctl", "-n", name]))


def need_mib(argv: list[str]) -> dict[str, int]:
    """MiB of weights, context, compute buffers and context checkpoints that a llama-server command asks for."""
    opts = dict(zip(argv, argv[1:]))
    slots, ctx = int(opts["-np"]), int(opts["--kv-unified-per-slot"])
    if "--ctx-checkpoints" not in opts:
        raise SystemExit("--ctx-checkpoints isn't set, so the checkpoints' memory is unknown")
    checkpoints = slots * int(opts["--ctx-checkpoints"])
    # The unified pool lies between one cache per slot and a single stream; each part takes the larger figure.
    cases = []
    for streams in (slots, 1):
        r = subprocess.run(["llama-fit-params", "-m", opts["-m"], "-c", str(slots * ctx), "-np", str(streams),
                            "--fit-print", "on"], capture_output=True, text=True, timeout=300)
        rows = [tuple(map(int, m)) for m in FIT_LINE.findall(r.stdout)]
        if r.returncode or not rows:
            raise SystemExit(f"llama-fit-params gave no estimate (exit {r.returncode})")
        cases.append([sum(col) for col in zip(*rows)])
    weights, context, compute = (max(part) for part in zip(*cases))
    return {"weights": weights, "context": context, "compute": compute,
            "checkpoints": round(checkpoints * CHECKPOINT_MIB)}


def room(name: str, argv: list[str], wait: float = ROOM_WAIT) -> str:
    need = need_mib(argv)
    total, want = sysctl("hw.memsize") >> 20, sum(need.values()) + MARGIN_MIB
    asks = f"needs {want} MiB ({', '.join(f'{k} {v}' for k, v in need.items())}, margin {MARGIN_MIB})"
    start = time.monotonic()
    while True:
        pct = sysctl("kern.memorystatus_level")
        free, waited = total * pct // 100, round(time.monotonic() - start)
        if pct >= MIN_FREE_PCT and free >= want:
            return f"{name} fits: {asks}; free {free} MiB ({pct}%) after {waited} s"
        if want > total or waited >= wait:
            raise Refused(f"{name} refused: {asks}; free {free} MiB ({pct}%) after {waited} s")
        time.sleep(5)


class Guard:
    """The memory logger and the low-memory stop, for as long as the run lasts, and no idle sleep meanwhile."""

    def __init__(self, log: Path):
        self.log, self.server, self.child = log, None, None
        self.tripped, self.done = threading.Event(), threading.Event()

    def say(self, text: str) -> None:
        line = f"{time.strftime('%F %T')} {text}"
        print(line, flush=True)
        with open(self.log / "run.log", "a") as fh:
            fh.write(line + "\n")

    def __enter__(self) -> Guard:
        self.awake = subprocess.Popen(["caffeinate", "-is", "-w", str(os.getpid())])
        for target in (self.logger, self.watchdog):
            threading.Thread(target=target, daemon=True).start()
        return self

    def __exit__(self, *exc) -> None:
        self.done.set()
        if self.child and self.child.poll() is None:
            self.child.kill()
        self.stop_server()
        self.awake.terminate()

    def logger(self) -> None:
        while not self.done.is_set():
            swap = subprocess.run(["sysctl", "-n", "vm.swapusage"], capture_output=True, text=True).stdout
            vm = subprocess.run(["vm_stat"], capture_output=True, text=True).stdout
            io = {k: v.strip(" .") for k, v in re.findall(r"^(Swapins|Swapouts):\s+(\d+)", vm, re.M)}
            used = re.search(r"used = (\S+)", swap)
            with open(self.log / "mem.log", "a") as fh:
                fh.write(f"{time.strftime('%F %T')} free_pct={sysctl('kern.memorystatus_level')} "
                         f"swap_used={used and used.group(1)} swapins={io.get('Swapins')} swapouts={io.get('Swapouts')}\n")
            self.done.wait(10)

    def watchdog(self) -> None:
        low = None
        while not self.done.is_set():
            try:
                pct = sysctl("kern.memorystatus_level")
            except (OSError, ValueError, subprocess.CalledProcessError):
                time.sleep(3)
                continue
            low = None if pct >= LOW_PCT else (low or time.monotonic())
            if low and time.monotonic() - low >= LOW_SECONDS:
                self.tripped.set()
                # KILL, since a swapping server can take minutes to act on TERM.
                for p in (self.server, self.child):
                    if p and p.poll() is None:
                        p.kill()
                self.say(f"low-memory stop: free memory under {LOW_PCT}% for {LOW_SECONDS} s (now {pct}%)")
                return
            time.sleep(3)

    def stop_server(self) -> None:
        if self.server and self.server.poll() is None:
            self.server.terminate()
            try:
                self.server.wait(60)
            except subprocess.TimeoutExpired:
                self.server.kill()
                self.server.wait(30)
        self.server = None

    def serve(self, name: str, serve_sh: Path, args: list[str], want: list[str] | None, port: int) -> list[str]:
        """Loads a model with serve.sh's arguments once it fits, and waits until it answers; a load that fails stops."""
        if env := sorted(k for k in os.environ if k.startswith("LLAMA_ARG_")):
            raise SystemExit(f"unset {', '.join(env)}: the pinned flags are the only ones allowed")
        version = subprocess.run(["llama-server", "--version"], capture_output=True, text=True)
        if f"commit {LLAMA_COMMIT}" not in version.stdout + version.stderr:
            raise SystemExit(f"llama-server isn't built from {LLAMA_COMMIT}, the Kaggle sessions' commit")
        r = subprocess.run(["bash", str(serve_sh), "--dry-run", *args], capture_output=True, text=True)
        argv = shlex.split(r.stdout)
        if r.returncode or (want is not None and argv != want):
            raise SystemExit(f"serve.sh would launch {name} with other flags than the pinned ones")
        self.stop_server()
        self.say(room(name, argv))
        if self.tripped.is_set():
            raise Refused("the low-memory stop has tripped")
        log = open(self.log / f"server-{name}.log", "a")
        self.server = subprocess.Popen(["bash", str(serve_sh), *args], stdout=log, stderr=subprocess.STDOUT,
                                       start_new_session=True)
        start = time.monotonic()
        while time.monotonic() - start < UP_WAIT:
            if self.server.poll() is not None or self.tripped.is_set():
                raise Refused(f"{name} didn't load (exit {self.server.returncode}); see server-{name}.log")
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=5) as resp:
                    if resp.status == 200:
                        self.say(f"{name} up after {round(time.monotonic() - start)} s")
                        return argv
            except OSError:
                pass
            time.sleep(5)
        raise Refused(f"{name} didn't answer within {UP_WAIT} s")

    def run(self, cmd: list, watched: list[Path], cwd: Path | None = None) -> int:
        """A step, stopped when neither the server's log nor its output has grown for 30 minutes."""
        def size() -> int:
            total = 0
            for w in watched:
                for f in [w] if w.is_file() else w.rglob("*"):
                    # council writes through temporary files and replaces folders, so a file can go between steps.
                    try:
                        total += f.stat().st_size if f.is_file() else 0
                    except FileNotFoundError:
                        pass
            return total
        with open(self.log / "steps.log", "a") as out:
            self.child = subprocess.Popen([str(c) for c in cmd], stdout=out, stderr=subprocess.STDOUT, cwd=cwd)
            seen, since = -1, time.monotonic()
            while self.child.poll() is None:
                time.sleep(5)
                if (now := size()) != seen:
                    seen, since = now, time.monotonic()
                if self.server is not None and self.server.poll() is not None:
                    self.child.kill()
                    raise Refused("the server exited during a step")
                if time.monotonic() - since > STALL:
                    self.child.kill()
                    raise RuntimeError("nothing moved for 30 minutes")
        if self.tripped.is_set():
            raise Refused("the low-memory stop has tripped")
        return self.child.returncode


def generate(args: argparse.Namespace, g: Guard, result: dict) -> None:
    code = args.code.resolve()
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=code, capture_output=True, text=True).stdout.strip()
    dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=code, capture_output=True,
                           text=True).stdout.strip()
    if head != args.commit or dirty:
        raise SystemExit(f"{code} isn't the generation code {args.commit} with nothing changed")
    chunks = [(e, int(s)) for e, s in (c.split(":") for c in args.chunks.split(","))]
    pin = json.loads((code / "evals" / "frontier-prompt-manifest.json").read_text())["models"]["qwen"]
    h = hashlib.sha256()
    with open(os.path.expanduser(pin["path"]), "rb") as fh:
        while block := fh.read(1 << 24):
            h.update(block)
    if h.hexdigest() != pin["sha256"]:
        raise SystemExit("Qwen's file differs from its pin")
    g.serve("qwen", code / "scripts" / "serve.sh", [os.path.expanduser(a) for a in QWEN], None, 8080)
    for e, seed in chunks:
        g.say(f"{e} s{seed}: resumed")
        exit_code = g.run([code / ".venv" / "bin" / "council", "eval", "--resume", code / "runs" / e, "--seed", seed,
                           "--server", "http://127.0.0.1:8080"], [g.log / "server-qwen.log", code / "runs" / e], code)
        result["chunks"][f"{e} s{seed}"] = exit_code
        g.say(f"{e} s{seed}: exit {exit_code}")
    result["ok"] = not any(result["chunks"].values())


def judge(args: argparse.Namespace, g: Guard, result: dict) -> None:
    sys.path.insert(0, str(HERE))
    import cells
    import round2
    round2.setup(args.order, mac=True)
    common, launch = cells.common, cells.launch
    common.require_council()
    launch.frozen()
    common.check(None)
    pins = launch.pins()
    import judge as set5_judge
    import kaggle_judge2
    import kaggle_run
    # As kaggle_judge2 does on resuming: a stop can cut a line or leave a run half labelled.
    kaggle_run.JUDGED = args.out
    for d in (*kaggle_judge2.PASSES, "audit"):
        (args.out / d).mkdir(parents=True, exist_ok=True)
    for f in args.out.rglob("*.jsonl"):
        if (data := f.read_bytes()) and not data.endswith(b"\n"):
            part = f.with_suffix(".part")
            part.write_bytes(data[:data.rfind(b"\n") + 1])
            os.replace(part, f)
    items = set5_judge.items(common.read_order(args.order, unpinned=True), common.MAIN, args.keys)[0]
    g.say(f"{len(items)} items, judged twice; {kaggle_judge2.drop_cut_runs(kaggle_run, items)} labels of cut runs dropped")
    wrap = [sys.executable, "-I", HERE / "with_round2.py", "--mac"]
    base = ["--order", args.order, "--keys", args.keys, "--unpinned-order"]
    audit_as = "audit-any" if args.allow_unlabelled else "audit"
    for name in ("gemma", "gpt-oss", "phi-4"):
        # Each is checked with nothing loaded, so a shortage shows now rather than hours in.
        g.say("before judging: " + room(name, launch.would_run(name)))

    def must(*cmd, watched=()) -> None:
        if code := g.run([*wrap, *cmd], [g.log / "steps.log", *watched]):
            raise RuntimeError(f"{' '.join(map(str, cmd[:3]))} failed (exit {code})")

    def until_done(*cmd, watched=()) -> bool:
        """Exit 3 means items are left: at most three full tries; False if items are still left after them."""
        for n in range(1, 4):
            code = g.run([*wrap, *cmd], [g.log / "steps.log", *watched])
            g.say(f"{' '.join(map(str, cmd[:2]))}: try {n} exit {code}")
            if code == 0:
                return True
            if code != 3:
                raise RuntimeError(f"{' '.join(map(str, cmd[:2]))} failed (exit {code})")
        return False

    def load(name: str) -> str:
        pin = pins[name]
        common.check(Path(pin["argv"][pin["argv"].index("-m") + 1]))
        url = launch.url(name)
        g.serve(name, launch.SERVE, pin["serve"], pin["argv"], int(url.rsplit(":", 1)[1]))
        must("1", "launch.py", "served", name, "--server", url)
        return url

    for name in ("gemma", "gpt-oss"):
        url = load(name)
        for n in (1, 2):
            out = args.out / f"p{n}"
            must(str(n), "judge.py", "--size", *base, "--out", out, "--server", url, watched=[out])
            if not until_done(str(n), "judge.py", *base, "--out", out, "--server", url,
                              watched=[g.log / f"server-{name}.log", out]):
                result["left"][f"{name} pass {n}"] = "items left after 3 tries"
            g.say(f"{name}: pass {n} ended")
        g.stop_server()
    if result["left"] and not args.allow_unlabelled:
        result["error"] = "items are left, so no audit is drawn"
        return
    audit = args.out / "audit"
    must(audit_as, "audit.py", "draw", *base, "--out", audit)
    url = load("phi-4")
    must(audit_as, "audit.py", "size", *base, "--out", audit, "--server", url)
    if not until_done(audit_as, "audit.py", "label", *base, "--out", audit, "--server", url,
                      watched=[g.log / "server-phi-4.log", audit]):
        raise RuntimeError("audit items left after 3 tries")
    must(audit_as, "audit.py", "report", *base, "--out", audit)
    g.stop_server()
    result["ok"] = True


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=("generate", "judge"))
    ap.add_argument("--log", type=Path, required=True)
    ap.add_argument("--code", type=Path)
    ap.add_argument("--commit")
    ap.add_argument("--chunks")
    ap.add_argument("--order", type=Path)
    ap.add_argument("--keys", type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--allow-unlabelled", action="store_true")
    args = ap.parse_args()
    need = ("code", "commit", "chunks") if args.step == "generate" else ("order", "keys", "out")
    if missing := [n for n in need if getattr(args, n) is None]:
        ap.error(f"{args.step} needs --{', --'.join(missing)}")
    args.log.mkdir(parents=True, exist_ok=True)
    result: dict = {"ok": False, "step": args.step, "chunks": {}, "left": {}}
    g = Guard(args.log)
    for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
        signal.signal(sig, lambda n, _: sys.exit(128 + n))
    started = time.monotonic()
    try:
        with g:
            (generate if args.step == "generate" else judge)(args, g, result)
    except (Exception, SystemExit) as e:  # noqa: BLE001 - every way out is written to RESULT.json
        result["error"] = f"{type(e).__name__}: {e}"[:500]
        result["refused"] = isinstance(e, Refused)
    finally:
        result["hours"] = round((time.monotonic() - started) / 3600, 2)
        result["low_memory_stop"] = g.tripped.is_set()
        (args.log / "RESULT.json").write_text(json.dumps(result, indent=1))
        g.say(f"RESULT {json.dumps(result)}")
    sys.exit(0 if result["ok"] else 1)


if __name__ == "__main__":
    main()
