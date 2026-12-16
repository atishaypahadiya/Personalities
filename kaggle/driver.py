"""Run one seed of a planned eval on a second machine, keeping its run
folders safe in a private Kaggle dataset so a session that times out loses
at most one push interval. With --no-upload the archive is only kept in the
staging folder, which is the session's output, and the Mac pulls it from there.

Each (eval, seed) chunk has its own dataset, so a push never overwrites
another chunk's runs. A new session restores the chunk from its dataset,
attached as a notebook input, and the council carries on with --resume.

Standard library only: Kaggle's system Python runs this; the council itself
runs under uv in the code folder.
"""

import argparse
import json
import os
import shutil
import signal
import subprocess
import sys
import tarfile
import threading
import time
from pathlib import Path


def chunk_slug(prefix: str, eval_name: str, seed: int) -> str:
    slug = f"{prefix}-{eval_name}-s{seed}".lower()
    # Kaggle caps slugs at 50; cutting one would drop the seed and send every seed's runs to one dataset.
    if len(slug) > 50:
        raise SystemExit(f"{slug} is over Kaggle's 50 characters: use a shorter eval name or --prefix")
    return slug


def chunk_jobs(eval_dir: Path, seed: int) -> list[str]:
    plan = json.loads((eval_dir / "eval.json").read_text())
    return [j["name"] for j in plan["jobs"] if j["seed"] == seed]


# council/eval.py's PANEL_FAILED: a panel the recruiter refused is a finished result.
PANEL_FAILED = "panel-failed.json"


def done(run_dir: Path) -> bool:
    if (run_dir / PANEL_FAILED).exists():
        return True
    try:
        return json.loads((run_dir / "run.json").read_text()).get("status") == "done"
    except (OSError, ValueError):
        return False


def runs_in(path: Path) -> int:
    """Finished-looking runs in a chunk's archive, or in the folder Kaggle unpacked it into."""
    if path.is_dir():
        return sum(1 for _ in path.glob("*/run.json")) + sum(1 for _ in path.glob(f"*/{PANEL_FAILED}"))
    try:
        with tarfile.open(path) as tf:
            return sum(m.name.endswith(("/run.json", f"/{PANEL_FAILED}")) for m in tf.getmembers())
    except (OSError, EOFError, tarfile.TarError):
        return -1


def against_plan(meta: dict, plan: dict) -> bool:
    """A copy of council.provenance.against_plan: this file runs before the council code is unpacked."""
    return (bool(meta.get("round_one_only")) != bool(plan.get("round_one"))
            or meta.get("round1_seeds", "position") != plan.get("round1_seeds", "position")
            or bool(meta.get("no_map")) != bool(plan.get("no_map"))
            or plan.get("cross_cap") is not None
            and (meta.get("cross_cap", 4) if meta.get("cross_review", True) else 0) != plan["cross_cap"]
            or bool(plan.get("findings"))
            and {s.get("shape") for s in meta.get("seats", [])} != {f"open{plan['findings']}"}
            or bool(plan.get("reuse"))
            and (meta.get("reused") or {}).get("from", "").split("/")[0] != plan["reuse"]["from"])


def reuse_order(lanes: dict[int, list[tuple[str, int]]], plans: dict[str, dict]) -> str | None:
    """Why some lane would reach an eval before the one whose answers it reuses."""
    for chunks in lanes.values():
        for i, (name, seed) in enumerate(chunks):
            src = (plans[name].get("reuse") or {}).get("from")
            # The other lane's copy may still be running, so an earlier chunk of this lane is the only safe source.
            if src and (src, seed) not in chunks[:i]:
                return f"{name} seed {seed} reuses {src}, which must come before it in the same lane"
    return None


def attached(inputs: Path, slug: str) -> list[Path]:
    """A chunk's saved archives among the session's inputs, packed or as the folder Kaggle unpacked."""
    if not inputs.is_dir():
        return []
    return sorted(inputs.rglob(f"{slug}.tar.gz")) + sorted(
        d for d in inputs.rglob(slug) if d.is_dir() and (d / "eval.json").exists())


def unattached_source(lanes: dict[int, list[tuple[str, int]]], plans: dict[str, dict], inputs: Path,
                      prefix: str = "council-runs") -> str | None:
    """A source eval whose saved runs weren't attached although a cell built on them was."""
    # Its runs would be made again, and every cell built on the old ones with them.
    def saved(name: str, seed: int) -> bool:
        return any(runs_in(p) > 0 for p in attached(inputs, chunk_slug(prefix, name, seed)))
    for name, seed in (c for chunks in lanes.values() for c in chunks):
        src = (plans[name].get("reuse") or {}).get("from")
        if src and saved(name, seed) and not saved(src, seed):
            return (f"{name} seed {seed} has saved runs attached but its source {src} doesn't: attach that chunk's dataset "
                    f"or its session's output, or detach {name}'s")
    return None


