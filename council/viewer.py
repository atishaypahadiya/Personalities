"""report.html: a run as one self-contained page that works offline.

Three views, switched in place: the Letter (the chairman's map as a cluster
of circles, then in prose), the Notes (the work itself, with every seat's
note beside the line it quoted), and How it ran (the run at night: stages,
voices, checks). Fonts and the meadow texture are embedded, so the file has
no outside requests.
"""
from __future__ import annotations

import base64
import hashlib
import html
import json
import math
import re
import shlex
from pathlib import Path

from . import prompts
from .report import _secs, server_line, total_seconds

ASSETS = Path(__file__).parent / "assets"

# Where each seat's circle is cut from the meadow (offsets at the texture's
# 1100px display width), as in the mockups. Other seats get a seeded crop.
CROPS = {
    "prioritizer": (-40, -80), "skeptic": (-260, -420), "taste": (-520, -160), "outsider": (-760, -520),
    "realist": (-120, -560), "attacker": (-880, -240), "long-horizon": (-400, -620),
    "first-principles": (-640, -40), "auditor": (-940, -600), "simplicity": (-200, -300),
    "advocate": (-700, -380), "recruiter": (-60, -640), "engineer": (-560, -500), "aunt": (-980, -100),
}
SPRITE_W, SPRITE_H = 1100, 733
PARTS = ("strength", "weakness", "delete", "question", "double-down", "missing")
WORDS = "no one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen".split()


def esc(s: object) -> str:
    return html.escape(str(s), quote=True)


def words(n: int, cap: bool = False) -> str:
    w = WORDS[n] if 0 <= n < len(WORDS) else str(n)
    return w[:1].upper() + w[1:] if cap else w


