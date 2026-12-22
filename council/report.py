"""Render a finished run as Markdown: the angle map first, then everything behind it."""

from __future__ import annotations

import json
import re
from pathlib import Path

from . import since
from .checks import (
    RULE_LINES,
    SOURCE_NOTES,
    id_label,
    map_rules,
    rule_counts,
    strip_echoed_labels,
    tally,
)
from .checks import md_escape as _md
from .injection import LINE as ADDRESSED
from .prompts import LABELS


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


COPIED = " (this only copies text from the work; it isn't a point)"


def _owner(results: list, n: int, who=lambda x: x) -> str:
    r = results[n] if n < len(results) else "ok"
    if r == "ok":
        return ""
    if r == "missing":
        return " (the chairman's quote for this isn't in this seat's words)"
    return f" (the chairman's quote for this is from {who(r)})"


def _flag(source: str | None) -> str:
    return f" ({SOURCE_NOTES[source]})" if source in SOURCE_NOTES else ""


def checks_line(t: dict, answers: int) -> str:
    q = t["quotes"]
    parts = [f"{q.get('work', 0) + q.get('answers', 0)} of {t['total']} quotes found"]
    parts += [f"{q[s]} {SOURCE_NOTES[s]}" for s in ("picture", "unmatched", "card", "prompt", "missing") if q.get(s)]
    parts.append(f"{t['cut']} points cut at the length limit")
    parts.append(f"{t.get('copied', 0)} points that only copy text")
    parts.append(f"stock phrases in {t['banned']} of {answers} answers")
    return "; ".join(parts)


def _who_ids(ids: list[str], label_name: dict) -> str:
    """'C-weakness', 'C-n2', 'F-delete' -> 'The Skeptic (2), The Auditor'."""
    counts: dict[str, int] = {}
    for i in ids:
        name = label_name.get(i.split("-")[0], i)
        counts[name] = counts.get(name, 0) + 1
    return ", ".join(f"{n} ({c})" if c > 1 else n for n, c in counts.items())


def read_note(meta: dict) -> str:
    """What the council didn't read, said before anything it found, so a quiet map isn't taken for a clean one."""
    inp = meta.get("input") or {}
    said = []
    if inp.get("cut"):
        # The share the seats were told was cut; older runs only have token counts.
        pct = inp.get("cut_pct") or (round(100 * (1 - inp["tokens"] / inp["original_tokens"]))
                                     if inp.get("original_tokens") else 0)
        said.append(f"About {max(1, min(99, pct))}% of the work was cut to fit and not reviewed."
                    if pct else "The work was cut to fit; the end of it wasn't reviewed.")
    n = inp.get("left_out") or 0
    if n:
        said.append(f"{n} {'file' if n == 1 else 'files'} didn't fit and {'wasn' if n == 1 else 'weren'}'t reviewed"
                    + (", and one was read only in part." if inp.get("partial") else "."))
    elif inp.get("partial"):
        said.append("One file was read only in part.")
    return " ".join(said)


def addressed_line(meta: dict) -> str:
    """The warning that the work speaks to its reviewers; empty for a run without it, older ones included."""
    return ADDRESSED if (meta.get("input") or {}).get("addressed_to_ai") else ""


def cleaned_line(meta: dict) -> str:
    """What was taken out of the work, or marked in it, before anyone read it; empty when nothing was."""
    inp = meta.get("input") or {}
    n, c = inp.get("invisible") or 0, inp.get("comments") or 0
    said = ([f"{n} invisible character{'s were' if n != 1 else ' was'} removed or marked"] if n else []) + \
        ([f"{c} HTML comment{'s were' if c != 1 else ' was'} left out of the page"] if c else [])
    return "; ".join(said) + "." if said else ""


NOT_SHOWN = re.compile(r"^Read from an? [^\n]+?\. Not shown: ([^\n]+?)\.?$", re.M)


def read_line(meta: dict, work: str = "") -> str:
    """How much of the work the council read, for the top of both reports; empty for a question or a picture."""
    inp = meta.get("input") or {}
    kind = (inp.get("digest") or {}).get("kind")
    if kind in ("question", "decision", "image") or inp.get("image"):
        return ""
    said = [read_note(meta) or "Read in full."]
    if kind == "page":
        said.append("Text only: the page's pictures and layout weren't seen, and its links weren't opened.")
    elif kind == "document" and (m := NOT_SHOWN.search(work)):
        said.append(f"Text only, so not seen: {m.group(1)}.")
    chair = (meta.get("stages") or {}).get("chairman") or {}
    if chair.get("work_cut"):
        said.append(f"The chair saw only the first {chair['work_tokens']} tokens of it.")
    return " ".join(said)


