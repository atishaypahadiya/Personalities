"""Bundle the council code and one eval's plan for a Kaggle notebook: the
tracked tree only (fixtures included), never keys, private/, runs or plans.

Usage: uv run python scripts/kaggle_bundle.py --eval eval-2026-12-05 [--eval eval-2026-12-05-2 ...] --user NAME [--pieces A,B,...] [--upload]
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


def leaks(names: list[str], keep: str | None) -> list[str]:
    """Archive entries that must stay on this Mac. The archive lists folders without a trailing slash,
    so the kept set's own folder is compared with one added."""
    return [n for n in names if n.startswith(FORBIDDEN) or "/keys/" in n
            or (n.startswith(f"{FIXTURES}heldout") and not f"{n}/".startswith(f"{FIXTURES}{keep}/"))]


def pin_problem(held: str | None, head: str, slug: str) -> str | None:
    for name, (commit, pinned_slug) in PINNED.items():
        if held == name and head != commit:
            return (f"{name} is pinned to {commit[:7]}: a resumed or second session reuses the uploaded bundle "
                    f"(dataset {pinned_slug}); to rebuild it, check out {commit[:7]}")
        if slug.lower() == pinned_slug and head != commit:
            return (f"the {pinned_slug} dataset holds {name}'s pinned bundle ({commit[:7]}); "
                    f"bundle this eval under another --slug")
    return None


def tracked() -> list[str]:
    return subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.split()


def pathspecs(plan: dict) -> list[str]:
    """The tracked tree without held-out pieces, except the set this eval runs."""
    keep = heldout(plan)
    held = sorted({f.split("/")[3] for f in tracked() if f.startswith(f"{FIXTURES}heldout")})
    return ["."] + [f":(exclude){FIXTURES}{h}/" for h in held if h != keep]


# Held-out set 3 is run once, on this machine, on the frozen tag; its pieces never leave. Set 4's rules
# send its pieces to Kaggle for its own runs only; keys never leave in any case.
NEVER_BUNDLED = ("heldout3",)
# Once a held-out set's Kaggle runs start, every later session of it runs the same code: the set is pinned to
# the commit its first session ran, and the dataset holding that bundle takes no other commit's.
PINNED = {"heldout4": ("e361a1e8f1732694910398e32a2d005a53c6c95f", "council-code")}


def heldout(plan: dict) -> str | None:
    """Set 1's plans say only true; main-suite plans may say false or nothing."""
    held = plan.get("heldout")
    return "heldout" if held is True else (held or None)


def fixture_prefix(plan: dict, job: dict) -> str:
    sub = heldout(plan) or plan.get("tuning")
    return f"{FIXTURES}{sub + '/' if sub else ''}{job['fixture']}/"


def unused_tuning(names: list[str], plans: list[dict]) -> list[str]:
    """Tuning pieces' folders that no plan runs; only the pieces a job needs leave this machine."""
    used = {fixture_prefix(p, j) for p in plans for j in p["jobs"]}
    folders = {"/".join(f.split("/")[:5]) + "/" for f in names
               if f.startswith(f"{FIXTURES}tuning") and f.count("/") >= 5}
    return sorted(folders - used)


def loose_tuning(names: list[str], plans: list[dict]) -> list[str]:
    """Files in a tuning set's folder that belong to no piece a plan runs, such as notes left beside the pieces."""
    used = tuple({fixture_prefix(p, j) for p in plans for j in p["jobs"]})
    files = [n for n in names if n.startswith(f"{FIXTURES}tuning") and not f"{n}/".startswith(used)]
    # The archive also lists the folders above the used pieces.
    return [n for n in files if not any(u.startswith(f"{n}/") for u in used)]


def names_in(pieces: str | None) -> set[str]:
    return {x.strip() for x in (pieces or "").split(",") if x.strip()}


def pieces_problem(plans: list[dict], allowed: str | None) -> str | None:
    """A tuning set's pieces leave this machine only by name, as the owner approved them."""
    runs = {j["fixture"] for p in plans if p.get("tuning") for j in p["jobs"]}
    named = names_in(allowed)
    if runs == named:
        return None
    return (f"the plans run these tuning pieces: {', '.join(sorted(runs)) or 'none'}; "
            f"--pieces names these: {', '.join(sorted(named)) or 'none'}")


def check_plan(plan: dict) -> list[str]:
    problems = []
    if heldout(plan) in NEVER_BUNDLED:
        problems.append(f"{heldout(plan)} runs only on this machine")
    if any(not j.get("file") for j in plan["jobs"]):
        problems.append("some jobs have no staged file name; plan the eval again with this code")
    return problems


