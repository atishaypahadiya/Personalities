"""Bring one Kaggle chunk's finished runs back into the eval folder here,
where the keys are, then score with: council eval --score runs/EVAL

Usage: uv run python scripts/kaggle_pull.py --eval eval-2026-12-05 --seed 202 --user NAME
A session without the token leaves the archives in its output instead: fetch them with
  kaggle kernels output NAME/council-eval -p DIR --page-size 200 --file-pattern '(push|carried)/.*\\.tar\\.gz$'
(the pattern only filters one page; repeat with --page-token if it prints a next page token)
and pass each with --from DIR/push/<chunk>/<chunk>.tar.gz, or DIR/carried/N/<chunk>.tar.gz from a session that
failed before its runs started.
"""

import argparse
import json
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "kaggle"))
from driver import against_plan, chunk_jobs, chunk_slug, done, reuse_differs  # noqa: E402


def merge(src: Path, eval_dir: Path, seed: int) -> tuple[int, int]:
    """Copy in the chunk's finished runs, from its archive or the folder Kaggle
    unpacked it into; a run already done here is kept. Returns (added, kept)."""
    with tempfile.TemporaryDirectory() as tmp:
        if src.is_dir():
            shutil.copytree(src, tmp, dirs_exist_ok=True)
        else:
            with tarfile.open(src) as tf:
                tf.extractall(tmp, filter="data")
        theirs = json.loads((Path(tmp) / "eval.json").read_text())
        ours = json.loads((eval_dir / "eval.json").read_text())
        if [j["name"] for j in theirs["jobs"]] != [j["name"] for j in ours["jobs"]]:
            raise SystemExit("the chunk was planned differently from this eval; nothing merged")
        if ours.get("reuse") and not (eval_dir.parent / ours["reuse"]["from"] / "eval.json").exists():
            raise SystemExit(f"this eval reuses {ours['reuse']['from']}, which isn't here; nothing merged")
        added = kept = 0
        against, differ = [], []
        for name in chunk_jobs(eval_dir, seed):
            src, dst = Path(tmp) / name, eval_dir / name
            if not done(src):
                continue
            # A bundle older than the plan can ignore its settings; left out here, the
            # run stays pending and a fresh bundle runs it again.
            if (src / "run.json").exists() and against_plan(json.loads((src / "run.json").read_text()), ours):
                against.append(name)
                continue
            if reuse_differs(src, ours, eval_dir.parent):
                differ.append(name)
                continue
            # A copy here can predate its source running again; the chunk's matching one replaces it.
            if done(dst) and not reuse_differs(dst, ours, eval_dir.parent):
                kept += 1
                continue
            shutil.rmtree(dst, ignore_errors=True)
            shutil.copytree(src, dst)
            added += 1
        if against:
            print(f"pull    left out {len(against)} runs that ran against the plan (settings or seed scheme): "
                  f"{', '.join(against)}", file=sys.stderr)
        if stale := [n for n in chunk_jobs(eval_dir, seed) if done(eval_dir / n)
                     and reuse_differs(eval_dir / n, ours, eval_dir.parent)]:
            print(f"pull    {len(stale)} runs here hold reused answers that aren't those of {ours['reuse']['from']}; "
                  f"don't judge them: {', '.join(stale)}", file=sys.stderr)
        if differ:
            print(f"pull    left out {len(differ)} runs whose reused answers aren't those of {ours['reuse']['from']} here "
                  f"(pull that eval first, or run them again): {', '.join(differ)}", file=sys.stderr)
        if (Path(tmp) / "sources").is_dir():
            shutil.copytree(Path(tmp) / "sources", eval_dir / "sources", dirs_exist_ok=True)
    return added, kept


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--eval", required=True)
    ap.add_argument("--seed", type=int, required=True)
    ap.add_argument("--user", help="the Kaggle user owning the chunk's dataset (not needed with --from)")
    ap.add_argument("--prefix", default="council-runs")
    ap.add_argument("--runs", type=Path, default=ROOT / "runs", help="the runs folder holding the eval")
    ap.add_argument("--from", dest="src", type=Path, help="a downloaded tarball instead of the Kaggle CLI")
    ap.add_argument("--kaggle", default="kaggle")
    args = ap.parse_args()
    if args.src is None and not args.user:
        ap.error("--user is needed unless --from is given")
    eval_dir = args.runs / args.eval
    slug = chunk_slug(args.prefix, args.eval, args.seed)
    with tempfile.TemporaryDirectory() as tmp:
        tarball = args.src
        if tarball is None:
            subprocess.run([args.kaggle, "datasets", "download", "-d", f"{args.user}/{slug}", "-p", tmp, "--unzip"],
                           check=True)
            tarball = Path(tmp) / f"{slug}.tar.gz"
            if not tarball.exists():
                tarball = next(p for p in Path(tmp).rglob(slug) if p.is_dir() and (p / "eval.json").exists())
        added, kept = merge(tarball, eval_dir, args.seed)
    total = len(chunk_jobs(eval_dir, args.seed))
    print(f"pull    {added} runs added, {kept} already here; seed {args.seed}: "
          f"{sum(done(eval_dir / n) for n in chunk_jobs(eval_dir, args.seed))} of {total} done")
    return 0


if __name__ == "__main__":
    sys.exit(main())
