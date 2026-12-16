"""Since last time: an earlier run's map set against the new version of the work, by quote, with the owner's marks.
Code only, after the review: no model sees any of it, so marks still never reach a prompt."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from . import marks as owner_marks
from .checks import md_escape, normalize
from .sameness import SAME_TARGET, jaccard, words

# The order a point's marks are told in when its points were marked differently: the ones that say
# "don't raise this as new" first.
FIRST = ("wrong", "deliberate", "knew", "useful")
SAID = {"useful": "useful", "wrong": "wrong", "knew": "as known", "deliberate": "deliberate"}
NO_MAP = "The earlier run has no map to compare with."
UNFOLLOWED = "They quote no line of the work, or a line it repeats."


def base(meta: dict) -> str | None:
    """The run this one is compared with; --like runs from before `since` was recorded compare with their run."""
    return meta["since"] if "since" in meta else meta.get("like")


def day(iso: str, year_of: str = "") -> str | None:
    """'4 December', with the year when it isn't the year of `year_of`; None when it isn't a date."""
    try:
        d = datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return None
    d = d.astimezone() if d.tzinfo else d
    return f"{d.day} {d:%B}" + ("" if year_of[:4] == f"{d.year}" else f" {d.year}")


def marked(mark: dict | None, year_of: str = "") -> str:
    if not mark:
        return ""
    said, when = SAID[mark["mark"]], day(mark["at"], year_of) or mark["at"]
    return f"You marked this {said} on {when}." if mark.get("same", True) else f"On a line you marked {said} on {when}."


def chain(run_dir: Path) -> list[Path]:
    """This run and the earlier versions it was compared with, newest first, as far as they're still in runs/."""
    out = [run_dir]
    while (prev := base(json.loads((out[-1] / "run.json").read_text()))):
        d = run_dir.parent / prev
        if d in out or not (d / "run.json").exists():
            break
        out.append(d)
    return out


def best(ids: list[str], marks: dict[str, dict]) -> dict | None:
    """The one mark to tell for these points: one on the same point before one on its line, then in FIRST's order."""
    have = [marks[i] for i in ids if i in marks]
    return min(have, key=lambda m: (not m.get("same", True), FIRST.index(m["mark"]))) if have else None


def same_point(earlier: dict, now: dict) -> bool:
    """A point of the same kind worded much like it. Sharing a line isn't enough."""
    # Not the same seat's same part: on real reruns that matched different criticisms (word overlap 0.00-0.10)
    # far more often than the same one, and a wrong carry hides criticism while a missed one costs a re-mark.
    if (earlier["kind"], earlier["field"]) != (now["kind"], now["field"]):
        return False
    # A short point ("Why?") has no words long enough to overlap, so the same text has to count on its own.
    if normalize(earlier["point"]) == normalize(now["point"]):
        return True
    return jaccard(words(earlier["point"]), words(now["point"])) >= SAME_TARGET


def effective_marks(run_dir: Path, seen: frozenset = frozenset()) -> dict[str, dict]:
    """The run's own marks over the ones its points carried from earlier versions; its own, cleared ones too, win."""
    carried = {}
    try:
        c = compare(run_dir, seen=seen) or {}
        carried = {i: {"mark": m["mark"], "at": m["at"]} for i, m in c.get("carried", {}).items() if m.get("same")}
    except Exception:  # noqa: BLE001 - an unreadable older version only loses what it would have carried
        pass
    return {i: m for i, m in {**carried, **owner_marks.kept(run_dir)}.items() if m.get("mark")}


def _units(ent: dict, points: list[dict], marks: dict[str, dict]) -> list[dict]:
    """The earlier map's entries, then marked points that were on no entry, each with the ids behind it."""
    units = [{"text": a["text"], "ids": list(a["ids"])} for a in ent["agreed"]]
    units += [{"text": c["about"], "ids": [i for s in c["sides"] for i in s["ids"]]} for c in ent["clashes"]]
    units += [{"text": s["text"], "ids": list(s["ids"])} for s in ent["lone"]]
    shown = {i for u in units for i in u["ids"]}
    return units + [{"text": p["point"], "ids": [p["id"]]} for p in points if p["id"] in marks and p["id"] not in shown]