def crop(key: str, d: float) -> tuple[int, int]:
    """Background offsets for a circle of diameter d cut from the meadow."""
    if key in CROPS and -CROPS[key][0] + d <= SPRITE_W and -CROPS[key][1] + d <= SPRITE_H:
        return CROPS[key]
    h = int(hashlib.sha256(key.encode()).hexdigest(), 16)
    x = h % max(1, int(SPRITE_W - d))
    y = (h // 7919) % max(1, int(SPRITE_H - d))
    return -x, -y


def short_name(name: str) -> str:
    return name[4:] if name.startswith("The ") else name


# --- reading a run -----------------------------------------------------------

def _read(p: Path):
    return json.loads(p.read_text())


def load(run_dir: Path) -> dict:
    meta = _read(run_dir / "run.json")
    labels = meta["labels"]                       # label -> seat id
    label_of = {sid: lab for lab, sid in labels.items()}
    bench = set((meta.get("bench") or {}).get("ids", []))
    voices = []
    for s in meta["seats"]:
        if s["id"] not in label_of:
            continue
        voices.append({"sid": s["id"], "label": label_of[s["id"]], "name": short_name(s["name"]),
                       "listener": s.get("kind") == "bench" or s["id"] in bench})
    calls, r1, cross = {}, {}, {}
    for v in voices:
        f = run_dir / "round1" / f"{v['sid']}.json"
        if f.exists():
            calls[v["sid"]] = _read(f)["result"]
            r1[v["sid"]] = calls[v["sid"]]["content"]
        g = run_dir / "cross" / f"{v['sid']}.json"
        if g.exists():
            cross[v["sid"]] = _read(g)["result"]["content"]
    amap = _read(run_dir / "angle-map.json") if (run_dir / "angle-map.json").exists() else None
    work = (run_dir / "input.md").read_text() if (run_dir / "input.md").exists() else ""

    points = []
    for v in voices:
        for field in PARTS:
            part = r1.get(v["sid"], {}).get(field)
            if isinstance(part, dict):
                points.append({"id": prompts.round1_id(v["label"], field), "sid": v["sid"], "label": v["label"],
                               "kind": "round1", "field": field, "quote": part.get("quote", ""),
                               "point": part.get("point", ""), "stakes": part.get("stakes")})
    if cross and all(v["sid"] in cross for v in voices):
        for nid, lab, kind, item in prompts.note_ids(cross, labels):
            points.append({"id": nid, "sid": labels[lab], "label": lab, "kind": kind, "field": None,
                           "quote": item.get("quote", ""), "point": item.get("point", ""), "about": item.get("label")})
    return {"meta": meta, "voices": voices, "labels": labels, "calls": calls, "points": points,
            "map": amap, "work": work}


# --- finding quotes in the work ---------------------------------------------

SMART = str.maketrans({"’": "'", "‘": "'", "“": '"', "”": '"'})


def _norm(text: str) -> tuple[str, list[int]]:
    """Lowercased letters and digits with single spaces, and for each kept
    character, where it was in the original text."""
    out, idx, space = [], [], True
    for i, ch in enumerate(text.translate(SMART).lower()):
        if ch.isalnum():
            out.append(ch)
            idx.append(i)
            space = False
        elif not space:
            out.append(" ")
            idx.append(i)
            space = True
    while out and out[-1] == " ":
        out.pop()
        idx.pop()
    return "".join(out), idx


GAP = re.compile(r"\.\.\.|…|\[[^\]]*\]")


def spans_in(text: str, quote: str) -> list[tuple[int, int]] | None:
    """Character spans of the quote in the text (each piece around an
    ellipsis), or None when it isn't there."""
    norm, idx = _norm(text)
    out, start = [], 0
    pieces = [p for p in (_norm(x)[0] for x in GAP.split(quote)) if p]
    if not pieces:
        return None
    for p in pieces:
        at = norm.find(p, start)
        if at < 0:
            at = norm.find(p)
        if at < 0:
            return None
        out.append((idx[at], idx[at + len(p) - 1] + 1))
        start = at + len(p)
    return out


MD_LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")


def blocks(work: str) -> list[dict]:
    """The work as display blocks: the digest's notes about the source first
    (smaller), then headings, list items and paragraphs."""
    head, body = "", work
    for marker in ("\n## Page text\n", "\n## Text\n"):
        if marker in work:
            head, body = work.split(marker, 1)
            break
    out = []
    if head.strip():
        out.append({"kind": "digest", "text": head.strip()})
    para: list[str] = []

    def flush():
        if para:
            out.append({"kind": "para", "text": " ".join(para)})
            para.clear()

    in_code = False
    for raw in body.splitlines():
        line = raw.rstrip()
        if line.lstrip().startswith("```"):
            in_code = not in_code
            continue
        line = MD_LINK.sub(r"\1", line).replace("**", "").replace("`", "")
        if not line.strip():
            flush()
        elif in_code:
            para.append(line.strip())
        elif m := re.match(r"^(#{1,6})\s+(.*)", line):
            flush()
            out.append({"kind": "heading", "text": m.group(2).strip()})
        elif m := re.match(r"^\s*(?:[-*+]|\d+[.)])\s+(.*)", line):
            flush()
            out.append({"kind": "item", "text": m.group(1).strip()})
        else:
            para.append(line.strip())
    flush()
    return out


def locate(points: list[dict], bl: list[dict]) -> dict[str, tuple[int, list]]:
    """For each point whose quote is in the work: (block index, spans)."""
    where = {}
    for p in points:
        if p["kind"] == "wrong" or not p["quote"]:
            continue
        for i, b in sorted(enumerate(bl), key=lambda ib: ib[1]["kind"] == "digest"):
            s = spans_in(b["text"], p["quote"])
            if s:
                where[p["id"]] = (i, s)
                break
    return where


# --- the map ------------------------------------------------------------------

def _labels_of(ids: list[str]) -> list[str]:
    return sorted({i.split("-", 1)[0] for i in ids})


def entries(run: dict) -> dict:
    """The chairman's map with the seats behind every entry. Maps from before
    point IDs have none: a singleton or a clash side is then one seat, and
    its point is found by its quote."""
    amap = run["map"] or {}
    by_label: dict[str, list[dict]] = {}
    for p in run["points"]:
        by_label.setdefault(p["label"], []).append(p)

    def find(label: str, quote: str) -> list[str]:
        q = _norm(quote)[0]
        for p in by_label.get(label, []):
            if q and (q in _norm(p["quote"])[0] or q in _norm(p["point"])[0]):
                return [p["id"]]
        return []

    def ids_of(e: dict, label: str | None = None) -> list[str]:
        if e.get("ids"):
            return list(e["ids"])
        return find(label or e.get("seat", ""), e.get("quote", "")) if (label or e.get("seat")) else []

    out = {"agreed": [], "clashes": [], "lone": [], "questions": amap.get("questions", []),
           "dropped": amap.get("dropped", [])}
    for e in amap.get("agreed", []):
        ids = ids_of(e)
        out["agreed"].append({"text": e["point"], "ids": ids, "labels": _labels_of(ids)})
    for c in amap.get("clashes", []):
        sides = []
        for s in c["sides"]:
            ids = ids_of(s, s.get("seat"))
            labs = sorted(set(_labels_of(ids)) | {s["seat"]})
            sides.append({"seat": s["seat"], "text": s["position"], "ids": ids, "labels": labs})
        counts = [len(s["labels"]) for s in sides]
        minority = len(sides) - 1 - counts[::-1].index(min(counts))   # fewest seats; on a tie, the last
        out["clashes"].append({"about": c["about"], "sides": sides, "minority": minority})
    for s in amap.get("singletons", []):
        ids = ids_of(s, s.get("seat"))
        out["lone"].append({"seat": s["seat"], "text": s["point"], "ids": ids})
    return out


def short(text: str, limit: int = 46) -> str:
    """A label for a circle: the point's first clause when it's short enough,
    else its opening words."""
    t = " ".join(text.split()).rstrip(".")
    for sep in (": ", "; ", " — ", ". ", ", "):
        head = t.split(sep, 1)[0]
        opens = len(re.findall(r"(?:^|\s)['\"‘“]", head))
        closes = len(re.findall(r"['\"’”](?=$|[\s.,;:!?])", head))
        if 3 <= len(head.split()) and len(head) <= limit and opens <= closes:
            return head
    if len(t) <= limit:
        return t
    cut = t[:limit].rsplit(" ", 1)[0].rstrip(",;:")
    return cut + "…"


# --- the cluster ---------------------------------------------------------------

W = 1240


def _label_box(text: str, maxw: float = 230) -> tuple[float, float]:
    """Estimated size of a paper strip: Newsreader 16px, about 7.6px a character."""
    w = min(maxw, len(text) * 7.6 + 22)
    lines = max(1, math.ceil(len(text) * 7.6 / (w - 20)))
    return w, 14 + lines * 21 + 21


def _overlaps(a, b, m: float = 8) -> bool:
    return not (a[0] + a[2] + m <= b[0] or b[0] + b[2] + m <= a[0] or a[1] + a[3] + m <= b[1] or b[1] + b[3] + m <= a[1])


def _hits_circle(box, c, m: float = 10) -> bool:
    x, y, w, h = box
    cx, cy, r = c
    nx, ny = min(max(cx, x), x + w), min(max(cy, y), y + h)
    return math.hypot(cx - nx, cy - ny) < r + m


def _free(c, box, circles, boxes, gap) -> bool:
    if any(math.hypot(c[0] - o[0], c[1] - o[1]) < c[2] + o[2] + gap for o in circles):
        return False
    if any(_hits_circle(b, c) for b in boxes) or any(_hits_circle(box, o) for o in circles + [c]):
        return False
    return not any(_overlaps(box, b) for b in boxes)


def _below(it, cx, cy, r):
    w, h = _label_box(it["label"])
    return (min(max(4, cx - w / 2), W - w - 4), cy + r + 10, w, h)


def pack_group(items, anchor, zone, gap, circles, boxes, top=24):
    """Each circle, with its label below it, at the first spot on a spiral out
    from the anchor where neither touches anything already placed."""
    for it in sorted(items, key=lambda it: -it["d"]):
        r = (it["d"] + (14 if it["kind"] == "clash" else 0)) / 2
        spot = None
        for i in range(6000):
            rad, ang = 9 * math.sqrt(i), i * 2.39996  # golden-angle spiral
            cx, cy = anchor[0] + rad * math.cos(ang) * 1.3, anchor[1] + rad * math.sin(ang)
            if cx - r < zone[0] or cx + r > zone[1] or cy - r < top:
                continue
            box = _below(it, cx, cy, r)
            if box[0] < zone[0] - 30 or box[0] + box[2] > zone[1] + 30:
                continue
            if _free((cx, cy, r), box, circles, boxes, gap):
                spot = ((cx, cy, r), box)
                break
        if spot is None:  # no room left near the anchor: stack under everything
            bottom = max([c[1] + c[2] for c in circles] + [b[1] + b[3] for b in boxes] + [top])
            cx, cy = (zone[0] + zone[1]) / 2, bottom + r + 20
            spot = ((cx, cy, r), _below(it, cx, cy, r))
        it["c"], it["box"] = spot
        circles.append(spot[0])
        boxes.append(spot[1])


def cluster(run: dict, ent: dict) -> tuple[list[dict], float]:
    names = {v["label"]: v["name"] for v in run["voices"]}
    items = []
    for k, a in enumerate(ent["agreed"]):
        n = max(1, len(a["labels"]))
        items.append({"kind": "agreed", "key": f"agreed-{k}", "d": min(230, 72 * math.sqrt(n)),
                      "label": short(a["text"]), "sub": f"{n} voices" if n != 1 else "1 voice"})
    for k, c in enumerate(ent["clashes"]):
        counts = [len(s["labels"]) for s in c["sides"]]
        mi = c["minority"]
        major = sorted((n for j, n in enumerate(counts) if j != mi), reverse=True)
        items.append({"kind": "clash", "key": f"clash-{k}", "d": min(200, 60 * math.sqrt(sum(counts))),
                      "label": short(c["about"]), "sub": " against ".join(str(n) for n in major + [counts[mi]])})
    for k, s in enumerate(ent["lone"]):
        items.append({"kind": "lone", "key": f"lone-{k}", "d": 56, "label": short(s["text"], 40),
                      "sub": names.get(s["seat"], s["seat"])})
    agreed = [it for it in items if it["kind"] == "agreed"]
    clash = [it for it in items if it["kind"] == "clash"]
    lone = [it for it in items if it["kind"] == "lone"]

    circles, boxes = [], []
    right = 960 if lone else W - 20
    if agreed and clash:
        zones = [(agreed, (300, 230), (20, 560), 16), (clash, ((580 + right) / 2, 250), (580, right), 40)]
    else:
        zones = [(agreed or clash, (right / 2, 240), (20, right), 16 if agreed else 40)]
    for group, anchor, zone, gap in zones:
        pack_group(group, anchor, zone, gap, circles, boxes)

    # Lone points drift down the right edge, each with its label beside it.
    y = 40
    for k, it in enumerate(lone):
        r = it["d"] / 2
        w, h = _label_box(it["label"], 196)
        cx = 1000 + (18 if k % 2 else 0)
        while True:
            cy = y + max(r, h / 2)
            box = (cx + r + 14, cy - h / 2, w, h)
            if _free((cx, cy, r), box, circles, boxes, 16):
                break
            y += 12
        it["c"], it["box"] = (cx, cy, r), box
        circles.append(it["c"])
        boxes.append(box)
        y = cy + max(r, h / 2) + 18
    height = max([b[1] + b[3] for b in boxes] + [c[1] + c[2] for c in circles] + [360]) + 24
    return agreed + clash + lone, height


# --- html pieces ----------------------------------------------------------------

def seed(key: str, d: float, extra: str = "") -> str:
    x, y = crop(key, d)
    return (f'<span class="seed" aria-hidden="true" style="width:{d:.0f}px;height:{d:.0f}px;'
            f'background-position:{x}px {y}px;{extra}"></span>')


def cluster_html(items: list[dict], height: float) -> str:
    out = [f'<div class="cluster" style="height:{height:.0f}px">']
    for k, it in enumerate(items):
        cx, cy, r = it["c"]
        d = it["d"]
        if it["kind"] == "clash":
            half = d / 2
            x, y = crop(it["key"], d)
            pos = f"background-position:{x}px {y}px"
            out.append(
                f'<span class="split" aria-hidden="true" style="left:{cx - half - 7:.0f}px;top:{cy - half:.0f}px;'
                f'width:{d + 14:.0f}px;height:{d:.0f}px">'
                f'<span class="half" style="width:{half:.0f}px;height:{d:.0f}px;border-radius:{half:.0f}px 0 0 {half:.0f}px">'
                f'<span class="seed flat" style="width:{d:.0f}px;height:{d:.0f}px;{pos}"></span></span>'
                f'<span class="half" style="width:{half:.0f}px;height:{d:.0f}px;border-radius:0 {half:.0f}px {half:.0f}px 0">'
                f'<span class="seed flat warm" style="width:{d:.0f}px;height:{d:.0f}px;margin-left:-{half:.0f}px;{pos}"></span>'
                f'</span></span>')
        else:
            drift = ' float' if it["kind"] == "lone" else ""
            delay = f"animation-delay:{-2.4 * k % 9:.1f}s;" if drift else ""
            out.append(f'<span class="dot{drift}" aria-hidden="true" style="left:{cx - r:.0f}px;top:{cy - r:.0f}px;{delay}">'
                       f'{seed(it["key"], d, "box-shadow:0 20px 40px -24px rgba(15,59,30,.6)")}</span>')
        bx, by, bw, _ = it["box"]
        out.append(f'<span class="strip" style="left:{bx:.0f}px;top:{by:.0f}px;width:{bw:.0f}px">'
                   f'{esc(it["label"])}<span class="sub">{esc(it["sub"])}</span></span>')
    out.append("</div>")
    return "".join(out)


def ink(text: str, spans: list[tuple[int, int, str]]) -> str:
    """The block's text with quoted spans marked; data-v lists the voices
    that quoted each span, so one voice can be shown on its own."""
    if not spans:
        return f'<span class="ghost">{esc(text)}</span>'
    cuts = sorted({0, len(text)} | {a for a, _, _ in spans} | {b for _, b, _ in spans})
    out = []
    for a, b in zip(cuts, cuts[1:]):
        who = sorted({v for s, e, v in spans if s <= a and b <= e})
        seg = esc(text[a:b])
        out.append(f'<span class="q ink" data-v="{esc(" ".join(who))}">{seg}</span>' if who else
                   f'<span class="ghost">{seg}</span>')
    return "".join(out)


def bubble(p: dict, voice: dict, extra: str = "", tint: bool = False, folded: bool = False) -> str:
    cls = "bubble" + (" warm" if tint else "") + (" folded" if folded else "")
    hidden = " hidden" if folded else ""
    return (f'<div class="{cls}" data-voice="{esc(voice["sid"])}"{hidden}>{seed(voice["sid"], 30)}<div>'
            f'<div class="who">{esc(voice["name"])}</div><p>{esc(p["point"])}</p>{extra}</div></div>')


SPLIT_MARK = ('<div class="splitmark"><svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true">'
              '<path d="M8 2a7 7 0 0 0 0 14z" fill="#3E7D3A"/><path d="M10 2a7 7 0 0 1 0 14z" fill="#9C4A24"/>'
              '</svg>They split here</div>')


def notes_html(run: dict, ent: dict, bl: list[dict], where: dict) -> str:
    voices = {v["sid"]: v for v in run["voices"]}
    by_id = {p["id"]: p for p in run["points"]}
    # Cross-review "wrong" notes, shown under the point they answer.
    answers_raw: dict[str, list[str]] = {}
    for p in run["points"]:
        if p["kind"] != "wrong":
            continue
        target = [q for q in run["points"] if q["label"] == p["about"] and q["kind"] == "round1"]
        qn = _norm(p["quote"])[0]
        for q in target:
            if qn and (qn in _norm(q["quote"])[0] or qn in _norm(q["point"])[0]):
                answers_raw.setdefault(q["id"], []).append(
                    f'<p class="answered">{esc(voices[p["sid"]]["name"])}, in cross-review: {esc(p["point"])}</p>')
                break
    answers = {}
    for qid, lines in answers_raw.items():
        more = ""
        if len(lines) > 1:
            more = (f'<details class="replies"><summary>{words(len(lines) - 1, cap=True)} more '
                    f'{"reply" if len(lines) == 2 else "replies"} in cross-review</summary>{"".join(lines[1:])}</details>')
        answers[qid] = [lines[0] + more]
    agreed_of = {i: k for k, a in enumerate(ent["agreed"]) for i in a["ids"]}
    side_of = {i: (k, j) for k, c in enumerate(ent["clashes"]) for j, s in enumerate(c["sides"]) for i in s["ids"]}
    names = {v["label"]: v["name"] for v in run["voices"]}

    here: dict[int, list[str]] = {}
    for pid, (b, _) in where.items():
        here.setdefault(b, []).append(pid)
    order = {p["id"]: n for n, p in enumerate(run["points"])}

    out, quiet = [], False
    for i, b in enumerate(bl):
        pids = sorted(here.get(i, []), key=order.get)
        spans = [(s, e, by_id[pid]["sid"]) for pid in pids for s, e in where[pid][1]]
        tag = {"heading": "h2", "digest": "p"}.get(b["kind"], "p")
        text = ink(b["text"], spans)
        if not pids:
            if quiet:  # a run of untouched blocks shares one "no one stopped here"
                out[-1] = out[-1].replace("<!--more-->", f'<{tag} class="work {b["kind"]}">{text}</{tag}><!--more-->')
                continue
            out.append(f'<div class="row" id="notes-p{i}"><div class="text"><{tag} class="work {b["kind"]}">{text}</{tag}>'
                       f'<!--more--></div><div class="side"><p class="nobody">No one stopped here.</p></div></div>')
            quiet = True
            continue
        quiet = False
        side, done = [], set()
        for pid in pids:
            if pid in done:
                continue
            p = by_id[pid]
            extra = "".join(answers.get(pid, []))
            if pid in side_of:
                k, _ = side_of[pid]
                group = [q for q in pids if q in side_of and side_of[q][0] == k]
                sides_here = {side_of[q][1] for q in group}
                if len(sides_here) > 1:
                    c = ent["clashes"][k]
                    ordered = sorted(group, key=lambda q: (side_of[q][1] == c["minority"], order[q]))
                    first_minor = True
                    for q in ordered:
                        minor = side_of[q][1] == c["minority"]
                        if minor and first_minor:
                            side.append(SPLIT_MARK)
                            first_minor = False
                        side.append(bubble(by_id[q], voices[by_id[q]["sid"]], "".join(answers.get(q, [])), tint=minor))
                        done.add(q)
                    continue
            if pid in agreed_of:
                k = agreed_of[pid]
                same = [q for q in pids if agreed_of.get(q) == k and q not in done and q != pid]
                more = [by_id[q] for q in same]
                if more:
                    who = sorted({names[q["label"]] for q in more} - {voices[p["sid"]]["name"]})
                    n = len(more)
                    line = (f'{words(n, cap=True)} more read it the same way'
                            + (f': {esc(", ".join(who[:-1]) + " and " + who[-1] if len(who) > 1 else who[0])}.'
                               if who else "."))
                    extra += f'<p class="more">{line}</p>'
                side.append(bubble(p, voices[p["sid"]], extra))
                done.add(pid)
                for q in same:
                    side.append(bubble(by_id[q], voices[by_id[q]["sid"]], "".join(answers.get(q, [])), folded=True))
                    done.add(q)
                continue
            side.append(bubble(p, voices[p["sid"]], extra))
            done.add(pid)
        out.append(f'<div class="row" id="notes-p{i}"><div class="text"><{tag} class="work {b["kind"]}">{text}</{tag}></div>'
                   f'<div class="side">{"".join(side)}</div></div>')
    loose = [p for p in run["points"] if p["kind"] == "round1" and p["id"] not in where]
    if loose:
        out.append('<div class="row loose"><div class="text"><h2 class="work heading">Not quoted from the work</h2>'
                   '<p class="hint">These points quote something the work doesn\'t say word for word.</p></div><div class="side">'
                   + "".join(bubble(p, voices[p["sid"]], "".join(answers.get(p["id"], []))) for p in loose)
                   + "</div></div>")
    return "".join(out)


def _who(labels: list[str], names: dict[str, str]) -> str:
    ns = [names.get(l, l) for l in labels]
    if len(ns) == 1:
        return ns[0]
    if len(ns) <= 3:
        return ", ".join(ns[:-1]) + " and " + ns[-1]
    return f"{words(len(ns), cap=True)} voices"


def letter_prose(run: dict, ent: dict, where: dict) -> str:
    names = {v["label"]: v["name"] for v in run["voices"]}

    def see(ids: list[str]) -> str:
        for i in ids:
            if i in where:
                return f' <a class="see" href="#notes-p{where[i][0]}">See the line</a>'
        return ""

    out = []
    if ent["agreed"]:
        out.append('<section class="prose half"><h2>Where they agreed</h2>'
                   + "".join(f'<p>{esc(a["text"])}{see(a["ids"])}</p>' for a in ent["agreed"])
                   + "</section>")
    if ent["clashes"]:
        paras = []
        for c in ent["clashes"]:
            sides = " ".join(f'{esc(_who(s["labels"], names))}: {esc(s["text"])}' for s in c["sides"])
            paras.append(f'<p><span class="lead">{esc(c["about"].rstrip("."))}.</span> {sides}'
                         f'{see([i for s in c["sides"] for i in s["ids"]])}</p>')
        out.append('<section class="prose half"><h2>Where they split</h2>' + "".join(paras) + "</section>")
    if ent["lone"]:
        out.append('<section class="prose wide"><h2>Only one voice saw these</h2>'
                   + "".join(f'<p><span class="lead">{esc(names.get(s["seat"], s["seat"]))}.</span> {esc(s["text"])}'
                             f'{see(s["ids"])}</p>' for s in ent["lone"]) + "</section>")
    if ent["questions"]:
        out.append('<section class="prose wide"><h2>Questions to sit with</h2>'
                   + "".join(f"<p>{esc(q)}</p>" for q in ent["questions"]) + "</section>")
    dropped = ent["dropped"]
    if dropped:
        n = sum(len(d["ids"]) for d in dropped)
        counts: dict[str, int] = {}
        for d in dropped:
            r = d["reason"] if d["reason"] in prompts.DROP_REASONS else "other reasons"
            counts[r] = counts.get(r, 0) + len(d["ids"])
        why = ", ".join(f"{k} ({v})" for k, v in sorted(counts.items(), key=lambda kv: -kv[1]))
        out.append(f'<p class="hint wide">The chair left {n} points out of the map: {esc(why)}.</p>')
    return "".join(out)


def run_html(run: dict, ent: dict) -> str:
    meta = run["meta"]
    st = meta.get("stages", {})
    chair_s = (st.get("chairman", {}).get("wall_s") or 0) + (st.get("repair", {}).get("wall_s") or 0)
    stages = [("Alone", st.get("round1", {}).get("wall_s")),
              ("Together, names hidden", st.get("cross", {}).get("wall_s")),
              ("The chair writes", chair_s or None)]
    stage_html = "".join(f'<li><span class="done" aria-hidden="true"></span><span>{esc(n)}</span>'
                         f'<span class="t">{esc(_secs(s)) if s else "skipped"}</span></li>' for n, s in stages)
    voices_html, answers_html = [], []
    for k, v in enumerate(run["voices"]):
        call = run["calls"].get(v["sid"], {})
        secs = call.get("seconds")
        toks = call.get("generated_tokens")
        status = " · ".join(x for x in (_secs(secs) if secs else "", f"{toks} tokens" if toks else "") if x)
        pressed = "true" if k == 0 else "false"
        voices_html.append(
            f'<li><button type="button" class="voice" data-sid="{esc(v["sid"])}" aria-pressed="{pressed}">'
            f'<span class="ringwrap">{seed(v["sid"], 40)}</span><span class="vn">{esc(v["name"])}</span>'
            f'<span class="vs">{esc(status or "finished")}</span></button></li>')
        content = call.get("content", {})
        parts = "".join(f'<div class="part"><span class="pn">{esc(f.replace("-", " "))}</span>'
                        f'<p>{esc(content[f]["point"])}</p></div>' for f in PARTS if isinstance(content.get(f), dict))
        answers_html.append(f'<div class="answer" data-sid="{esc(v["sid"])}"{"" if k == 0 else " hidden"}>'
                            f'<div class="writer">{seed(v["sid"], 26)}{esc(v["name"])}, round one</div>{parts}'
                            f'<span class="caret" aria-hidden="true"></span></div>')

    checks = meta.get("checks", {})
    found = [src for c in checks.get("round1", {}).values() for src in c.get("quotes", {}).values()]
    lines = []
    if found:
        lines.append(f"{found.count('work')} of {len(found)} round-one quotes were found in the work.")
    scrubbed = st.get("cross", {}).get("names_scrubbed")
    if scrubbed is not None:
        lines.append(f"Seat names taken out of cross-review notes: {scrubbed}.")
    chair = checks.get("chairman", {})
    ids = chair.get("ids") or {}
    if ids.get("total"):
        left = ids.get("missing")
        left = len(left) if isinstance(left, list) else (left or 0)
        lines.append(f"The chair placed {ids['total'] - left} of {ids['total']} points in the map or set them aside "
                     f"with a reason{' after one fix call' if ids.get('repaired') else ''}.")
    flat = chair.get("singletons", []) + [o for side in chair.get("clashes", []) for o in side]
    if flat:
        ok = sum(1 for o in flat if o == "ok")
        lines.append(f"{ok} of {len(flat)} attributions are in the named seat's own words.")
    cached = sum(st.get(s, {}).get("cached_tokens") or 0 for s in st)
    prompt = sum(st.get(s, {}).get("prompt_tokens") or 0 for s in st)
    if cached + prompt:
        lines.append(f"{round(100 * cached / (cached + prompt))}% of prompt tokens came from the cache.")
    if meta.get("server"):
        lines.append(server_line(meta["server"]) + ".")
    return (f'<div class="nightmain"><div class="speaking">{"".join(answers_html)}</div>'
            f'<ol class="stages" aria-label="Stages">{stage_html}</ol></div>'
            f'<ul class="voices" aria-label="Every voice">{"".join(voices_html)}</ul>'
            f'<section class="checks"><h2>Checks</h2>{"".join(f"<p>{esc(l)}</p>" for l in lines)}</section>'
            + WAVES)


WAVES = ('<div class="waves" aria-hidden="true"><svg class="drift" width="2880" height="140" viewBox="0 0 2880 140">'
         + "".join(f'<path d="M0 {60 + 6 * k} C 240 {20 + 9 * k}, 480 {110 - 7 * k}, 720 {60 + 3 * k} S 1200 {20 + 8 * k}, '
                   f'1440 {70 - 4 * k} S 1920 {100 - 6 * k}, 2160 {60 + 5 * k} S 2640 {30 + 4 * k}, 2880 {60 + 6 * k}" '
                   f'fill="none" stroke="rgba(214,236,180,{0.16 + 0.05 * k:.2f})" stroke-width="1"/>' for k in range(5))
         + "</svg></div>")


# --- the page -----------------------------------------------------------------

def _b64(name: str) -> str:
    return base64.b64encode((ASSETS / name).read_bytes()).decode()


def fonts_css() -> str:
    faces = [("Fraunces", "fonts/fraunces.woff2", "200 700"), ("Newsreader", "fonts/newsreader.woff2", "300 600"),
             ("Urbanist", "fonts/urbanist.woff2", "200 800")]
    return "".join(f'@font-face{{font-family:"{f}";src:url(data:font/woff2;base64,{_b64(p)}) format("woff2");'
                   f'font-weight:{w};font-style:normal;font-display:swap}}' for f, p, w in faces)


def display_source(meta: dict) -> str:
    src = str(meta.get("source") or "")
    if re.match(r"https?://", src):
        return re.sub(r"^https?://(www\.)?", "", src).rstrip("/")
    return meta.get("title") or src or "The work"


def render(run_dir: Path) -> str:
    run = load(run_dir)
    meta = run["meta"]
    ent = entries(run)
    bl = blocks(run["work"])
    where = locate(run["points"], bl)
    items, height = cluster(run, ent)
    title = display_source(meta)
    seats = [v for v in run["voices"] if not v["listener"]]
    listeners = [v for v in run["voices"] if v["listener"]]
    who = f"{words(len(seats))} seats" + (f" and {words(len(listeners))} listeners" if listeners else "")
    when = meta.get("created", "")[:10]
    secs = total_seconds(meta)
    source = str(meta.get("source") or "")
    cmd = "council review " + shlex.quote(source) if source and source != "text" else "council review"

    filters = "".join(
        f'<button type="button" class="pick" data-sid="{esc(v["sid"])}" aria-pressed="false" aria-label="{esc(v["name"])}" '
        f'title="{esc(v["name"])}">{seed(v["sid"], 36)}</button>' for v in run["voices"])
    vals = {
        "fonts": fonts_css(), "css": CSS.replace("{{meadow}}", _b64("meadow.jpg")), "js": JS,
        "title": esc(title), "title_h1": re.sub(r"([/.])", r"\1<wbr>", esc(title)), "cmd": esc(cmd),
        "letter_line": esc(f"From the chair, after {who}. Not a verdict, the lay of the land."),
        "cluster": cluster_html(items, height) if items else "",
        "prose": letter_prose(run, ent, where),
        "notes_line": esc(f"{words(len(run['voices']), cap=True)} voices, {when}, {_secs(secs)}. "
                          "The lines in dark ink are the ones somebody stopped at."),
        "filters": filters, "notes": notes_html(run, ent, bl, where),
        "run_line": esc(f"Read {title} · {_secs(secs)}"), "run": run_html(run, ent),
    }
    # One pass, so text from the work can never be read as a placeholder.
    return re.sub(r"\{\{(\w+)\}\}", lambda m: vals[m.group(1)], TEMPLATE)


def write(run_dir: Path) -> Path:
    out = run_dir / "report.html"
    out.write_text(render(run_dir))
    return out


CSS = """
:root{--ink:#13241A;--ink2:#4B5A4D;--forest:#0F3B1E;--link:#29622F;--paper:#FFFDF7;--warm:#F9EED2;
--ghost:rgba(19,36,26,.24);--night:#07130C;--moon:#EFEADB;--moon2:rgba(239,234,219,.72);
--mist:linear-gradient(180deg,#CFD8D6 0%,#E3E7E1 45%,#EEF0EA 100%);
--serif:"Newsreader",Georgia,serif;--display:"Fraunces",Georgia,serif;--ui:"Urbanist",system-ui,sans-serif}
*{box-sizing:border-box}
html{background:#EEF0EA}
body{margin:0;min-height:100vh;color:var(--ink);font-family:var(--ui);background:var(--mist) no-repeat;background-size:100% 100vh;background-color:#EEF0EA}
a{color:inherit}
button{font:inherit;color:inherit}
button:focus-visible,a:focus-visible{outline:2px solid var(--link);outline-offset:3px}
.seed{display:inline-block;flex:none;border-radius:50%;background-image:url(data:image/jpeg;base64,{{meadow}});background-size:1100px auto}
.seed.flat{display:block;border-radius:0}
.seed.warm{filter:sepia(.75) saturate(1.6) hue-rotate(-18deg) brightness(.92)}
header.top{display:flex;flex-wrap:wrap;align-items:center;gap:12px 44px;padding:26px 48px;max-width:1400px;margin:0 auto}
.mark{font-family:var(--display);font-size:27px;font-weight:340;letter-spacing:-.01em}
nav.views{display:flex;flex-wrap:wrap;gap:4px 28px;font-size:16px}
nav.views a{color:var(--ink2);text-decoration:none;padding:12px 0}
nav.views a[aria-current=page]{color:var(--ink);font-weight:600}
.again{margin-left:auto;display:flex;align-items:center;gap:14px;font-size:15px;color:var(--ink2)}
.primary{color:#F1ECDF;background:var(--forest);border:none;padding:13px 22px;border-radius:999px;font-weight:600;cursor:pointer}
.wrap{max-width:1400px;margin:0 auto;padding:0 48px}
h1.big{margin:0;max-width:1120px;font-family:var(--display);font-weight:270;font-size:clamp(42px,6vw,86px);line-height:1;letter-spacing:-.028em;overflow-wrap:break-word}
.line{margin:26px 0 0;font-size:17px;color:var(--ink2)}
.clusterbox{overflow-x:auto;margin-top:50px}
.cluster{position:relative;width:1240px;margin:0 auto}
.cluster .dot,.cluster .split{position:absolute}
.cluster .split{display:flex;gap:14px}
.cluster .half{overflow:hidden}
.strip{position:absolute;background:var(--paper);padding:6px 10px 7px;font-family:var(--serif);font-size:16px;line-height:1.3;box-shadow:0 6px 14px -10px rgba(15,59,30,.5)}
.strip .sub{display:block;font-family:var(--ui);font-size:12.5px;color:var(--ink2);margin-top:2px}
@keyframes float{0%,100%{transform:translate(0,0)}50%{transform:translate(6px,-8px)}}
.float{animation:float 9s ease-in-out infinite}
.legend{margin:8px 0 0;font-size:15px;color:var(--ink2);max-width:900px}
.letterprose{display:flex;flex-wrap:wrap;gap:80px 110px;padding:110px 0 150px}
.prose.half{flex:1 1 460px;max-width:600px}
.prose.wide,.hint.wide{flex:1 1 100%}
.prose h2{margin:0 0 22px;font-family:var(--display);font-weight:300;font-size:38px;line-height:1.1;letter-spacing:-.015em}
.prose p{margin:0 0 18px;font-family:var(--serif);font-weight:340;font-size:21px;line-height:1.6;max-width:900px}
.prose .lead{font-weight:500}
.see{font-family:var(--ui);font-size:15px;color:var(--link)}
.hint{font-size:15px;color:var(--ink2);margin:0}
.prose p.hint{font-family:var(--ui);font-size:15px}
.filters{display:flex;flex-wrap:wrap;align-items:center;gap:10px 6px;margin-top:34px}
.everyone{height:44px;padding:0 18px;border:none;border-radius:999px;cursor:pointer;background:transparent;font-size:15px;font-weight:500;margin-right:8px}
.everyone[aria-pressed=true]{background:var(--forest);color:#F1ECDF;font-weight:600}
.pick{display:inline-grid;place-items:center;width:48px;height:48px;padding:0;border:none;border-radius:50%;background:transparent;cursor:pointer;transition:box-shadow .2s ease,opacity .2s ease}
body.focus .pick{opacity:.45}
.pick[aria-pressed=true]{box-shadow:0 0 0 2.5px var(--forest);opacity:1!important}
.focusname{margin-left:12px;font-size:15px;color:var(--ink2)}
.plaintoggle{margin-left:auto;height:44px;padding:0 4px;border:none;background:transparent;font-size:15px;color:var(--link);text-decoration:underline;cursor:pointer}
.notes{padding:40px 0 60px}
.row{display:flex;flex-wrap:wrap;gap:24px 64px;padding:20px 0}
.row .text{flex:1 1 560px;max-width:720px}
.row .side{flex:1 1 340px;max-width:470px;display:flex;flex-direction:column;gap:14px}
.work{margin:0 0 .4em;font-family:var(--serif);font-weight:300;font-size:clamp(22px,2.2vw,30px);line-height:1.45;letter-spacing:-.005em;overflow-wrap:anywhere}
.work.heading{font-weight:400;font-size:clamp(26px,2.6vw,36px)}
.work.digest{font-family:var(--ui);font-size:16px;line-height:1.6;white-space:pre-line}
.ghost{color:var(--ghost)}
.q{color:var(--ghost)}
.q.ink{color:var(--ink);font-weight:420}
body.plain .ghost,body.plain .q{color:var(--ink)}
.bubble{display:flex;gap:14px;align-items:flex-start;background:var(--paper);border-radius:26px;padding:18px 22px;box-shadow:0 18px 40px -26px rgba(15,59,30,.5);transition:opacity .35s ease}
.bubble.warm{background:var(--warm)}
.bubble.dim{opacity:.18}
.bubble .who{font-size:14px;font-weight:650;color:var(--ink2)}
.bubble p{margin:4px 0 0;font-size:17px;line-height:1.45}
.bubble p.more{margin-top:6px;font-size:14px;color:var(--ink2)}
.replies summary{margin-top:6px;font-size:14px;color:var(--link);cursor:pointer}
.bubble p.answered{margin-top:8px;font-size:14px;line-height:1.4;color:var(--link)}
.splitmark{display:flex;align-items:center;gap:10px;padding-left:22px;font-size:14px;font-weight:650;color:#8F4420}
.nobody{margin:6px 0 0 4px;font-family:var(--serif);font-size:18px;color:var(--ink2)}
body[data-view=run]{background:var(--night);color:var(--moon)}
body[data-view=run] .mark{color:var(--moon)}
body[data-view=run] nav.views a{color:var(--moon2)}
body[data-view=run] nav.views a[aria-current=page]{color:var(--moon)}
body[data-view=run] .again{color:var(--moon2)}
body[data-view=run] .primary{background:rgba(239,234,219,.12);color:var(--moon)}
#view-run{background:var(--night);color:var(--moon);position:relative;overflow:hidden;padding-bottom:20px}
#view-run .glow{position:absolute;right:-20%;top:-30%;width:80%;height:90%;background:radial-gradient(50% 50% at 50% 50%,rgba(46,120,52,.42),rgba(7,19,12,0) 70%);filter:blur(40px);pointer-events:none}
#view-run .wrap{position:relative}
.runline{margin:0;padding-top:30px;font-size:16px;color:var(--moon2)}
.nightmain{display:flex;flex-wrap:wrap;gap:48px 80px;align-items:flex-end;padding-top:30px}
.speaking{flex:999 1 640px;min-width:0}
.writer{display:flex;align-items:center;gap:12px;font-size:15px;color:var(--moon2);margin-bottom:22px}
.part{margin:0 0 22px}
.part .pn{font-size:14px;color:var(--moon2)}
.part p{margin:4px 0 0;max-width:980px;font-weight:300;font-size:clamp(22px,2.4vw,32px);line-height:1.3;letter-spacing:-.01em}
.caret{display:inline-block;width:3px;height:1.6em;background:#CFE8A6;animation:blink 1.1s step-end infinite}
@keyframes blink{0%,49%{opacity:1}50%,100%{opacity:0}}
.stages{flex:1 1 220px;list-style:none;margin:0;padding:0 0 10px;display:flex;flex-direction:column;gap:16px;font-size:17px}
.stages li{display:flex;align-items:center;gap:12px}
.stages .done{width:10px;height:10px;border-radius:50%;background:#CFE8A6}
.stages .t{margin-left:auto;color:var(--moon2);font-size:15px;white-space:nowrap;padding-left:12px}
.voices{list-style:none;margin:70px 0 0;padding:0;display:flex;flex-wrap:wrap;gap:18px 6px}
.voices li{flex:1 1 0;min-width:76px}
.voice{width:100%;display:flex;flex-direction:column;align-items:center;gap:10px;text-align:center;background:none;border:none;color:var(--moon);cursor:pointer;padding:8px 4px;border-radius:14px}
.ringwrap{position:relative;display:inline-grid;place-items:center;border-radius:50%}
.voice[aria-pressed=true] .ringwrap{box-shadow:0 0 0 4px var(--night),0 0 0 5.5px rgba(200,230,150,.8)}
.vn{font-size:13px;line-height:1.25}
.vs{font-size:12px;color:rgba(239,234,219,.66)}
.checks{margin-top:70px;max-width:900px}
.checks h2{margin:0 0 16px;font-family:var(--display);font-weight:300;font-size:30px}
.checks p{margin:0 0 8px;font-size:16px;line-height:1.5;color:var(--moon2)}
.waves{position:relative;height:150px;margin-top:40px;overflow:hidden}
.waves svg{position:absolute;left:0;bottom:0}
@keyframes drift{from{transform:translateX(0)}to{transform:translateX(-1440px)}}
.drift{animation:drift 26s linear infinite}
@media (prefers-reduced-motion:reduce){.float,.drift,.caret{animation:none}.bubble,.pick{transition:none}}
@media (max-width:700px){header.top{padding:18px 16px;gap:8px 20px}.wrap{padding:0 16px}.again{margin-left:0}
.letterprose{padding:60px 0 90px;gap:50px}.prose h2{font-size:30px}.prose p{font-size:19px}.row .text,.row .side{flex-basis:100%}}
"""

JS = r"""
(function(){
var views=['letter','notes','run'];
var reduce=window.matchMedia('(prefers-reduced-motion: reduce)').matches;
function show(hash,jump){
  var v=(hash||'').replace('#',''),target=null;
  if(v.indexOf('notes-')===0){target=v;v='notes'}
  if(views.indexOf(v)<0)v='letter';
  document.body.dataset.view=v;
  views.forEach(function(id){document.getElementById('view-'+id).hidden=id!==v});
  document.querySelectorAll('[data-nav]').forEach(function(a){
    if(a.dataset.nav===v)a.setAttribute('aria-current','page');else a.removeAttribute('aria-current')});
  if(target){var el=document.getElementById(target);if(el){el.scrollIntoView({block:'center',behavior:reduce?'auto':'smooth'})}}
  else if(jump){window.scrollTo(0,0)}
}
window.addEventListener('hashchange',function(){show(location.hash,true)});
show(location.hash,false);

var current=null;
var bubbles=[].slice.call(document.querySelectorAll('.bubble'));
var quoted=[].slice.call(document.querySelectorAll('.q'));
var picks=[].slice.call(document.querySelectorAll('.pick'));
var everyone=document.querySelector('.everyone');
var focusName=document.querySelector('.focusname');
function pick(sid){
  current=(current===sid)?null:sid;
  document.body.classList.toggle('focus',!!current);
  everyone.setAttribute('aria-pressed',current?'false':'true');
  picks.forEach(function(b){b.setAttribute('aria-pressed',b.dataset.sid===current?'true':'false')});
  focusName.textContent=current?document.querySelector('.pick[data-sid="'+current+'"]').getAttribute('aria-label'):'';
  bubbles.forEach(function(b){
    var mine=!current||b.dataset.voice===current;
    b.classList.toggle('dim',!mine);
    if(b.classList.contains('folded'))b.hidden=!(current&&b.dataset.voice===current);
  });
  quoted.forEach(function(s){s.classList.toggle('ink',!current||s.dataset.v.split(' ').indexOf(current)>=0)});
}
picks.forEach(function(b){b.addEventListener('click',function(){pick(b.dataset.sid)})});
everyone.addEventListener('click',function(){if(current)pick(current)});

var plain=document.querySelector('.plaintoggle');
plain.addEventListener('click',function(){
  var on=document.body.classList.toggle('plain');
  plain.setAttribute('aria-pressed',on?'true':'false');
  plain.textContent=on?'Fade the unquoted text':'Show all the text';
});

var voices=[].slice.call(document.querySelectorAll('.voice'));
voices.forEach(function(b){b.addEventListener('click',function(){
  voices.forEach(function(o){o.setAttribute('aria-pressed',o===b?'true':'false')});
  document.querySelectorAll('.answer').forEach(function(a){a.hidden=a.dataset.sid!==b.dataset.sid});
})});

var again=document.querySelector('.primary'),said=document.querySelector('.copied');
again.addEventListener('click',function(){
  var cmd=again.dataset.cmd;
  function done(){said.textContent='Copied: '+cmd}
  function fallback(){var t=document.createElement('textarea');t.value=cmd;document.body.appendChild(t);t.select();
    try{document.execCommand('copy');done()}catch(e){said.textContent=cmd}document.body.removeChild(t)}
  if(navigator.clipboard&&navigator.clipboard.writeText){navigator.clipboard.writeText(cmd).then(done,fallback)}else{fallback()}
});
})();
"""

TEMPLATE = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{{title}} · personalities</title>
<style>{{fonts}}{{css}}</style>
</head>
<body data-view="letter">
<header class="top">
  <span class="mark">personalities</span>
  <nav class="views" aria-label="This review">
    <a href="#letter" data-nav="letter" aria-current="page">Letter</a>
    <a href="#notes" data-nav="notes">Notes</a>
    <a href="#run" data-nav="run">How it ran</a>
  </nav>
  <div class="again"><span class="copied" role="status"></span><button type="button" class="primary" data-cmd="{{cmd}}">Review again</button></div>
</header>
<main>
<section id="view-letter" class="view" aria-label="Letter">
  <div class="wrap" style="padding-top:60px">
    <h1 class="big">{{title_h1}}</h1>
    <p class="line">{{letter_line}}</p>
  </div>
  <div class="wrap">
    <div class="clusterbox" role="img" aria-label="Every point in the map, sized by how many voices raised it. The same points are written out below.">{{cluster}}</div>
    <p class="legend">Bigger means more voices raised it. Close together means they agreed. A circle cut in two is a point they split on; the warm half is the side with fewer voices. The small ones drifting off were seen by one voice only.</p>
    <div class="letterprose">{{prose}}</div>
  </div>
</section>
<section id="view-notes" class="view" aria-label="Notes">
  <div class="wrap" style="padding-top:50px">
    <h1 class="big" style="font-weight:280;font-size:clamp(40px,5.6vw,78px)">{{title_h1}}</h1>
    <p class="line" style="margin-top:22px">{{notes_line}}</p>
    <div class="filters" role="group" aria-label="Show one voice">
      <button type="button" class="everyone" aria-pressed="true">Everyone</button>
      {{filters}}
      <span class="focusname" aria-live="polite"></span>
      <button type="button" class="plaintoggle" aria-pressed="false">Show all the text</button>
    </div>
    <div class="notes">{{notes}}</div>
  </div>
</section>
<section id="view-run" class="view" aria-label="How it ran">
  <div class="glow" aria-hidden="true"></div>
  <div class="wrap">
    <p class="runline">{{run_line}}</p>
    {{run}}
  </div>
</section>
</main>
<script>{{js}}</script>
</body>
</html>
"""