# A copy of council/eval.py's REUSE: this file runs before the council code is unpacked.
REUSED = {"facts": ("leads",), "round1": ("leads", "round1")}


def reuse_differs(run_dir: Path, plan: dict, runs: Path) -> bool:
    """Whether a run's copied answers aren't the ones its source run holds now."""
    # The record names only the source, which still matches after the source ran again and answered differently.
    if not plan.get("reuse") or (run_dir / PANEL_FAILED).exists():
        return False
    src = runs / plan["reuse"]["from"] / run_dir.name
    if not done(src):
        return True

    def files(d: Path) -> dict[str, bytes]:
        return {f"{s}/{f.name}": f.read_bytes() for s in REUSED[plan["reuse"]["stage"]] for f in (d / s).glob("*.json")}
    return files(run_dir) != files(src)


def gate_problem(eval_dir: Path, seed: int) -> str | None:
    """What a session's first chunk shows is wrong with open lists on this server, before the rest is spent on it."""
    plan = json.loads((eval_dir / "eval.json").read_text())
    sizes = []
    for name in chunk_jobs(eval_dir, seed):
        run = eval_dir / name
        if not done(run) or not (run / "run.json").exists():
            return f"{name} didn't finish"
        stages = json.loads((run / "run.json").read_text())["stages"]
        if "chairman" not in stages:
            return f"{name}: no chairman ran, so its prompt wasn't tried"
        if stages["chairman"].get("work_cut"):
            return f"{name}: the work was cut to fit the chairman's prompt"
        sizes += [len(json.loads(f.read_text())["result"]["content"]) for f in (run / "round1").glob("*.json")]
    if plan.get("findings") and max(sizes, default=0) <= 1:
        return "no seat wrote more than one point, so the server may not offer the rest of the list"
    if plan.get("findings") and min(sizes) >= plan["findings"]:
        return f"every seat wrote all {plan['findings']} points, so the list may not be able to stop early"
    return None


def restore(inputs: Path, slug: str, eval_dir: Path, seed: int) -> int:
    """Unpack the chunk's last push, keeping any run already finished here. Returns runs restored."""
    found = attached(inputs, slug)
    if not found:
        return 0
    names = set(chunk_jobs(eval_dir, seed)) | {"sources"}
    tmp = eval_dir.parent / f".restore-{slug}"
    shutil.rmtree(tmp, ignore_errors=True)
    # A session's output and a runs dataset can both be attached; the copy holding more runs is the newer.
    best = max(found, key=runs_in)
    if best.is_dir():
        shutil.copytree(best, tmp)
    else:
        with tarfile.open(best) as tf:
            tf.extractall(tmp, filter="data")
    plan = json.loads((eval_dir / "eval.json").read_text())
    n = 0
    for d in sorted(tmp.iterdir()):
        if d.name not in names:
            continue
        target = eval_dir / d.name
        if d.name == "sources":
            shutil.copytree(d, target, dirs_exist_ok=True)
            continue
        if done(target):
            continue
        # A run an older bundle made against the plan's settings is not restored, so this
        # session runs it again; the Mac's pull leaves the same runs out.
        if (d / "run.json").exists() and against_plan(json.loads((d / "run.json").read_text()), plan):
            print(f"restore left out {d.name}: it ran against the plan (settings or seed scheme)", flush=True)
            continue
        if done(d) and reuse_differs(d, plan, eval_dir.parent):
            print(f"restore left out {d.name}: its reused answers aren't its source's", flush=True)
            continue
        shutil.rmtree(target, ignore_errors=True)
        shutil.move(str(d), target)
        n += done(target)
    shutil.rmtree(tmp, ignore_errors=True)
    return n