def build(eval_names: list[str], user: str, out: Path, slug: str, pieces: str | None = None) -> Path:
    """One bundle for one or more planned evals (a session can run several arms, one per GPU)."""
    plan_paths = {n: ROOT / "runs" / n / "eval.json" for n in eval_names}
    plans = {n: json.loads(p.read_text()) for n, p in plan_paths.items()}
    for n, plan in plans.items():
        if problems := check_plan(plan):
            raise SystemExit(f"{n}: " + "; ".join(problems))
    if lone := [n for n, p in plans.items() if p.get("reuse") and p["reuse"]["from"] not in plans]:
        raise SystemExit(f"{', '.join(lone)}: reuses answers of an eval that isn't in this bundle; add it with --eval")
    if len({heldout(plan) for plan in plans.values()}) > 1:
        raise SystemExit("one bundle holds one held-out set's pieces: these evals run different sets")
    if problem := pieces_problem(list(plans.values()), pieces):
        raise SystemExit(problem)
    plan = next(iter(plans.values()))
    # A slug too long for Kaggle would otherwise only show once a session has loaded its models.
    sys.path.insert(0, str(ROOT / "kaggle"))
    import driver
    for n, p in plans.items():
        for seed in sorted({j["seed"] for j in p["jobs"]}):
            driver.chunk_slug("council-runs", n, seed)
    full_head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    if problem := pin_problem(heldout(plan), full_head, slug):
        raise SystemExit(problem)
    # Code older than a plan ignores the plan's newer settings; newer code reads a missing setting as its
    # old default, so a plan only needs its commit to be in the bundled history.
    def older(commit: str) -> bool:
        return subprocess.run(["git", "merge-base", "--is-ancestor", commit, "HEAD"], cwd=ROOT,
                              capture_output=True).returncode != 0
    if stale := [n for n, p in plans.items() if (p.get("code") or {}).get("commit") and older(p["code"]["commit"])]:
        raise SystemExit(f"{', '.join(stale)}: planned on code the bundled commit doesn't contain; bundle that "
                         "commit or a later one")
    if unsure := [n for n, p in plans.items() if (p.get("code") or {}).get("dirty")]:
        raise SystemExit(f"{', '.join(unsure)}: planned with uncommitted changes the bundle may not hold; commit "
                         "and plan again")
    if heldout(plan) == "heldout4":
        # Set 4's rules freeze what decides the council's output and its scoring; this is where they're enforced.
        import frozen_check
        if found := frozen_check.problems():
            raise SystemExit("set 4's frozen surface changed:\n" + "\n".join(found))
    if subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=ROOT,
                      capture_output=True, text=True).stdout.strip():
        raise SystemExit("commit first: the bundle is the committed tree, so the run's code has a commit")
    files = tracked()
    if bad := [f for f in files if f.startswith(FORBIDDEN)]:
        raise SystemExit(f"tracked files that must never leave this machine: {', '.join(bad[:5])}")
    out.mkdir(parents=True, exist_ok=True)
    head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    # Stamped with its commit: the archive has no .git, and each run records the code it ran on.
    subprocess.run(["git", "archive", "--format=tar.gz", "-o", str(out / "council-code.tar.gz"),
                    f"--add-virtual-file=COMMIT:{full_head}\n", "HEAD", "--", *pathspecs(plan),
                    *(f":(exclude){d}" for d in unused_tuning(files, list(plans.values())))], cwd=ROOT, check=True)
    with tarfile.open(out / "plans.tar.gz", "w:gz") as tf:
        for n, path in plan_paths.items():
            tf.add(path, arcname=f"runs/{n}/eval.json")
    (out / "dataset-metadata.json").write_text(json.dumps(
        {"title": slug, "id": f"{user}/{slug}", "licenses": [{"name": "other"}]}))
    (out / "BUNDLE.txt").write_text(f"commit {head}\n" + "".join(f"eval {n} runs {len(p['jobs'])}\n"
                                                                 for n, p in plans.items()))
    with tarfile.open(out / "council-code.tar.gz") as tf:
        names = tf.getnames()
    leaked = leaks(names, heldout(plan)) + loose_tuning(names, list(plans.values()))
    if leaked:
        raise SystemExit(f"the archive holds files that must stay here: {', '.join(leaked[:5])}")
    # The bundle is the committed tree, so pieces still untracked here would fail every run on Kaggle.
    # discover() skips a folder without about.txt and finds each version as <version>.*
    absent = sorted({fixture_prefix(p, j) + want for p in plans.values() for j in p["jobs"]
                     for want in ("about.txt", f"{j['version']}.")
                     if not any(n.startswith(fixture_prefix(p, j) + want) for n in names)})
    if absent:
        raise SystemExit(f"the archive lacks pieces the plans run (commit them first): {', '.join(absent[:5])}")
    print(f"bundle  commit {head}, {len(names)} files, plans for "
          + ", ".join(f"{n} ({len(p['jobs'])} runs)" for n, p in plans.items()) + f" in {out}")
    if pieces:
        print(f"pieces  {', '.join(sorted(names_in(pieces)))}")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--eval", required=True, action="append", help="a planned eval; repeat for several")
    ap.add_argument("--user", required=True, help="your Kaggle user name")
    ap.add_argument("--pieces", help="the tuning pieces approved to leave this machine, comma-separated; "
                    "must be exactly those the plans run")
    ap.add_argument("--slug", default="council-code")
    ap.add_argument("--out", type=Path, default=ROOT / "runs" / "kaggle-bundle")
    ap.add_argument("--upload", action="store_true", help="create or update the private dataset with the Kaggle CLI")
    ap.add_argument("--kaggle", default="kaggle")
    args = ap.parse_args()
    out = build(args.eval, args.user, args.out, args.slug, args.pieces)
    if args.upload:
        exists = subprocess.run([args.kaggle, "datasets", "status", f"{args.user}/{args.slug}"],
                                capture_output=True).returncode == 0
        cmd = ([args.kaggle, "datasets", "version", "-p", str(out), "-m", (out / "BUNDLE.txt").read_text().strip()]
               if exists else [args.kaggle, "datasets", "create", "-p", str(out)])
        return subprocess.run(cmd).returncode
    return 0


if __name__ == "__main__":
    sys.exit(main())
