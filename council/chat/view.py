"""A finished panel as the chat shows it: the conclusion first, then rows that fold."""
from __future__ import annotations

import traceback
from pathlib import Path

from .. import since as since_last
from .. import viewer
from ..report import _secs, read_line, total_seconds


def cut_note(cut: bool, pct: int) -> dict | None:
    """The page's line saying the seats see only part of the work."""
    if not cut:
        return None
    share = f"about {pct}% of it isn't shown" if pct else "part of it isn't shown"
    return {"type": "note", "text": f"The work was cut to fit: {share} to the seats."}


def view(run_dir: Path) -> dict:
    run = viewer.load(run_dir)
    meta = run["meta"]
    ent = viewer.entries(run)
    bl = viewer.blocks(run["work"])
    names = {v["label"]: v["name"] for v in run["voices"]}

    splits = []
    for c in ent["clashes"]:
        sides = [{"text": s["text"], "ids": s["ids"],
                  "seats": [{"name": names.get(lab, lab), "id": next((i for i in s["ids"] if i.split("-", 1)[0] == lab), None)}
                            for lab in s["labels"]]} for s in c["sides"]]
        splits.append({"about": c["about"], "sides": sides})
    # The split most seats took a side in is the one most worth settling.
    splits.sort(key=lambda c: -sum(len(s["seats"]) for s in c["sides"]))

    # The conclusion is what the owner came for, so a fault in any part below costs that part alone.
    work, also, ran, checks, since = [], [], [], [], None
    try:
        ink: dict[int, list[list]] = {}
        for pid, (i, spans) in viewer.locate(run["points"], bl).items():
            ink.setdefault(i, []).extend([s, e, pid] for s, e in spans)
        work = [{"kind": b["kind"], "text": b["text"], "ink": sorted(ink.get(i, []))} for i, b in enumerate(bl)]
    except Exception:  # noqa: BLE001
        traceback.print_exc()
    try:
        groups = viewer.off_map(run, ent) if run["map"] is not None else {}
        also = [{"head": viewer.REASON_HEADS.get(r, r[:1].upper() + r[1:]),
                 "items": [{"id": p["id"], "seat": names.get(p["label"], p["label"]), "text": p["point"]}
                           for p in ps]} for r, ps in groups.items()]
    except Exception:  # noqa: BLE001
        traceback.print_exc()
    try:
        lines, more = viewer.check_lines(run, ent)
        checks = lines + more
        st = meta.get("stages", {})
        chair_s = sum(st.get(k, {}).get("wall_s") or 0 for k in ("chairman", "repair", "place"))
        stages = [(n, s) for n, s in (("Alone", st.get("round1", {}).get("wall_s")),
                                      ("Together, names hidden", st.get("cross", {}).get("wall_s")),
                                      ("The chair writes", chair_s or None)) if s]
        cut = cut_note(bool(meta.get("input", {}).get("cut")), meta.get("input", {}).get("cut_pct") or 0)
        ran = [x for x in (read_line(meta, run["work"]), (cut or {}).get("text", ""),
                           f"{viewer.council(run['voices'], cap=True)}, {_secs(total_seconds(meta))} in all.",
                           " · ".join(f"{n} {_secs(s)}" for n, s in stages)) if x]
    except Exception:  # noqa: BLE001
        traceback.print_exc()
    c = since_last.safe_compare(run_dir, run, ent)
    if c:
        gap = since_last.gap_line(c)
        try:
            since = {"date": c.get("date", ""), "gap": gap,
                     "lists": [] if gap else [{"head": h, "items": [t for t, _, _ in items]}
                                              for h, items in since_last.lists(c, meta.get("created", ""))]}
        except Exception:  # noqa: BLE001
            traceback.print_exc()

    return {
        "title": viewer.display_source(meta),
        "raised": [{"text": e["text"], "ids": e["ids"]} for e in ent["agreed"]],
        "splits": splits,
        "questions": list(ent["questions"]),
        "lone": [{"text": e["text"], "ids": e["ids"], "seat": names.get(e["seat"], e["seat"])} for e in ent["lone"]],
        "found": [{"quote": f["quote"], "says": f["says"]} for f in (meta.get("found") or {}).get("certain", [])],
        "also": also,
        "work": work,
        "ran": ran, "checks": checks,
        "since": since,
    }


def sections(v: dict) -> list[dict]:
    """The map as named lists of lines, the shape the chat model's prompt reads."""
    lines = {
        "Raised by several": [{"text": e["text"], "ids": e["ids"]} for e in v["raised"]],
        "Splits": [{"text": f"{c['about']}: " + " / ".join(s["text"] for s in c["sides"]),
                    "ids": [i for s in c["sides"] for i in s["ids"]]} for c in v["splits"]],
        "Lone points": [{"text": e["text"], "ids": e["ids"]} for e in v["lone"]],
        "Open questions": [{"text": q, "ids": []} for q in v["questions"]],
    }
    return [{"name": name, "lines": ls} for name, ls in lines.items() if ls]