class Pusher:
    def __init__(self, kaggle: str, user: str, slug: str, eval_dir: Path, seed: int, staging: Path, every: float,
                 upload: bool = True):
        self.kaggle, self.dataset, self.slug, self.upload = kaggle, f"{user}/{slug}", slug, upload
        self.eval_dir, self.seed, self.staging, self.every = eval_dir, seed, staging, every
        self.pushed_done: int | None = None
        self.exists: bool | None = None
        self.stop = threading.Event()
        self.lock = threading.Lock()

    def count_done(self) -> int:
        return sum(done(self.eval_dir / n) for n in chunk_jobs(self.eval_dir, self.seed))

    def push(self, final: bool = False) -> bool:
        with self.lock:
            n = self.count_done()
            if n == self.pushed_done and not final:
                return False
            self.staging.mkdir(parents=True, exist_ok=True)
            tarball = self.staging / f"{self.slug}.tar.gz"
            for f in self.staging.iterdir():
                if f != tarball:
                    f.unlink()
            (self.staging / "dataset-metadata.json").write_text(json.dumps({
                "title": self.slug[:50], "id": self.dataset, "licenses": [{"name": "other"}]}))
            # Only finished runs: one still being written could be caught half-saved,
            # and an unfinished run simply starts again in the next session.
            names = [j for j in chunk_jobs(self.eval_dir, self.seed) if done(self.eval_dir / j)]
            names += ["sources", "eval.json"]
            # Written aside and renamed, so a session killed mid-write still holds the last whole archive,
            # which is all there is when nothing is uploaded.
            part = self.staging / f"{self.slug}.part"
            with tarfile.open(part, "w:gz") as tf:
                for name in names:
                    p = self.eval_dir / name
                    if p.exists():
                        tf.add(p, arcname=name)
            os.replace(part, tarball)
            if not self.upload:
                self.pushed_done = n
                print(f"push    {n} runs done -> {tarball} (not uploaded)", flush=True)
                return True
            if self.exists is None:
                try:
                    self.exists = subprocess.run([self.kaggle, "datasets", "status", self.dataset],
                                                 capture_output=True, text=True, timeout=600).returncode == 0
                except subprocess.TimeoutExpired:
                    print("push    status check timed out; will try again", flush=True)
                    return False
            # Datasets are created private; a version replaces every file, which is
            # why each chunk has a dataset of its own.
            cmd = ([self.kaggle, "datasets", "version", "-p", str(self.staging), "-m", f"{n} runs done", "-q"]
                   if self.exists else [self.kaggle, "datasets", "create", "-p", str(self.staging), "-q"])
            # Bounded, since the final push ignores SIGTERM and a hung upload would hold the lane past the time limit.
            try:
                r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
            except subprocess.TimeoutExpired:
                r = None
            if r is None or r.returncode != 0:
                # A create that failed or timed out may still have made the dataset, so check again next time.
                self.exists = None
                why = "timed out" if r is None else r.stderr.strip()[:200]
                print(f"push    failed ({why}); will try again", flush=True)
                return False
            self.exists, self.pushed_done = True, n
            print(f"push    {n} runs done -> {self.dataset}", flush=True)
            return True

    def loop(self):
        while not self.stop.wait(self.every):
            # One failed save (a full disk, say) mustn't end the saves after it.
            try:
                self.push()
            except Exception as e:
                print(f"push    failed ({type(e).__name__}); will try again", flush=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--code", type=Path, required=True, help="the council code folder (from the bundle)")
    ap.add_argument("--eval", required=True, help="the eval folder's name under runs/")
    ap.add_argument("--seed", type=int, required=True)
    ap.add_argument("--user", required=True, help="the Kaggle user that owns the runs datasets")
    ap.add_argument("--prefix", default="council-runs")
    ap.add_argument("--inputs", type=Path, default=Path("/kaggle/input"))
    ap.add_argument("--staging", type=Path, default=Path("/kaggle/working/push"))
    ap.add_argument("--server", default="http://127.0.0.1:8080")
    ap.add_argument("--every", type=float, default=900, help="seconds between pushes")
    ap.add_argument("--kaggle", default="kaggle", help="the Kaggle CLI")
    ap.add_argument("--no-upload", action="store_true",
                    help="keep each archive in --staging only (no Kaggle token in the session)")
    ap.add_argument("--command", help="what runs the chunk (default: council eval --resume ... --seed ...)")
    args = ap.parse_args()

    eval_dir = args.code / "runs" / args.eval
    if not (eval_dir / "eval.json").exists():
        print(f"no plan at {eval_dir / 'eval.json'}", file=sys.stderr)
        return 2
    slug = chunk_slug(args.prefix, args.eval, args.seed)
    print(f"restore {restore(args.inputs, slug, eval_dir, args.seed)} finished runs from {slug}", flush=True)
    pusher = Pusher(args.kaggle, args.user, slug, eval_dir, args.seed, args.staging / slug, args.every,
                    upload=not args.no_upload)
    thread = threading.Thread(target=pusher.loop, daemon=True)
    thread.start()
    cmd = (args.command.split() if args.command else
           ["uv", "run", "council", "eval", "--resume", str(eval_dir), "--seed", str(args.seed),
            "--server", args.server])
    # The notebook ends a lane with SIGTERM before Kaggle's time limit; the last archive must still be written.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))
    try:
        code = subprocess.run(cmd, cwd=args.code, env={**os.environ, "PYTHONUNBUFFERED": "1"}).returncode
    finally:
        # A second signal here would cut the last archive short and leave the one before it.
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        pusher.stop.set()
        thread.join()
        pusher.push(final=True)
    left = [n for n in chunk_jobs(eval_dir, args.seed) if not done(eval_dir / n)]
    print(f"chunk   {len(chunk_jobs(eval_dir, args.seed)) - len(left)} of {len(chunk_jobs(eval_dir, args.seed))} "
          f"runs done" + (f"; run this again to finish {len(left)}" if left else ""), flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
