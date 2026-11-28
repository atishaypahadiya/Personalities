"""Render a finished run as Markdown: the angle map first, then everything behind it."""

from __future__ import annotations

import json
from pathlib import Path

from .prompts import FIELDS


def _read(path: Path):
    return json.loads(path.read_text())


def _secs(s: float | None) -> str:
    if s is None:
        return "-"
    m, sec = divmod(round(s), 60)
    return f"{m}m {sec:02d}s" if m else f"{sec}s"


def server_line(s: dict) -> str:
    quant = f" {s['quant']}" if s.get("quant") else ""
    return f"{s['model']}{quant}, {s['slots']} slots × {s['ctx_per_slot']} context"


def stage_seconds(st: dict) -> float | None:
    """Wall time of a stage, including any earlier session it was resumed from.
    None when nothing was measured (runs made before resume kept timings)."""
    if "wall_s" not in st and "earlier" not in st:
        return None
    return (st.get("wall_s") or 0) + ((stage_seconds(st["earlier"]) or 0) if "earlier" in st else 0)


def total_seconds(meta: dict) -> float:
    return sum(stage_seconds(st) or 0 for st in meta.get("stages", {}).values())


def render(run_dir: Path) -> str:
    meta = _read(run_dir / "run.json")
    names = {s["id"]: s["name"] for s in meta["seats"]}
    label_name = {lab: names[sid] for lab, sid in meta["labels"].items()}
    seat_label = {sid: lab for lab, sid in meta["labels"].items()}
    r1 = {sid: _read(run_dir / "round1" / f"{sid}.json")["result"]["content"] for sid in names}
    cross = {sid: _read(run_dir / "cross" / f"{sid}.json")["result"]["content"] for sid in names}
    chair = _read(run_dir / "chairman.json")["result"]["content"]
    stages = meta.get("stages", {})
    resumed = any("earlier" in st for st in stages.values())

    out = [f"# {meta['title']}", ""]
    out.append(f"{meta['created'][:10]} · {server_line(meta['server'])} · "
               f"{_secs(total_seconds(meta))}{' (resumed)' if resumed else ''}")
    out.append("")

    out += ["## Where seats clashed", ""]
    if not chair["clashes"]:
        out += ["No direct clashes found.", ""]
    for c in chair["clashes"]:
        out += [f"### {c['about']}", ""]
        out += [f"- **{side['seat']}:** {side['position']}" for side in c["sides"]]
        out.append("")

    out += ["## Raised by one seat only", ""]
    out += [f"- **{s['seat']}:** {s['point']}" for s in chair["singletons"]] or ["None."]
    out.append("")

    out += ["## Questions to sit with", ""]
    out += [f"{i}. {q}" for i, q in enumerate(chair["questions"], 1)]
    out.append("")

    out += ["## Round one", ""]
    for sid, name in names.items():
        out += [f"### {name}", ""]
        for f in FIELDS:
            out += [f"**{f.capitalize()}.** {r1[sid][f]}", ""]

    out += ["## Cross-review", ""]
    for sid, name in names.items():
        x = cross[sid]
        out += [f"### {name}", "", f"Read the others as {seat_label[sid]}.", ""]
        for kind, heading in (("missed", "Missed"), ("wrong", "Got wrong")):
            if x[kind]:
                out += [f"{heading}:", ""]
                out += [f"- **{label_name.get(i['label'], i['label'])}:** {i['point']}" for i in x[kind]]
                out.append("")
        if not x["missed"] and not x["wrong"]:
            out += ["Nothing noted.", ""]

    out += ["## Run", ""]
    s = meta["server"]
    inp = meta["input"]
    cut = f", cut from {inp['original_tokens']}" if inp["cut"] else ""
    out.append(f"Input: {meta['source']}, {inp['tokens']} tokens{cut}. Seed {meta['seed']}.")
    ch = stages.get("chairman", {})
    if ch.get("work_cut"):
        out.append(f"The chairman saw the first {ch['work_tokens']} tokens of the work; "
                   "the seats' answers were never trimmed.")
    out.append("")
    out.append(f"Server: {s['model_path']}, build {s['build']}.")
    if s.get("launch_verified"):
        out.append("Launch flags: `" + " ".join(s["launch"]["argv"][1:]) + "`")
    else:
        out.append(f"Launch flags unknown: {s.get('launch_note')}.")
    out.append("")
    out += ["| Stage | Calls | Time | Warm-up | Prompt tokens | Cached | Generated |",
            "|---|---|---|---|---|---|---|"]
    for name in ("round1", "cross", "chairman"):
        st = stages.get(name, {})
        warm = st.get("warm", {}).get("seconds")
        out.append(f"| {name} | {st.get('calls', '-')} | {_secs(stage_seconds(st) if st else None)} | {_secs(warm)} | "
                   f"{st.get('prompt_tokens', '-')} | {st.get('cached_tokens', '-')} | "
                   f"{st.get('generated_tokens', '-')} |")
    out.append("")
    return "\n".join(out)


def timings_table(run_dirs: list[Path]) -> str:
    """One row per run, for comparing server settings (the slot sweep)."""
    rows = ["| Run | Model | Slots | Ctx/slot | Flags | Round 1 | Cross | Chair | Total | Cached share |",
            "|---|---|---|---|---|---|---|---|---|---|"]
    for d in run_dirs:
        meta = _read(d / "run.json")
        s, st = meta["server"], meta.get("stages", {})
        prompt = sum(x.get("prompt_tokens", 0) for x in st.values())
        cached = sum(x.get("cached_tokens", 0) for x in st.values())
        share = f"{100 * cached / (prompt + cached):.0f}%" if prompt + cached else "-"
        flags = "known" if s.get("launch_verified") else "unknown"
        rows.append(f"| {meta['id']} | {s['model']} | {s['slots']} | {s['ctx_per_slot']} | {flags} | "
                    f"{_secs(stage_seconds(st['round1']) if 'round1' in st else None)} | {_secs(stage_seconds(st['cross']) if 'cross' in st else None)} | "
                    f"{_secs(stage_seconds(st['chairman']) if 'chairman' in st else None)} | {_secs(total_seconds(meta))} | {share} |")
    return "\n".join(rows)
