"""The commit code ran on, for plans, resumes and runs."""

from __future__ import annotations

import subprocess

from .cards import ROOT
from .paths import CHECKOUT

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
    # An installed tool may sit inside some other git repository (a home folder under git), whose commit
    # says nothing about this code.
    if not CHECKOUT:
        return {"commit": None, "dirty": None}
    commit = git("rev-parse", "HEAD")
    if not commit:
        return {"commit": None, "dirty": None}
    status = git("status", "--porcelain", "--untracked-files=no")
    return {"commit": commit, "dirty": None if status is None else bool(status)}


def crossed(meta: dict) -> int:
    """How many misses, and how many errors, each seat could write in this run's cross-review."""
    return meta.get("cross_cap", 4) if meta.get("cross_review", True) else 0


def against_plan(meta: dict, plan: dict) -> list[str]:
    """The plan settings a run didn't follow: code older than the plan can ignore them."""
    out = []
    if bool(meta.get("round_one_only")) != bool(plan.get("round_one")):
        out.append("round one")
    # A run or plan from before card seeds used position seeds.
    if meta.get("round1_seeds", "position") != plan.get("round1_seeds", "position"):
        out.append("seed scheme")
    if bool(meta.get("no_map")) != bool(plan.get("no_map")):
        out.append("map")
    if plan.get("cross_cap") is not None and crossed(meta) != plan["cross_cap"]:
        out.append("cross-review cap")
    if plan.get("findings") and {s.get("shape") for s in meta.get("seats", [])} != {f"open{plan['findings']}"}:
        out.append("answer shape")
    if plan.get("reuse") and (meta.get("reused") or {}).get("from", "").split("/")[0] != plan["reuse"]["from"]:
        out.append("reused calls")
    return out