def compare(run_dir: Path, run: dict | None = None, ent: dict | None = None,
            seen: frozenset = frozenset()) -> dict | None:
    """The earlier map's points gone, still there or not followable here, and this map's new entries."""
    from . import viewer  # the page's quote finder; imported here since the page imports this module

    prev_id = base(run["meta"] if run else json.loads((run_dir / "run.json").read_text()))
    if not prev_id:
        return None
    run = run or viewer.load(run_dir)
    now_created = run["meta"].get("created", "")
    out = {"earlier": prev_id, "date": day(prev_id[:10], now_created) or prev_id}
    prev_dir = run_dir.parent / prev_id
    if not (prev_dir / "run.json").exists():
        return {**out, "missing": True}
    prev = viewer.load(prev_dir)
    out["date"] = day(prev["meta"].get("created", ""), now_created) or out["date"]
    if prev["map"] is None:
        return {**out, "no_map": True}
    if prev["picture"] or run["picture"]:
        return {**out, "picture": True}
    ent = ent or viewer.entries(run)
    # Each version is visited once, so a chain that loops back ends.
    seen = seen | {run_dir}
    marks = owner_marks.read(prev_dir) if prev_dir in seen else effective_marks(prev_dir, seen)
    units = _units(viewer.entries(prev), prev["points"], marks)

    # Only an earlier quote that was in the earlier work can be looked for again: the rest quote other seats.
    prev_by_id = {p["id"]: p for p in prev["points"]}
    now_by_id = {p["id"]: p for p in run["points"]}
    was = viewer.locate(prev["points"], viewer.blocks(prev["work"]))
    bl = viewer.blocks(run["work"])
    # Ids are per run (A-weakness means a different seat each time), so the earlier points get their own.
    now = viewer.locate([{**prev_by_id[i], "id": "was:" + i} for i in was], bl)
    here = viewer.locate(run["points"], bl)
    # The digest's header repeats lines of the work (a dates line, say), so only the work itself is counted.
    old_text, new_text = ("\n".join(viewer._norm(b["text"])[0] for b in viewer.blocks(w) if b["kind"] != "digest")
                          for w in (prev["work"], run["work"]))

    def times(text: str, quote: str) -> int:
        pieces = [x for x in (viewer._norm(y)[0] for y in viewer.GAP.split(quote)) if x]
        return min(text.count(x) for x in pieces) if pieces else 0

    status = {}
    for i in was:
        q = prev_by_id[i]["quote"]
        n_old, n_new = times(old_text, q), times(new_text, q)
        # Fewer copies of a line means one of them went, and there's no telling which; a new copy means there's
        # no telling which one the quote is now.
        status[i] = ("gone" if n_new < n_old or "was:" + i not in now
                     else "repeated" if n_new > max(n_old, 1) else "still")

    def ranked(ids: list[str]) -> list[str]:
        return sorted(ids, key=lambda i: FIRST.index(marks[i]["mark"]) if i in marks else len(FIRST))

    gone, still, unfollowed = [], [], []
    for u in units:
        by = {s: [i for i in u["ids"] if status.get(i) == s] for s in ("still", "repeated", "gone")}
        if by["still"]:
            i = ranked(by["still"])[0]
            still.append({"text": u["text"], "line": now["was:" + i][0], "mark": marks.get(i)})
        elif by["repeated"]:
            unfollowed.append({"text": u["text"], "earlier": True, "ids": u["ids"],
                               "mark": best(by["repeated"], marks)})
        elif by["gone"]:
            gone.append({"text": u["text"], "mark": best(by["gone"], marks)})
        else:
            # No line to tie a mark to, so only a lone point's own mark is told.
            unfollowed.append({"text": u["text"], "earlier": True, "ids": u["ids"],
                               "mark": best(u["ids"], marks) if len(u["ids"]) == 1 else None})

    followed = {i for i, s in status.items() if s != "gone"}
    on_earlier_map = {i for u in units for i in u["ids"]}
    # Cross-review "wrong" notes quote other seats, never the work, so they are always matched by wording.
    lineless = [p for p in prev["points"] if p["id"] not in was]

    def raised_before(q: dict) -> list[tuple[str, bool]]:
        """(earlier point, whether it's the same point) for the earlier points this point raises again: by its
        line, or, when it quotes no line of the work, by being the same point."""
        if q["id"] not in here:
            return [(p["id"], True) for p in lineless if same_point(p, q)]
        block, spans = here[q["id"]]
        return [(i[4:], same_point(prev_by_id[i[4:]], q)) for i, (b, s) in now.items()
                if i[4:] in followed and b == block and viewer._overlap(spans, s)]

    carried, pairs_of = {}, {}
    # Every point, on the map or off it, so a mark on an off-map point lasts into the next version too.
    for q in run["points"]:
        pairs_of[q["id"]] = pairs = raised_before(q)
        # A mark is on one point: another point on the same words only learns that the line was marked.
        options = {b: {**marks[b], "same": same} for b, same in pairs if b in marks}
        if mark := best(list(options), options):
            carried[q["id"]] = mark

    new = []
    for kind, entries in (("agreed", ent["agreed"]), ("clash", ent["clashes"]), ("lone", ent["lone"])):
        for e in entries:
            ids = [i for s in e["sides"] for i in s["ids"]] if kind == "clash" else e["ids"]
            text = e["about"] if kind == "clash" else e["text"]
            again = {b for i in ids for b, same in pairs_of.get(i, []) if same and b in on_earlier_map}
            located = any(i in here for i in ids)
            if again:
                if not located:
                    # Raised again with no line to point at: still there all the same, with no link.
                    moved = [u for u in unfollowed if u["earlier"] and again & set(u["ids"])]
                    unfollowed = [u for u in unfollowed if u not in moved]
                    still += [{"text": u["text"], "line": None, "mark": best(list(again & set(u["ids"])), marks)}
                              for u in moved]
                continue
            if not ids:
                # A map from before point ids, whose entry found no point: only the chair's wording can match it.
                alike = [u for u in unfollowed if u["earlier"] and (u["text"] == text or jaccard(
                    words(u["text"]), words(text)) >= SAME_TARGET)]
                if alike:
                    unfollowed = [u for u in unfollowed if u not in alike]
                    still += [{"text": u["text"], "line": None, "mark": u["mark"]} for u in alike]
                    continue
            if located:
                new.append({"text": text, "line": next(here[i][0] for i in ids if i in here)})
            else:
                unfollowed.append({"text": text, "earlier": False})
    return {**out, "gone": gone, "still": still, "new": new, "unfollowed": unfollowed, "carried": carried,
            "empty": not units and not any(ent[k] for k in ("agreed", "clashes", "lone"))}


