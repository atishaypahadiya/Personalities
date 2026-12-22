"""The owner's marks on a run's points: saved from report.html, kept in the run as marks.json, and tallied.
Marks are only ever shown back to the owner; no prompt reads them, since telling seats a choice was deliberate
would push them toward agreeing."""

from __future__ import annotations

import json
import os
import secrets
import sys
import traceback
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
    # Through a temporary file, so a page counting marks never reads half a file.
    tmp = run_dir / f".{FILE}.{secrets.token_hex(3)}.tmp"
    tmp.write_text(json.dumps({"run": meta["id"], "marks": have}, indent=1) + "\n")
    os.replace(tmp, run_dir / FILE)
    return changed, unknown


def tally(run_dirs: list[Path]) -> dict[str, Counter]:
    """seat name -> how often each mark was given to that seat's points, across the runs; a Sweep's under "Sweep"."""
    from .viewer import load, panel_mode, short_name, sweep_groups  # imported here since the page imports this module
    out: dict[str, Counter] = {}
    for d in run_dirs:
        marks = read(d)
        if not marks:
            continue
        meta = json.loads((d / "run.json").read_text())
        # A Sweep's calls are one reviewer asked many times, so no call is tallied as a seat of its own, an entry
        # is one mark however many of its points were marked, and only entries count, as on every page.
        sweep = panel_mode(meta) == "sweep"
        if sweep:
            groups = sweep_groups(load(d))
            firsts = {ids[0] for ids in groups}
            marks = {p: m for p, m in by_entry(kept(d), groups).items() if m.get("mark") and p in firsts}
        names = {s["id"]: "Sweep" if sweep else short_name(s["name"]) for s in meta["seats"]}
        by_label = {lab: names.get(sid, sid) for lab, sid in meta.get("labels", {}).items()}
        for pid, m in marks.items():
            seat = by_label.get(pid.split("-", 1)[0], "unknown seat")
            out.setdefault(seat, Counter())[m["mark"]] += 1
    return out


def by_entry(given: dict[str, dict], groups: list[list[str]]) -> dict[str, dict]:
    """A Sweep's marks, one per entry under its first id: the latest on any of its ids wins, a cleared one included."""
    grouped = {i for ids in groups for i in ids}
    out = {pid: m for pid, m in given.items() if pid not in grouped}
    oldest = datetime.min.replace(tzinfo=timezone.utc)
    for ids in groups:
        if got := [given[i] for i in ids if i in given]:
            out[ids[0]] = max(got, key=lambda m: when(m.get("at")) or oldest)
    return out


def kinds(raised: list[dict], lone: list[dict]) -> dict[str, set[str]]:
    """Point ids on the map raised by one seat ("lone") and by several ("shared"); splits count for neither."""
    alone = {i for e in lone for i in e["ids"]}
    return {"lone": alone, "shared": {i for e in raised for i in e["ids"]} - alone}


def useful(given: dict[str, dict], by_kind: dict[str, set[str]]) -> dict[str, list[int]]:
    """kind -> [points marked Useful, points given any mark]."""
    out = {k: [0, 0] for k in by_kind}
    for pid, m in given.items():
        for k, ids in by_kind.items():
            if pid in ids and m.get("mark"):
                out[k][0] += m["mark"] == "useful"
                out[k][1] += 1
    return out


# Run folder -> (stamps of its marks and map, its counts or None): a page open re-reads only the runs that changed.
_counted: dict[Path, tuple[tuple, dict | None]] = {}


def _stamp(f: Path) -> tuple[int, int, int] | None:
    try:
        st = f.stat()
    except FileNotFoundError:
        return None
    return st.st_mtime_ns, st.st_size, st.st_ino


def useful_by_run(runs: Path) -> dict[str, dict]:
    """Run name -> useful() and the run's mode, for every run with marks on lone or shared points, each classified
    by its own map: a Sweep's points raised once count as lone, those raised by several calls as shared."""
    from .viewer import by_calls, entries, load, panel_mode, sweep_groups
    out = {}
    for f in sorted(runs.glob(f"*/{FILE}")):
        d = f.parent
        stamp = (_stamp(f), _stamp(d / "angle-map.json"))
        if d in _counted and _counted[d][0] == stamp:
            got = _counted[d][1]
        else:
            try:
                given = read(d)
            except (OSError, ValueError):
                continue  # unreadable for now; left uncached so the next page open tries again
            got = None
            try:
                if given:
                    run = load(d)
                    ent = entries(run)
                    sweep = panel_mode(run["meta"]) == "sweep"
                    if sweep:
                        # One count per entry, as the page shows it: a mark on several of its ids is still one.
                        given = {p: m for p, m in by_entry(kept(d), sweep_groups(run)).items() if m.get("mark")}
                    got = useful(given, kinds(*by_calls(ent)) if sweep else kinds(ent["agreed"], ent["lone"]))
                    got["mode"] = "sweep" if sweep else "perspectives"
            except Exception:  # noqa: BLE001 - an old or broken run is left out; the page mustn't fail over it
                print(f"Left {d.name} out of the Useful tallies:", file=sys.stderr)
                traceback.print_exc()
            # Cached even when it failed, so a broken run is reported once per change, not on every page open.
            _counted[d] = (stamp, got)
        if got and any(got[k][1] for k in ("lone", "shared")):
            out[d.name] = got
    return out


def lines(counts: dict[str, Counter]) -> list[str]:
    if not counts:
        return ["no marks yet: mark points in a report's Notes, then Save marks and run council marks RUN FILE"]
    width = max(len(s) for s in counts)
    out = []
    for seat, c in sorted(counts.items(), key=lambda kv: (-sum(kv[1].values()), kv[0])):
        out.append(f"{seat:{width}}  " + "  ".join(f"{label.lower()} {c[k]}" for k, label in MARKS.items()))
    return out
