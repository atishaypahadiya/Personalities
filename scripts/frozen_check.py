"""Held-out set 4's pre-run check: between the rules commit and the commit the arms run on, nothing that
decides what the council says or how it is scored may change, except in the checklist commits the plan lists.

Usage: uv run python scripts/frozen_check.py [--until HEAD]"""

import argparse
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RULES = "evals/heldout-4-rules.md"
PLAN = ROOT / "private/phases/heldout-4-plan.md"
FROZEN = ("council/", "council.toml", "personas/", "leads/", "recruiter/", "profiles/", "scripts/serve.sh")
# Files that exist only for the checklist pass, so they may change in any commit.
CHECKLIST_ONLY = ("council/checklist.py", "checklist/")


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout


def frozen(path: str) -> bool:
    return path.startswith(FROZEN) and not path.startswith(CHECKLIST_ONLY)


def listed_commits(plan_text: str) -> set[str]:
    """The plan's "Checklist commits:" line, as short or full hashes."""
    m = re.search(r"^Checklist commits:(.*)$", plan_text, re.M)
    return set(re.findall(r"\b[0-9a-f]{7,40}\b", m[1])) if m else set()


def problems(until: str = "HEAD", allowed: set[str] | None = None) -> list[str]:
    # From the first rules commit: measuring from the latest would let each amendment hide earlier changes.
    since = next(iter(git("log", "--reverse", "--format=%H", "--", RULES).split()), "")
    if not since:
        return [f"{RULES} has no commit"]
    allowed = listed_commits(PLAN.read_text()) if allowed is None and PLAN.exists() else (allowed or set())
    out = []
    log = git("log", "--format=@%H %s", "--name-only", f"{since}..{until}", "--", *FROZEN)
    commit = None
    for line in log.splitlines():
        if line.startswith("@"):
            commit = line[1:].split(" ", 1)[0]
        elif line.strip() and frozen(line.strip()) and not any(commit.startswith(a) for a in allowed):
            out.append(f"{commit[:9]} changes {line.strip()}, which is frozen and not a listed checklist commit")
    if until == "HEAD":
        dirty = [p[3:] for p in git("status", "--porcelain", "--", *FROZEN).splitlines()]
        out += [f"uncommitted change to {p}" for p in dirty if frozen(p)]
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--until", default="HEAD")
    found = problems(ap.parse_args().until)
    print("\n".join(found) if found else "frozen surface unchanged since the rules commit (or only by listed checklist commits)")
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