def safe_compare(run_dir: Path, run: dict | None = None, ent: dict | None = None) -> dict | None:
    """compare(), or why it failed: the report is written either way."""
    try:
        return compare(run_dir, run, ent)
    except Exception as e:  # noqa: BLE001 - a broken earlier run must not cost the new run its report
        try:
            earlier = base(run["meta"] if run else json.loads((run_dir / "run.json").read_text()))
        except Exception:  # noqa: BLE001
            earlier = None
        return {"earlier": earlier or "the earlier run", "error": str(e) or type(e).__name__}


def gap_line(c: dict) -> str:
    """What to say when there's nothing to compare, or "" when there is."""
    if c.get("error"):
        return f"Couldn't compare with {c['earlier']}: {c['error']}."
    if c.get("missing"):
        return f"The earlier run, {c['earlier']}, is no longer in runs/ to compare with."
    if c.get("no_map"):
        return NO_MAP
    if c.get("picture"):
        return "A picture has no lines to follow, so its points aren't compared."
    if c.get("empty"):
        return "Neither map has a point to compare."
    return ""


def lists(c: dict, year_of: str = "") -> list[tuple[str, list[tuple[str, str, int | None]]]]:
    """(heading, [(text, the small line under it, its line in this work)]) for each list with anything in it."""
    def under(u: dict) -> str:
        where = "" if "earlier" not in u else f"On the {c['date']} map." if u["earlier"] else "On this map."
        return " ".join(x for x in (where, marked(u.get("mark"), year_of)) if x)
    return [(head, [(u["text"], under(u), u.get("line")) for u in items]) for head, items in (
        ("Gone or changed", c["gone"]), ("Still there", c["still"]), ("Raised this time", c["new"]),
        ("Couldn't be followed", c["unfollowed"])) if items]


def markdown(c: dict | None, year_of: str = "") -> list[str]:
    """The Since block for report.md."""
    if not c:
        return []
    if c.get("error"):
        return [gap_line(c), ""]
    out = [f"## Since {c['date']}", ""]
    if gap := gap_line(c):
        return out + [gap, ""]
    for head, items in lists(c, year_of):
        out += [f"{head}:", ""] + ([UNFOLLOWED, ""] if head == "Couldn't be followed" else [])
        out += [f"- {md_escape(text)}" + (f" ({small[:-1]})" if small else "") for text, small, _ in items]
        out.append("")
    return out
