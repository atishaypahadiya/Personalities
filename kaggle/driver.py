"""Run one seed of a planned eval on a second machine, keeping its run
folders safe in a private Kaggle dataset so a session that times out loses
at most one push interval.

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


def done(run_dir: Path) -> bool:
    try:
        return json.loads((run_dir / "run.json").read_text()).get("status") == "done"
    except (OSError, ValueError):
        return False


def restore(inputs: Path, slug: str, eval_dir: Path, seed: int) -> int:
    """Unpack the chunk's last push, keeping any run already finished here. Returns runs restored."""
    if not inputs.is_dir():
        return 0
    tarballs = sorted(inputs.rglob(f"{slug}.tar.gz"))
    # Kaggle unpacks an archive in a dataset into a folder named after it.
    unpacked = sorted(d for d in inputs.rglob(slug) if d.is_dir() and (d / "eval.json").exists())
    if not tarballs and not unpacked:
        return 0
    names = set(chunk_jobs(eval_dir, seed)) | {"sources"}
    tmp = eval_dir.parent / f".restore-{slug}"
    shutil.rmtree(tmp, ignore_errors=True)
    if tarballs:
        with tarfile.open(tarballs[0]) as tf:
            tf.extractall(tmp, filter="data")
    else:
        shutil.copytree(unpacked[0], tmp)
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
        shutil.rmtree(target, ignore_errors=True)
        shutil.move(str(d), target)
        n += done(target)
    shutil.rmtree(tmp, ignore_errors=True)
    return n


class Pusher:
    def __init__(self, kaggle: str, user: str, slug: str, eval_dir: Path, seed: int, staging: Path, every: float):
        self.kaggle, self.dataset, self.slug = kaggle, f"{user}/{slug}", slug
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
            for f in self.staging.iterdir():
                f.unlink()
            (self.staging / "dataset-metadata.json").write_text(json.dumps({
                "title": self.slug[:50], "id": self.dataset, "licenses": [{"name": "other"}]}))
            # Only finished runs: one still being written could be caught half-saved,
            # and an unfinished run simply starts again in the next session.
            names = [j for j in chunk_jobs(self.eval_dir, self.seed) if done(self.eval_dir / j)]
            names += ["sources", "eval.json"]
            with tarfile.open(self.staging / f"{self.slug}.tar.gz", "w:gz") as tf:
                for name in names:
                    p = self.eval_dir / name
                    if p.exists():
                        tf.add(p, arcname=name)
            if self.exists is None:
                self.exists = subprocess.run([self.kaggle, "datasets", "status", self.dataset],
                                             capture_output=True, text=True).returncode == 0
            # Datasets are created private; a version replaces every file, which is
            # why each chunk has a dataset of its own.
            cmd = ([self.kaggle, "datasets", "version", "-p", str(self.staging), "-m", f"{n} runs done", "-q"]
                   if self.exists else [self.kaggle, "datasets", "create", "-p", str(self.staging), "-q"])
            r = subprocess.run(cmd, capture_output=True, text=True)
            if r.returncode != 0:
                print(f"push    failed ({r.stderr.strip()[:200]}); will try again", flush=True)
                return False
            self.exists, self.pushed_done = True, n
            print(f"push    {n} runs done -> {self.dataset}", flush=True)
            return True

    def loop(self):
        while not self.stop.wait(self.every):
            self.push()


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
    ap.add_argument("--command", help="what runs the chunk (default: council eval --resume ... --seed ...)")
    args = ap.parse_args()

    eval_dir = args.code / "runs" / args.eval
    if not (eval_dir / "eval.json").exists():
        print(f"no plan at {eval_dir / 'eval.json'}", file=sys.stderr)
        return 2
    slug = chunk_slug(args.prefix, args.eval, args.seed)
    print(f"restore {restore(args.inputs, slug, eval_dir, args.seed)} finished runs from {slug}", flush=True)
    pusher = Pusher(args.kaggle, args.user, slug, eval_dir, args.seed, args.staging / slug, args.every)
    thread = threading.Thread(target=pusher.loop, daemon=True)
    thread.start()
    cmd = (args.command.split() if args.command else
           ["uv", "run", "council", "eval", "--resume", str(eval_dir), "--seed", str(args.seed),
            "--server", args.server])
    code = subprocess.run(cmd, cwd=args.code, env={**os.environ, "PYTHONUNBUFFERED": "1"}).returncode
    pusher.stop.set()
    thread.join()
    pusher.push(final=True)
    left = [n for n in chunk_jobs(eval_dir, args.seed) if not done(eval_dir / n)]
    print(f"chunk   {len(chunk_jobs(eval_dir, args.seed)) - len(left)} of {len(chunk_jobs(eval_dir, args.seed))} "
          f"runs done" + (f"; run this again to finish {len(left)}" if left else ""), flush=True)
    return code


if __name__ == "__main__":
    sys.exit(main())
