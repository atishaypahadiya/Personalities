"""The commit code ran on, for plans, resumes and runs."""

from __future__ import annotations

import subprocess

from .cards import ROOT

# A code bundle is a git archive with no .git; it is stamped with its commit here, and is only ever
# made from a clean tree.
STAMP = ROOT / "COMMIT"


def code_record() -> dict:
    """The checked-out commit and whether tracked files differ from it; None for what can't be known."""
    def git(*a: str) -> str | None:
        try:
            # No optional locks, so this never holds the index lock while another git command runs.
            r = subprocess.run(["git", "--no-optional-locks", "-C", str(ROOT), *a], capture_output=True,
                               text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            return None
        return r.stdout.strip() if r.returncode == 0 else None
    # The stamp first: git searches upward and would name the checkout around an unpacked bundle.
    if STAMP.exists():
        return {"commit": STAMP.read_text().strip(), "dirty": False}
    commit = git("rev-parse", "HEAD")
    if not commit:
        return {"commit": None, "dirty": None}
    status = git("status", "--porcelain", "--untracked-files=no")
    return {"commit": commit, "dirty": None if status is None else bool(status)}


def against_plan(meta: dict, plan: dict) -> list[str]:
    """The plan settings a run didn't follow: code older than the plan can ignore them."""
    out = []
    if bool(meta.get("round_one_only")) != bool(plan.get("round_one")):
        out.append("round one")
    # A run or plan from before card seeds used position seeds.
    if meta.get("round1_seeds", "position") != plan.get("round1_seeds", "position"):
        out.append("seed scheme")
    return out
