"""Bundle the council code and one eval's plan for a Kaggle notebook: the
tracked tree only (fixtures included), never keys, private/, runs or plans.

Usage: uv run python scripts/kaggle_bundle.py --eval eval-2026-12-05 --user NAME [--upload]
Plan the eval first with: council eval ... --plan-only
"""

import argparse
import json
import subprocess
import sys
import tarfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN = ("private/", "runs/")
FIXTURES = "tests/fixtures/eval/"


def tracked() -> list[str]:
    return subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()


def pathspecs(plan: dict) -> list[str]:
    """The tracked tree without held-out pieces, except the set this eval runs."""
    keep = plan.get("heldout")
    held = sorted({f.split("/")[3] for f in tracked() if f.startswith(f"{FIXTURES}heldout")})
    return ["."] + [f":(exclude){FIXTURES}{h}/" for h in held if h != keep]


# Held-out set 3 is run once, on this machine, on the frozen tag; its pieces never leave. Set 4's rules
# send its pieces to Kaggle for its own runs only; keys never leave in any case.
NEVER_BUNDLED = ("heldout3",)


def check_plan(plan: dict) -> list[str]:
    problems = []
    if plan.get("heldout") in NEVER_BUNDLED:
        problems.append(f"{plan['heldout']} runs only on this machine")
    if any(not j.get("file") for j in plan["jobs"]):
        problems.append("some jobs have no staged file name; plan the eval again with this code")
    return problems


def build(eval_name: str, user: str, out: Path, slug: str) -> Path:
    plan_path = ROOT / "runs" / eval_name / "eval.json"
    plan = json.loads(plan_path.read_text())
    if problems := check_plan(plan):
        raise SystemExit("; ".join(problems))
    if subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT,
                      capture_output=True, text=True).stdout.strip():
        raise SystemExit("commit first: the bundle is the committed tree, so the run's code has a commit")
    files = tracked()
    if bad := [f for f in files if f.startswith(FORBIDDEN)]:
        raise SystemExit(f"tracked files that must never leave this machine: {', '.join(bad[:5])}")
    out.mkdir(parents=True, exist_ok=True)
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    subprocess.run(["git", "archive", "--format=tar.gz", "-o", str(out / "council-code.tar.gz"), "HEAD", "--",
                    *pathspecs(plan)], cwd=ROOT, check=True)
    with tarfile.open(out / "plans.tar.gz", "w:gz") as tf:
        tf.add(plan_path, arcname=f"runs/{eval_name}/eval.json")
    (out / "dataset-metadata.json").write_text(json.dumps(
        {"title": slug, "id": f"{user}/{slug}", "licenses": [{"name": "other"}]}))
    (out / "BUNDLE.txt").write_text(f"commit {head}\neval {eval_name}\nruns {len(plan['jobs'])}\n")
    with tarfile.open(out / "council-code.tar.gz") as tf:
        names = tf.getnames()
    leaked = [n for n in names if n.startswith(FORBIDDEN) or "/keys/" in n
              or (n.startswith(f"{FIXTURES}heldout") and not n.startswith(f"{FIXTURES}{plan.get('heldout')}/"))]
    if leaked:
        raise SystemExit(f"the archive holds files that must stay here: {', '.join(leaked[:5])}")
    print(f"bundle  commit {head}, {len(names)} files, plan for {eval_name} ({len(plan['jobs'])} runs) in {out}")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--eval", required=True)
    ap.add_argument("--user", required=True, help="your Kaggle user name")
    ap.add_argument("--slug", default="council-code")
    ap.add_argument("--out", type=Path, default=ROOT / "runs" / "kaggle-bundle")
    ap.add_argument("--upload", action="store_true", help="create or update the private dataset with the Kaggle CLI")
    ap.add_argument("--kaggle", default="kaggle")
    args = ap.parse_args()
    out = build(args.eval, args.user, args.out, args.slug)
    if args.upload:
        exists = subprocess.run([args.kaggle, "datasets", "status", f"{args.user}/{args.slug}"],
                                capture_output=True).returncode == 0
        cmd = ([args.kaggle, "datasets", "version", "-p", str(out), "-m", (out / "BUNDLE.txt").read_text().strip()]
               if exists else [args.kaggle, "datasets", "create", "-p", str(out)])
        return subprocess.run(cmd).returncode
    return 0


if __name__ == "__main__":
    sys.exit(main())
