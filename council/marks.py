"""The owner's marks on a run's points: saved from report.html, kept in the run as marks.json, and tallied.
Marks are only ever shown back to the owner; no prompt reads them, since telling seats a choice was deliberate
would push them toward agreeing."""

from __future__ import annotations

import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

MARKS = {"useful": "Useful", "wrong": "Wrong", "knew": "Knew it", "deliberate": "Deliberate"}
FILE = "marks.json"


class MarksError(Exception):
    pass


def kept(run_dir: Path) -> dict[str, dict]:
    """point id -> {"mark", "at"}, cleared marks included, so a page can drop a mark cleared elsewhere."""
    f = run_dir / FILE
    return json.loads(f.read_text()).get("marks", {}) if f.exists() else {}


def read(run_dir: Path) -> dict[str, dict]:
    """point id -> {"mark", "at"}, cleared marks left out."""
    return {p: m for p, m in kept(run_dir).items() if m.get("mark")}


def when(at: object) -> datetime | None:
    """A mark's time, or None when it isn't one. A time with no zone is refused: the page would read it as local."""
    try:
        t = datetime.fromisoformat(at) if isinstance(at, str) else None
    except ValueError:
        return None
    return t if t is not None and t.tzinfo else None


def merge(run_dir: Path, saved: dict, point_ids: set[str]) -> tuple[int, list[str]]:
    """Folds a file saved from the page into the run's marks; the later mark of a point wins.
    Returns (marks changed, point ids the run doesn't have)."""
    meta = json.loads((run_dir / "run.json").read_text())
    if not isinstance(saved, dict):
        raise MarksError("not a marks file")
    if saved.get("run") != meta["id"]:
        raise MarksError(f"these marks are for {saved.get('run') or 'no run'}, not {meta['id']}")
    incoming = saved.get("marks")
    if not isinstance(incoming, dict):
        raise MarksError("no marks in this file")
    have = kept(run_dir)
    unknown, changed = [], 0
    for pid, m in incoming.items():
        if pid not in point_ids:
            unknown.append(pid)
            continue
        if not isinstance(m, dict) or when(m.get("at")) is None or (
                m.get("mark") is not None and m.get("mark") not in MARKS):
            raise MarksError(f"{pid}: not a mark ({m!r})")
        if pid in have and (when(have[pid].get("at")) or datetime.min.replace(tzinfo=timezone.utc)) >= when(m["at"]):
            continue
        have[pid] = {"mark": m.get("mark"), "at": m["at"]}
        changed += 1
    (run_dir / FILE).write_text(json.dumps({"run": meta["id"], "marks": have}, indent=1) + "\n")
    return changed, unknown


def tally(run_dirs: list[Path]) -> dict[str, Counter]:
    """seat name -> how often each mark was given to that seat's points, across the runs."""
    from .viewer import short_name  # the page's names; imported here since the page imports this module
    out: dict[str, Counter] = {}
    for d in run_dirs:
        marks = read(d)
        if not marks:
            continue
        meta = json.loads((d / "run.json").read_text())
        names = {s["id"]: short_name(s["name"]) for s in meta["seats"]}
        by_label = {lab: names.get(sid, sid) for lab, sid in meta.get("labels", {}).items()}
        for pid, m in marks.items():
            seat = by_label.get(pid.split("-", 1)[0], "unknown seat")
            out.setdefault(seat, Counter())[m["mark"]] += 1
    return out


def lines(counts: dict[str, Counter]) -> list[str]:
    if not counts:
        return ["no marks yet: mark points in a report's Notes, then Save marks and run council marks RUN FILE"]
    width = max(len(s) for s in counts)
    out = []
    for seat, c in sorted(counts.items(), key=lambda kv: (-sum(kv[1].values()), kv[0])):
        out.append(f"{seat:{width}}  " + "  ".join(f"{label.lower()} {c[k]}" for k, label in MARKS.items()))
    return out