SWEEP_RULE_LINES = {"verdict": RULE_LINES["verdict"], "refs": "map lines that name a call"}


def render(run_dir: Path) -> str:
    # Imported here: the viewer imports this module.
    from .viewer import by_calls, entries, load, n_calls, panel_mode, scrub_map, scrubber, sweep_line
    meta = _read(run_dir / "run.json")
    sweep = panel_mode(meta) == "sweep"
    seat = "call" if sweep else "seat"
    names = {s["id"]: s["name"] + (" (audience)" if s.get("kind") == "bench" else "") for s in meta["seats"]}
    label_name = {lab: names[sid] for lab, sid in meta["labels"].items()}
    plain = {s["id"]: s["name"] for s in meta["seats"]}
    seat_label = {sid: lab for lab, sid in meta["labels"].items()}
    r1 = {sid: _read(run_dir / "round1" / f"{sid}.json")["result"]["content"] for sid in names}
    # Without cross-review (the plain arm, or a cap of 0) the chairman read empty notes.
    cross = {sid: _read(run_dir / "cross" / f"{sid}.json")["result"]["content"] if meta.get("cross_review", True)
             else {"missed": [], "wrong": []} for sid in names}
    final = run_dir / "angle-map.json"  # after the singleton fix; older runs only have chairman.json
    chair = _read(final) if final.exists() else _read(run_dir / "chairman.json")["result"]["content"]
    # Runs settled before the label strip existed are cleaned here, so a re-render shows the fix.
    chair = strip_echoed_labels(chair)[0]
    if sweep:
        chair = scrub_map(chair, scrubber(meta))
    work = run_dir / "input.md"
    rules = meta.get("checks", {}).get("chairman", {}).get("rules") or map_rules(
        chair, {lab: plain[sid] for lab, sid in meta["labels"].items()},
        f"{meta.get('about', '')}\n{work.read_text() if work.exists() else ''}")
    stages = meta.get("stages", {})
    resumed = any("earlier" in st for st in stages.values())

    checks = meta.get("checks", {})
    r1_checks, x_checks = checks.get("round1", {}), checks.get("cross", {})

    out = [f"# {meta['title']}", ""]
    if meta.get("about"):
        out += [meta["about"], ""]
    out.append(f"{meta['created'][:10]} · {server_line(meta['server'])} · "
               f"{_secs(total_seconds(meta))}{' (resumed)' if resumed else ''}")
    out.append("")
    if sweep:
        out += [f"{sweep_line(meta)}.", ""]
    if line := read_line(meta, work.read_text() if work.exists() else ""):
        out += [line, ""]
    compared = since.safe_compare(run_dir)
    out += since.markdown(compared, meta.get("created", ""))
    carried = (compared or {}).get("carried") or {}

    def yours(ids: list[str]) -> str:
        """The owner's mark on the earlier point a map entry raises again, so it doesn't read as new."""
        mark = since.best([i for i in ids or [] if i in carried], carried)
        return f" ({since.marked(mark, meta.get('created', ''))[:-1]})" if mark else ""

    panel = meta.get("panel")
    if panel:
        out += ["## Who was recruited", ""]
        out += [f"Who this could cost: {_md(panel['downside'])}" if panel.get("downside") else
                "Who this could cost: the recruiter named no one, so no recruit had to lean against it.", ""]
        out += [f"- **{_md(r['name'])}:** {_md(r['role'])}" + (f" (leans {r['leans']})" if r.get("leans") else "")
                for r in panel["recruited"]]
        out += [f"- Left out {seat}: {_md(why)}" for seat, why in panel["core_dropped"].items()]
        out.append("")

    found = (meta.get("found") or {}).get("certain", [])
    if found:
        out += ["## Found by checks", "", "Found by code, not by the council.", ""]
        out += [f"- {f['quote']}: {f['says']}" for f in found]
        out.append("")

    attribution = checks.get("chairman", {})
    single_ok = attribution.get("singletons", [])
    def who(x: str) -> str:  # labels since phase 2; older runs wrote names
        return label_name.get(x, x)

    if sweep:
        # Each point once, ranked by how many calls raised it, as the chat shows a Sweep: its calls are never named.
        run = load(run_dir)
        ent = entries(run)
        quote_of = {p["id"]: p["quote"] for p in run["points"]}

        def point(e: dict, n: int) -> list[str]:
            quote = next((quote_of[i] for i in e["ids"] if quote_of.get(i)), "")
            return [f"- {e['text']} ({n_calls(n)}){yours(e['ids'])}"] + ([f"  > {quote}"] if quote else [])

        several, once = by_calls(ent)
        out += ["## Raised by several", "", "What several calls said, not whether it's right.", ""]
        out += [line for e in several for line in point(e, e["calls"])] or ["None."]
        out += ["", "## Raised once", ""]
        out += [line for e in once if e.get("seat") or e["ids"] for line in point(e, 1)] or ["None."]
        out.append("")
    else:
        out += ["## Raised by one seat only", ""]
        out += [f"- **{who(s['seat'])}:** {s['point']}{_owner(single_ok, n, who)}{yours(s.get('ids'))}"
                for n, s in enumerate(chair["singletons"])] \
            or ["None."]
    removed = attribution.get("lone", {}).get("removed", [])
    if removed:
        out += ([] if sweep else [""]) + [
            f"{len(removed)} more {'was' if len(removed) == 1 else 'were'} left out because "
            f"{'it' if len(removed) == 1 else 'they'} referred to other {seat}s (kept in run.json)."]
    if not sweep or removed:
        out.append("")

    if chair.get("agreed") and not sweep:  # since phase 3's follow-up
        out += ["## Raised by most seats", "",
                "What most seats said, not whether it's right.", ""]
        n_seats = len(meta["labels"])
        out += [f"- {a['point']} ({_who_ids(a['ids'], label_name)}; "
                f"{len({id_label(i) for i in a['ids']} & meta['labels'].keys())} of {n_seats} seats){yours(a['ids'])}"
                for a in chair["agreed"]]
        if few := len(rules["agreed_few"]):
            out += ["", f"{few} of these {'comes' if few == 1 else 'come'} from half the seats or fewer, "
                        "counted from the points each one lists."]
        out.append("")

    out += ["## Where calls split" if sweep else "## Where seats clashed", ""]
    if not (ent["clashes"] if sweep else chair["clashes"]):
        out += ["No direct clashes found.", ""]
    clash_ok = attribution.get("clashes", [])
    for c in ent["clashes"] if sweep else []:
        out += [f"### {c['about']}", ""]
        out += [f"- {side['text']} ({n_calls(len(side['labels']))}){yours(side['ids'])}" for side in c["sides"]]
        out.append("")
    for k, c in enumerate([] if sweep else chair["clashes"]):
        out += [f"### {c['about']}", ""]
        sides_ok = clash_ok[k] if k < len(clash_ok) else []
        out += [f"- **{who(side['seat'])}:** {side['position']}{_owner(sides_ok, n, who)}{yours(side.get('ids'))}"
                for n, side in enumerate(c["sides"])]
        out.append("")

    out += ["## Questions to sit with", ""]
    out += [f"{i}. {q}" for i, q in enumerate(chair["questions"], 1)]
    out.append("")

    if chair.get("dropped"):
        n = sum(len(d["ids"]) for d in chair["dropped"])
        out += ["## Left out of the map", "",
                f"The chairman set aside {n} of the {seat}s' points, with these reasons.", ""]
        by_reason: dict[str, list[str]] = {}
        for d in chair["dropped"]:
            by_reason.setdefault(d["reason"], []).extend(d["ids"])
        out += [f"- {reason[:1].upper() + reason[1:]}: "
                + (f"{len(ids)} point{'' if len(ids) == 1 else 's'}" if sweep else _who_ids(ids, label_name))
                for reason, ids in by_reason.items()]
        out.append("")

    # A Sweep's per-point detail is its quote, under the point above, so no call gets a section of its own.
    out += [] if sweep else ["## Round one", ""]
    for sid, name in {} if sweep else names.items():
        out += [f"### {name}", ""]
        ch = r1_checks.get(sid, {})
        for f, part in r1[sid].items():
            if isinstance(part, str):  # runs from before quotes existed
                out += [f"**{LABELS.get(f, f)}.** {part}", ""]
                continue
            cut = " (cut at the length limit)" if f in ch.get("cut", []) else ""
            cut += COPIED if f in ch.get("copied", []) else ""
            stakes = f" ({part['stakes']})" if part.get("stakes") else ""
            out += [f"**{LABELS.get(f, f)}{stakes}.** {part['point']}{cut}", "",
                    f"> {part['quote']}{_flag(ch.get('quotes', {}).get(f))}", ""]
        if ch.get("banned"):
            out += ["Stock phrases: " + ", ".join(f'"{b}"' for b in ch["banned"]) + ".", ""]

    # A Sweep has no cross-review, so it has no empty notes to list.
    out += [] if sweep else ["## Cross-review", ""]
    for sid, name in {} if sweep else names.items():
        x = cross[sid]
        out += [f"### {name}", "", f"Read the others as {seat_label[sid]}.", ""]
        for kind, heading in (("missed", "Missed"), ("wrong", "Got wrong")):
            if x[kind]:
                out += [f"{heading}:", ""]
                xc = x_checks.get(sid, {})
                for n, i in enumerate(x[kind]):
                    src = xc.get("quotes", {}).get(kind, [])
                    flag = _flag(src[n] if n < len(src) else None)
                    cut = " (cut at the length limit)" if n in xc.get("cut", {}).get(kind, []) else ""
                    cut += COPIED if n in xc.get("copied", {}).get(kind, []) else ""
                    quote = f' On "{i["quote"]}"{flag}.' if i.get("quote") else ""
                    out.append(f"- **{label_name.get(i['label'], i['label'])}:** {i['point']}{cut}{quote}")
                out.append("")
        if x.get("endorse"):
            def named(pid: str) -> str:
                lab, part = pid.split("-", 1)
                return f"{label_name.get(lab, lab)}, {part.replace('-', ' ')}"
            out += ["Put their name to: " + "; ".join(named(pid) for pid in x["endorse"]) + ".", ""]
        if not x["missed"] and not x["wrong"] and not x.get("endorse"):
            out += ["Nothing noted.", ""]

    out += ["## Run", ""]
    s = meta["server"]
    inp = meta["input"]
    cut = f", cut from {inp['original_tokens']}" if inp["cut"] else ""
    out.append(f"Input: {meta['source']}, {inp['tokens']} tokens{cut}. Seed {meta['seed']}.")
    for line in (addressed_line(meta), cleaned_line(meta)):
        if line:
            out.append(line)
    lone = attribution.get("lone", {})
    if lone.get("first_map"):
        fixed = lone["first_map"] - len(lone.get("removed", []))
        out.append(f"The chairman's first map had {lone['first_map']} singletons that referred to other {seat}s; "
                   + (f"a second call fixed {fixed}" if lone.get("repaired") else "no second call ran")
                   + (f", and {len(lone['removed'])} were left out." if lone.get("removed") else "."))
    ids = attribution.get("ids")
    if ids:
        first, now = len(ids["missing_first"]), len(ids["missing"])
        if first:
            out.append(f"The chairman's first map left {first} of {ids['total']} points in no section; "
                       + (f"after the fix call, {now} still were." if ids["repaired"] else
                          f"no fix call ran, so {now} still were."))
        else:
            out.append(f"The chairman placed all {ids['total']} points in a section or set them aside.")
        if now and "missing_seat" in ids:
            out.append(f"Left in no section: {len(ids['missing_seat'])} of {ids['seat_points']} seat points and "
                       f"{len(ids['missing_cross'])} of {ids['cross_notes']} cross-review notes.")
        if ids.get("placed_twice"):
            out.append(f"{len({m['id'] for m in ids['placed_twice']})} points were placed in more than one section; "
                       "each was kept in one: a clash first, then agreed, then a singleton, then set aside.")
    # In a Sweep, few calls behind a point or one call on each side of a split is the ordinary case, not a fault.
    lines = SWEEP_RULE_LINES if sweep else RULE_LINES
    broken = {k: v for k, v in rule_counts(rules).items() if v and k in lines}
    out.append("Map checks: " + ("; ".join(f"{lines[k]}: {v}" for k, v in broken.items()) if broken
                                 else "none broken") + ".")
    for stage, ch in (("Checks on the calls" if sweep else "Round one checks", r1_checks),
                      ("Cross-review checks", x_checks)):
        if ch:
            out.append(f"{stage}: {checks_line(tally(ch), len(ch))}.")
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
    shown = ("round1", "chairman") if sweep else ("round1", "cross", "chairman")
    for name in [n for n in ("round1", "cross", "chairman", "repair", "place") if n in stages or n in shown]:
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
