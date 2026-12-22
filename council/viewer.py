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

from . import marks as owner_marks
from . import prompts
from . import since as since_last
from .checks import strip_echoed_labels
from .inputs import ASK_KINDS
from .digest import drop_repeat
from .report import _secs, addressed_line, cleaned_line, read_line, read_note, server_line, total_seconds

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
WORDS = "no one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen".split()


def esc(s: object) -> str:
    return html.escape(str(s), quote=True)


def parts_of(answer: dict) -> list[str]:
    """The round-one parts an answer holds, in the order the seat wrote them."""
    return [f for f, part in answer.items() if f in prompts.LABELS and isinstance(part, dict)]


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
    amap = strip_echoed_labels(amap)[0] if amap else None
    scrub = scrubber(meta) if panel_mode(meta) == "sweep" else None
    if scrub and amap:
        amap = scrub_map(amap, scrub)
    work = (run_dir / "input.md").read_text() if (run_dir / "input.md").exists() else ""

    points = []
    for v in voices:
        answer = r1.get(v["sid"], {})
        for field in parts_of(answer):
            part = answer[field]
            points.append({"id": prompts.round1_id(v["label"], field), "sid": v["sid"], "label": v["label"],
                           "kind": "round1", "field": field, "quote": part.get("quote", ""),
                           "point": scrub(part.get("point", "")) if scrub else part.get("point", ""),
                           "stakes": part.get("stakes")})
    if cross and all(v["sid"] in cross for v in voices):
        for nid, lab, kind, item in prompts.note_ids(cross, labels):
            points.append({"id": nid, "sid": labels[lab], "label": lab, "kind": kind, "field": None,
                           "quote": item.get("quote", ""), "point": item.get("point", ""), "about": item.get("label")})
    image = meta.get("input", {}).get("image")
    picture = prompts.image_url(str(run_dir / image)) if image and (run_dir / image).exists() else None
    return {"meta": meta, "voices": voices, "labels": labels, "calls": calls, "points": points,
            "map": amap, "work": work, "picture": picture}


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
        lines = [re.sub(r"^(\s*h\d )(.*)", lambda m: m.group(1) + drop_repeat(m.group(2)), ln)
                 for ln in head.strip().splitlines()]
        out.append({"kind": "digest", "text": "\n".join(lines)})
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
            out.append({"kind": "heading", "text": drop_repeat(m.group(2).strip())})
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
        out["clashes"].append({"about": c["about"], "sides": sides, "minority": minority_of(sides)})
    for s in amap.get("singletons", []):
        ids = ids_of(s, s.get("seat"))
        out["lone"].append({"seat": s["seat"], "text": s["point"], "ids": ids})
    return merge(out, {p["id"]: p for p in run["points"]}, run.get("work", ""))


def panel_mode(meta: dict) -> str | None:
    """A run's mode: sweep, perspectives or quick; None for a review run some other way."""
    m = meta.get("chat_panel") or meta.get("mode")
    # Chat panels from before the modes recorded the full panel, which is Perspectives.
    return "perspectives" if m == "full" else m


def call_number(sid: str) -> int | None:
    """The k of a plain call's seat id plain-k, else None."""
    head, _, k = sid.partition("-")
    return int(k) if head == "plain" and k.isdigit() else None


def is_sweep(run: dict) -> bool:
    return panel_mode(run.get("meta") or {}) == "sweep"


def n_calls(n: int) -> str:
    return f"{n} call{'' if n == 1 else 's'}"


def unnamed(text: str, names: list[str]) -> str:
    """A message with a Sweep's call names taken out: a Sweep never names its calls."""
    for name in sorted(names, key=len, reverse=True):
        text = re.sub(rf"\b{re.escape(name)}: ", "", text)
        text = re.sub(rf"\b{re.escape(name)}\b", "a call", text)
    return text


def call_names(seats: list[dict]) -> list[str]:
    """The names a Sweep's call goes by in text: the seat name its prompt gives it (Reviewer k) and its id (plain-k).
    "Call k" is left out: "Call 3 times" and "Call 911" are ordinary English."""
    return [n for s in seats if call_number(s["id"]) is not None for n in (s["name"], s["id"])]


def scrubber(meta: dict):
    """Takes a Sweep's call names and point ids out of prose (never out of quotes, which are the work's words).
    Its prompts, the tuned plain arm's, still name each call, so the calls' points and the chair's map can.
    Only exact, case-sensitive forms are matched, so ordinary words ("call", "seat A") pass through."""
    names = call_names(meta["seats"])
    labels = "|".join(re.escape(lab) for lab in sorted(meta.get("labels", {}), key=len, reverse=True))

    def scrub(text):
        if not isinstance(text, str):
            return text
        if labels:
            text = re.sub(rf"\b(?:{labels})-point-\d+\b", "a call's point", text)
        return unnamed(text, names)
    return scrub


MAP_TEXT = ("point", "about", "position", "reason", "text")


def scrub_map(amap, scrub):
    """The chair's map with scrub applied to its prose; ids, seats and quotes are left as they are."""
    if isinstance(amap, list):
        return [scrub_map(x, scrub) for x in amap]
    if not isinstance(amap, dict):
        return amap
    out = {}
    for k, v in amap.items():
        if k == "questions":
            out[k] = [scrub(q) for q in v]
        else:
            out[k] = scrub(v) if k in MAP_TEXT else scrub_map(v, scrub)
    return out


def sweep_words(meta: dict) -> str:
    calls = [s for s in meta["seats"] if call_number(s["id"]) is not None]
    points = next((s["shape"][len("plain"):] for s in calls if str(s.get("shape", "")).startswith("plain")), "")
    return f"{words(len(calls))} plain calls" + (f" of {words(int(points))} points" if points.isdigit() else "")


def sweep_line(meta: dict) -> str:
    return f"Sweep: {sweep_words(meta)}, no facts check"


def sweep_entries(ent: dict) -> dict:
    """A Sweep's map as the chat shows it: what several calls raised, most first, then what one call raised."""
    several, once = by_calls(ent)
    return {**ent, "agreed": [{**e, "labels": _labels_of(e["ids"])} for e in several],
            "lone": [{**e, "seat": e.get("seat") or _labels_of(e["ids"])[0]}
                     for e in once if e["ids"] or e.get("seat")]}


def sweep_notes(ent: dict) -> dict[str, str]:
    """A Sweep's map entries (as sweep_entries gives them) by their first point id, each with how many calls raised it."""
    out = {e["ids"][0]: f'{e["text"]} ({n_calls(len(e["labels"]))})' for e in ent["agreed"] if e["ids"]}
    out |= {e["ids"][0]: f'{e["text"]} ({n_calls(1)})' for e in ent["lone"] if e["ids"]}
    out |= {s["ids"][0]: f'{s["text"]} ({n_calls(len(s["labels"]))})' for c in ent["clashes"] for s in c["sides"]
            if s["ids"]}
    return out


def sweep_groups(run: dict) -> list[list[str]]:
    """The point ids of each entry a Sweep shows once; a mark on any of them is the entry's."""
    several, once = by_calls(entries(run))
    return [e["ids"] for e in several + once if e["ids"]]


def by_calls(ent: dict) -> tuple[list[dict], list[dict]]:
    """A Sweep's map entries, each with how many calls raised it: those several did, most first, then the rest."""
    rows = [{**e, "calls": len(_labels_of(e["ids"]))} for e in ent["agreed"]]
    rows += [{**e, "calls": len(set(_labels_of(e["ids"])) | {e["seat"]})} for e in ent["lone"]]
    several = sorted((r for r in rows if r["calls"] > 1), key=lambda r: -r["calls"])
    return several, [r for r in rows if r["calls"] <= 1]


def minority_of(sides: list[dict]) -> int | None:
    """The side with the fewest seats (the last of them if two lower sides
    tie), or None when every side has as many as the others: evenly split."""
    counts = [len(s["labels"]) for s in sides]
    if len(set(counts)) == 1:
        return None
    return len(counts) - 1 - counts[::-1].index(min(counts))


def _same_quote(a: str, b: str) -> bool:
    """Two quotes of the same words: one inside the other and most of its length."""
    a, b = sorted((_norm(a)[0], _norm(b)[0]), key=len)
    return len(a.split()) >= 3 and a in b and len(a) >= 0.6 * len(b)


def merge(ent: dict, points: dict[str, dict], work: str = "") -> dict:
    """Each point once. A map can place the same point in several sections
    (a consensus, a clash and a singleton about one line). An agreed point or
    singleton that shares a point ID with a clash, or quotes the same words of
    the work, folds into that clash when each of its seats has a side there; a
    singleton that shares a point ID with an agreed point folds into it; agreed
    points that share an ID or quote with each other become one. Each folds
    into its one best match, so nothing chains, and no point is lost."""
    in_work = _norm(work)[0]

    def worky(q: str) -> bool:  # cross-review notes quote other seats, not the work
        pieces = [x for x in (_norm(y)[0] for y in GAP.split(q)) if x]
        return bool(pieces) and all(x in in_work for x in pieces)

    def ids(e) -> set[str]:
        return {i for s in e["sides"] for i in s["ids"]} if "sides" in e else set(e["ids"])

    def quotes(e) -> list[str]:
        return [points[i]["quote"] for i in ids(e) if i in points and points[i]["quote"] and worky(points[i]["quote"])]

    def score(a, b) -> int:
        shared = len(ids(a) & ids(b))
        same = sum(_same_quote(x, y) for x in quotes(a) for y in quotes(b))
        return shared * 10 + same

    def best(e, targets):
        scored = [(score(e, t), n, t) for n, t in enumerate(targets) if t is not e]
        scored = [x for x in scored if x[0] > 0]
        return max(scored, key=lambda x: (x[0], -x[1]))[2] if scored else None

    label = lambda i: i.split("-", 1)[0]  # noqa: E731
    gone: list[dict] = []
    shrunk: list[dict] = []
    for e in ent["agreed"] + ent["lone"]:
        c = best(e, ent["clashes"])
        if c is None:
            continue
        homes = {i: next((s for s in c["sides"] if label(i) in s["labels"]), None) for i in ids(e) - ids(c)}
        # A seat on no side of the clash has nowhere to go there, so its point stays where it was, less the
        # points the clash already shows.
        if any(s is None for s in homes.values()):
            if ids(e) & ids(c):
                e["ids"] = [i for i in e["ids"] if i not in ids(c)]
                if "labels" in e:
                    e["labels"] = _labels_of(e["ids"])
                    shrunk.append(e)
            continue
        for i, side in homes.items():
            side["ids"].append(i)
        gone.append(e)
    agreed = [a for a in ent["agreed"] if a not in gone]
    for e in sorted(agreed, key=lambda a: len(a["labels"])) + [x for x in ent["lone"] if x not in gone]:
        a = best(e, [x for x in agreed if x not in gone and len(x["labels"]) >= len(e.get("labels", [e.get("seat")]))])
        # A lone point quoting the same line may say the opposite; only the same point joins an agreement.
        if a is None or ("seat" in e and not ids(e) & ids(a)):
            continue
        a["ids"] += [i for i in e["ids"] if i not in a["ids"]]
        a["labels"] = _labels_of(a["ids"])
        gone.append(e)
    for c in ent["clashes"]:
        for s in c["sides"]:
            s["labels"] = sorted(set(_labels_of(s["ids"])) | {s["seat"]})
        c["minority"] = minority_of(c["sides"])
    keep = {k: [e for e in ent[k] if not any(e is g for g in gone)] for k in ("agreed", "lone")}
    # An agreement left with one seat after giving its shared points to a clash is that seat's lone point.
    for a in [a for a in keep["agreed"] if len(a["labels"]) < 2 and any(a is s for s in shrunk)]:
        keep["agreed"].remove(a)
        if a["labels"]:
            keep["lone"].append({"seat": a["labels"][0], "text": a["text"], "ids": a["ids"]})
    return {**ent, **keep, "merged": len(gone)}


PHRASE_END = re.compile(r"[,;:]\s|\s[—–]\s|\s(?=(?:that|which|where|when|while|because|rather than|regarding|without|"
                        r"instead of|so that|creating|making|leading|to|for|by|but)\s)")


def short(text: str, limit: int = 100) -> str:
    """A label for a circle: the whole point when it fits, else up to the last comma or dash that fits,
    else the last connective word, so a label never stops mid-phrase."""
    t = " ".join(text.split()).rstrip(".")
    if len(t) <= limit:
        return t
    # A comma or dash closes a phrase more surely than a connective word does, so those come first.
    for m in sorted(PHRASE_END.finditer(t[:limit + 1]), key=lambda m: (not m.group().strip(), -m.start())):
        head = t[:m.start()].rstrip(",;:")
        opens = len(re.findall(r"(?:^|\s)['\"‘“]", head))
        closes = len(re.findall(r"['\"’”](?=$|[\s.,;:!?])", head))
        if len(head.split()) >= 4 and opens <= closes and head.count("(") <= head.count(")"):
            return head + "…"
    if " " not in t[:limit + 1]:
        # One unbroken run (a link, say): cut at the first space after it, or keep it whole.
        end = t.find(" ", limit)
        return t if end < 0 else t[:end].rstrip(",;:") + "…"
    return t[:limit + 1].rsplit(" ", 1)[0].rstrip(",;:") + "…"


# --- the cluster ---------------------------------------------------------------

W = 1240


def _label_box(text: str, maxw: float = 230) -> tuple[float, float]:
    """Estimated size of a paper strip: Newsreader 16px, about 7.6px a character."""
    w = min(maxw, len(text) * 7.6 + 22)
    # Wrapped word by word as the browser does: with long words, a character count runs a line or two short.
    room, lines, used = (w - 20) / 7.6, 1, 0
    for word in text.split():
        if used and used + 1 + len(word) > room:
            lines, used = lines + 1, len(word)
        else:
            used += (1 if used else 0) + len(word)
    return w, 14 + lines * 21 + 21


def _overlaps(a, b, m: float = 8) -> bool:
    return not (a[0] + a[2] + m <= b[0] or b[0] + b[2] + m <= a[0] or a[1] + a[3] + m <= b[1] or b[1] + b[3] + m <= a[1])


def _hits_circle(box, c, m: float = 10) -> bool:
    x, y, w, h = box
    cx, cy, r = c
    nx, ny = min(max(cx, x), x + w), min(max(cy, y), y + h)
    return math.hypot(cx - nx, cy - ny) < r + m


LAYOUT_SEED = 7
BANDS = {"agreed": (0.04, 0.34), "clash": (0.38, 0.74), "lone": (0.84, 0.97)}  # where each kind settles, by width
SPACE = 14  # between two points and their labels


def _body(it: dict) -> tuple[float, float, float, float]:
    """The space a point takes: its circle and the label under it, as one box."""
    r, w, h = it["r"], it["lw"], it["lh"]
    half = max(r, w / 2)
    return it["x"] - half, it["y"] - r, it["x"] + half, it["y"] + r + 10 + h


def _push(a: dict, b: dict, along_y_only: bool) -> bool:
    """Move two overlapping points apart along the shorter way out (or down
    only). Returns whether they overlapped."""
    ax0, ay0, ax1, ay1 = _body(a)
    bx0, by0, bx1, by1 = _body(b)
    ox = min(ax1, bx1) - max(ax0, bx0) + SPACE
    oy = min(ay1, by1) - max(ay0, by0) + SPACE
    if ox <= 0 or oy <= 0:
        return False
    if along_y_only or oy <= ox:
        sy = 1 if (ay0 + ay1) >= (by0 + by1) else -1
        a["y"] += sy * oy / 2
        b["y"] -= sy * oy / 2
    else:
        sx = 1 if (ax0 + ax1) >= (bx0 + bx1) else -1
        a["x"] += sx * ox / 2
        b["x"] -= sx * ox / 2
    return True


def _clamp(it: dict) -> None:
    x0, y0, x1, _ = _body(it)
    it["x"] += max(0, 8 - x0) - max(0, x1 - (W - 8))
    it["y"] += max(0, 8 - y0)


def layout(items: list[dict], seed: int = LAYOUT_SEED, steps: int = 400) -> float:
    """A collision layout computed once, at build time, from a fixed seed:
    consensus pulls left, clashes to the middle, singletons to the right edge,
    and every point's label counts as part of it, so nothing touches. The
    same map always gives the same picture. Returns the height used."""
    import random

    rng = random.Random(seed)
    for it in items:
        lo, hi = BANDS[it["kind"]]
        it["x"] = W * rng.uniform(lo, hi)
        it["y"] = 280 + rng.uniform(-200, 200)
    for step in range(steps):
        heat = 1 - step / steps
        for it in items:  # back into its band if pushed out, and towards the middle line
            lo, hi = BANDS[it["kind"]]
            it["x"] += (min(max(it["x"], W * lo), W * hi) - it["x"]) * 0.2 * heat
            it["y"] += (280 - it["y"]) * 0.05 * heat
        for i, a in enumerate(items):
            for b in items[i + 1:]:
                _push(a, b, False)
        for it in items:
            _clamp(it)
    for _ in range(4000):  # settle: pairs still touching move apart vertically, which always has room
        moved = False
        for i, a in enumerate(items):
            for b in items[i + 1:]:
                moved |= _push(a, b, True)
        for it in items:
            _clamp(it)
        if not moved:
            break
    top = min((_body(it)[1] for it in items), default=0)
    for it in items:
        it["y"] += 20 - top
        r, w, h = it["r"], it["lw"], it["lh"]
        it["c"] = (it["x"], it["y"], r)
        it["box"] = (it["x"] - w / 2, it["y"] + r + 10, w, h)
    return max((_body(it)[3] for it in items), default=340) + 24


def cluster(run: dict, ent: dict) -> tuple[list[dict], float]:
    names = {v["label"]: v["name"] for v in run["voices"]}
    sweep = is_sweep(run)
    noun = "call" if sweep else "voice"
    items = []
    for k, a in enumerate(ent["agreed"]):
        n = max(1, len(a["labels"]))
        items.append({"kind": "agreed", "key": f"agreed-{k}", "d": min(230, 72 * math.sqrt(n)),
                      "label": short(a["text"]), "sub": f"{n} {noun}{'' if n == 1 else 's'}"})
    for k, c in enumerate(ent["clashes"]):
        counts = [len(s["labels"]) for s in c["sides"]]
        mi = c["minority"]
        if mi is None:
            sub = "evenly split"
        else:
            major = sorted((n for j, n in enumerate(counts) if j != mi), reverse=True)
            sub = " against ".join(str(n) for n in major + [counts[mi]])
        items.append({"kind": "clash", "key": f"clash-{k}", "d": min(200, 60 * math.sqrt(sum(counts))),
                      "label": short(c["about"]), "sub": sub, "even": mi is None})
    for k, s in enumerate(ent["lone"]):
        items.append({"kind": "lone", "key": f"lone-{k}", "d": 56, "label": short(s["text"]),
                      "sub": n_calls(1) if sweep else names.get(s["seat"], s["seat"])})
    for it in items:
        it["r"] = (it["d"] + (14 if it["kind"] == "clash" else 0)) / 2
        it["lw"], it["lh"] = _label_box(it["label"], 196 if it["kind"] == "lone" else 230)
    height = layout(items)
    return items, height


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
                f'<span class="half{"" if it.get("even") else " warm"}" style="width:{half:.0f}px;height:{d:.0f}px;border-radius:0 {half:.0f}px {half:.0f}px 0">'
                f'<span class="seed flat" style="width:{d:.0f}px;height:{d:.0f}px;margin-left:-{half:.0f}px;{pos}"></span>'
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


def _and(names: list[str]) -> str:
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def bubble(notes: list[dict], voices: dict, answers: dict, tint: bool = False, agreed: bool = False,
           sweep: bool = False) -> str:
    """One bubble for one or more notes on the same words: the first note in
    full, the rest a click away (or shown when their voice is picked). A Sweep's
    calls go unnamed: a bubble says how many calls wrote it, and only when several did."""
    sids = list(dict.fromkeys(n["sid"] for n in notes))
    names = [voices[s]["name"] for s in sids]
    faces = "".join(seed(sid, 30) for sid in sids[:4])
    if sweep:
        who = n_calls(len(sids)) if len(sids) > 1 else ""
    else:
        who = _and(names) if len(names) <= 2 else f"{names[0]}, {names[1]} and {words(len(names) - 2)} more"
    entries = []
    more = ""
    if len(notes) > 1:
        n = len(notes) - 1
        label = (f"{words(n, cap=True)} more read it the same way" if agreed
                 else f"{words(n, cap=True)} more on these words")
        more = f'<button type="button" class="expand" aria-expanded="false">{label}</button>'
    for k, n in enumerate(notes):
        head = "" if k == 0 or sweep else f'<div class="who">{esc(voices[n["sid"]]["name"])}</div>'
        entries.append(f'<div class="entry" data-voice="{esc(n["sid"])}"{"" if k == 0 else " hidden"}>{head}'
                       f'<p>{esc(n["point"])}</p>{"".join(answers.get(n["id"], []))}'
                       f'{"" if n.get("unmarked") else mark_buttons(n["id"])}</div>')
    # The control sits between the first note and the rest, as a disclosure does, so what it opens appears under it.
    entries.insert(1, more)
    cls = "bubble" + (" warm" if tint else "") + (" many" if len(sids) > 1 else "")
    if len(sids) > 1:
        return (f'<div class="{cls}" data-voices="{esc(" ".join(sids))}"><div class="head"><span class="faces">{faces}</span>'
                f'<div class="who">{esc(who)}</div></div><div class="body">{"".join(entries)}</div></div>')
    return (f'<div class="{cls}" data-voices="{esc(" ".join(sids))}"><span class="faces">{faces}</span><div class="body">'
            + (f'<div class="who">{esc(who)}</div>' if who else "") + f'{"".join(entries)}</div></div>')


def mark_buttons(pid: str) -> str:
    """The owner's mark on one point; the page's script sets which is pressed and keeps it."""
    return (f'<div class="marks" role="group" aria-label="Your mark" data-pid="{esc(pid)}">'
            + "".join(f'<button type="button" data-mark="{k}" aria-pressed="false">{esc(v)}</button>'
                      for k, v in owner_marks.MARKS.items()) + "</div>")


SPLIT_MARK = ('<div class="splitmark"><svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true">'
              '<path d="M8 2a7 7 0 0 0 0 14z" fill="#3E7D3A"/><path d="M10 2a7 7 0 0 1 0 14z" fill="#9C4A24"/>'
              '</svg>They split here</div>')
EVEN_MARK = ('<div class="splitmark even"><svg width="18" height="18" viewBox="0 0 18 18" aria-hidden="true">'
             '<path d="M8 2a7 7 0 0 0 0 14z" fill="#3E7D3A"/><path d="M10 2a7 7 0 0 1 0 14z" fill="#3E7D3A"/>'
             '</svg>Evenly split here</div>')
SHOWN = 3  # bubbles beside a passage before "N more on this line"


def _overlap(a: list, b: list) -> bool:
    """Spans that cover mostly the same words."""
    for x0, x1 in a:
        for y0, y1 in b:
            common = min(x1, y1) - max(x0, y0)
            if common > 0 and common >= 0.6 * min(x1 - x0, y1 - y0):
                return True
    return False


def side_notes(pids: list[str], by_id: dict, where: dict, ent: dict, voices: dict, answers: dict,
               sweep: bool = False) -> str:
    """The bubbles beside one passage: a clash split first, then agreed
    points, then the rest, notes on the same words merged into one bubble.
    After SHOWN bubbles, the rest wait behind a button."""
    agreed_of = {i: k for k, a in enumerate(ent["agreed"]) for i in a["ids"]}
    side_of = {i: (k, j) for k, c in enumerate(ent["clashes"]) for j, sd in enumerate(c["sides"]) for i in sd["ids"]}
    units, done = [], set()  # a unit is a list of bubble html (a clash split is two)
    for pid in pids:
        if pid in done or pid not in side_of:
            continue
        k = side_of[pid][0]
        group = [q for q in pids if side_of.get(q, (None,))[0] == k]
        sides = sorted({side_of[q][1] for q in group}, key=lambda j: j == ent["clashes"][k]["minority"])
        if len(sides) < 2:
            continue
        unit, even = [], ent["clashes"][k]["minority"] is None
        for n_side, j in enumerate(sides):
            minor = j == ent["clashes"][k]["minority"]
            notes = [by_id[q] for q in group if side_of[q][1] == j and q not in done]
            done |= {n["id"] for n in notes}
            if notes:
                mark = (EVEN_MARK if n_side == 1 else "") if even else (SPLIT_MARK if minor else "")
                unit.append(mark + bubble(notes, voices, answers, tint=minor, sweep=sweep))
        units.append(unit)
    for pid in pids:
        if pid in done or pid not in agreed_of:
            continue
        notes = [by_id[q] for q in pids if agreed_of.get(q) == agreed_of[pid] and q not in done]
        done |= {n["id"] for n in notes}
        units.append([bubble(notes, voices, answers, agreed=len(notes) > 1, sweep=sweep)])
    rest = [q for q in pids if q not in done]
    while rest:
        first = rest.pop(0)
        same = [q for q in rest if first in where and q in where and _overlap(where[first][1], where[q][1])]
        rest = [q for q in rest if q not in same]
        units.append([bubble([by_id[q] for q in [first] + same], voices, answers, sweep=sweep)])
    shown, hidden, count = [], [], 0
    for u in units:
        if count < SHOWN and (count + len(u) <= SHOWN or not shown):
            shown += u
            count += len(u)
        else:
            hidden += u
    out = "".join(shown)
    if hidden:
        n = len(hidden)
        out += (f'<button type="button" class="morebtn" aria-expanded="false">{words(n, cap=True)} more on this line'
                f'</button><div class="morenotes" hidden>{"".join(hidden)}</div>')
    return out


def answered(points: list[dict]) -> dict[str, str]:
    """Each cross-review "wrong" note's id -> the round-one point it answers, where its quote finds one."""
    out = {}
    for p in points:
        if p["kind"] != "wrong":
            continue
        qn = _norm(p["quote"])[0]
        for q in points:
            if q["kind"] == "round1" and q["label"] == p["about"] and qn and (
                    qn in _norm(q["quote"])[0] or qn in _norm(q["point"])[0]):
                out[p["id"]] = q["id"]
                break
    return out


def notes_html(run: dict, ent: dict, bl: list[dict], where: dict) -> tuple[str, str]:
    """(the "what the council saw" line, the work with its notes)."""
    voices = {v["sid"]: v for v in run["voices"]}
    sweep = is_sweep(run)
    by_id = {p["id"]: p for p in run["points"]}
    if sweep:
        # Each map entry once, beside the line its first point quotes, marked under that point as the chat marks it.
        shown = sweep_notes(ent)
        # The chat marks no split and the Useful tallies count none, so a split's side here takes no mark either.
        sides = {s["ids"][0] for c in ent["clashes"] for s in c["sides"] if s["ids"]}
        by_id |= {pid: {**by_id[pid], "point": text, "unmarked": pid in sides}
                  for pid, text in shown.items() if pid in by_id}
        where = {pid: w for pid, w in where.items() if pid in shown}
    # Cross-review "wrong" notes, shown under the point they answer.
    answers_raw: dict[str, list[str]] = {}
    for wid, qid in answered(run["points"]).items():
        p = by_id[wid]
        answers_raw.setdefault(qid, []).append(
            f'<p class="answered">{esc(voices[p["sid"]]["name"])}, in cross-review: {esc(p["point"])}</p>')
    answers = {}
    for qid, lines in answers_raw.items():
        more = ""
        if len(lines) > 1:
            more = (f'<details class="replies"><summary>{words(len(lines) - 1, cap=True)} more '
                    f'{"reply" if len(lines) == 2 else "replies"} in cross-review</summary>{"".join(lines[1:])}</details>')
        answers[qid] = [lines[0] + more]

    here: dict[int, list[str]] = {}
    for pid, (b, _) in where.items():
        here.setdefault(b, []).append(pid)
    order = {p["id"]: n for n, p in enumerate(run["points"])}

    if run.get("picture"):
        # The picture is the work, so every round-one point sits beside it; none can land on its text.
        pids = [p["id"] for p in run["points"] if p["kind"] == "round1" and (not sweep or p["id"] in shown)]
        img = f'<img class="picture" src="{run["picture"]}" alt="{esc(run["meta"].get("about", ""))}">'
        return "", (f'<div class="row" id="notes-p0"><div class="text">{img}</div>'
                    f'<div class="side">{side_notes(pids, by_id, where, ent, voices, answers, sweep) if pids else ""}'
                    '</div></div>')

    saw, out, quiet = "", [], False
    for i, b in enumerate(bl):
        pids = sorted(here.get(i, []), key=order.get)
        spans = [(s, e, by_id[pid]["sid"]) for pid in pids for s, e in where[pid][1]]
        text = ink(b["text"], spans)
        if b["kind"] == "digest":
            n = len(pids)
            count = f' <span class="count">· {n} {"note" if n == 1 else "notes"} on it</span>' if n else ""
            side = side_notes(pids, by_id, where, ent, voices, answers, sweep) if pids else ""
            saw = (f'<details class="saw" id="notes-p{i}"><summary>What the council saw{count}</summary>'
                   f'<div class="row"><div class="text"><p class="preamble">{text}</p></div>'
                   f'<div class="side">{side}</div></div></details>')
            continue
        tag = "h2" if b["kind"] == "heading" else "p"
        if not pids:
            if quiet:  # a run of untouched blocks shares one row
                # Its own id still, so a link to this line (from the Since block, say) lands on it.
                out[-1] = out[-1].replace(
                    "<!--more-->", f'<{tag} class="work {b["kind"]}" id="notes-p{i}">{text}</{tag}><!--more-->')
                continue
            out.append(f'<div class="row" id="notes-p{i}"><div class="text"><{tag} class="work {b["kind"]}">{text}</{tag}>'
                       f'<!--more--></div><div class="side"></div></div>')
            quiet = True
            continue
        quiet = False
        out.append(f'<div class="row" id="notes-p{i}"><div class="text"><{tag} class="work {b["kind"]}">{text}</{tag}></div>'
                   f'<div class="side">{side_notes(pids, by_id, where, ent, voices, answers, sweep)}</div></div>')
    loose = [p["id"] for p in run["points"]
             if p["kind"] == "round1" and p["id"] not in where and (not sweep or p["id"] in shown)]
    if loose:
        out.append('<div class="row loose" id="notes-loose"><div class="text">'
                   '<h2 class="work heading">Not quoted from the work</h2>'
                   '<p class="hint">These points quote something the work doesn\'t say word for word.</p></div>'
                   f'<div class="side">{side_notes(loose, by_id, where, ent, voices, answers, sweep)}</div></div>')
    return saw, "".join(out)


def _who(labels: list[str], names: dict[str, str]) -> str:
    ns = [names.get(l, l) for l in labels]
    if len(ns) == 1:
        return ns[0]
    if len(ns) <= 3:
        return ", ".join(ns[:-1]) + " and " + ns[-1]
    return f"{words(len(ns), cap=True)} voices"


def council(voices: list[dict], cap: bool = False) -> str:
    """The council's size, said the same way in every view."""
    def n(k: int, noun: str, cap: bool = False) -> str:
        return f"{words(k, cap)} {noun}{'' if k == 1 else 's'}"
    listeners = sum(v["listener"] for v in voices)
    return (f"{n(len(voices), 'voice', cap)}: {n(len(voices) - listeners, 'seat')}, "
            f"{n(listeners, 'listener')}")


def read_html(run: dict) -> str:
    """The line under the title on how much of the work was read."""
    line = read_line(run["meta"], run["work"])
    if not line:
        return ""
    more = ""
    if read_note(run["meta"]):
        # The digest block is closed by default; its own anchor opens it.
        saw = next((f"#notes-p{i}" for i, b in enumerate(blocks(run["work"])) if b["kind"] == "digest"), "#notes")
        more = f' <a class="see" href="{saw}">See what the council saw</a>'
    return f'<p class="hint readline">{esc(line)}{more}</p>'


def since_html(c: dict | None, created: str) -> str:
    """The Since block: the earlier map's points gone or still there in this version, and what's new."""
    if not c:
        return ""
    if c.get("error"):
        return f'<p class="hint readline">{esc(since_last.gap_line(c))}</p>'
    head = f'<section class="since" id="since"><h2>Since {esc(c["date"])}</h2>'
    if gap := since_last.gap_line(c):
        return head + f'<p class="count">{esc(gap)}</p></section>'
    cols = []
    for title, items in since_last.lists(c, created):
        hint = f'<p class="hint">{esc(since_last.UNFOLLOWED)}</p>' if title == "Couldn't be followed" else ""
        cols.append(f'<div class="col"><h3>{esc(title)}</h3>{hint}' + "".join(
            f'<p>{esc(short(text, 140))}'
            + (f' <a class="see" href="#notes-p{line}">See the line</a>' if line is not None else "")
            + (f'<span class="yours">{esc(small)}</span>' if small else "") + "</p>" for text, small, line in items)
            + "</div>")
    return head + f'<div class="cols">{"".join(cols)}</div></section>'


DUPLICATE = "duplicate of another point"
CUT_LONE, UNPLACED = "named other voices", "never placed"
REASON_HEADS = {"outside the work's scope": "Outside the work's scope",
                "quote not in the work": "Quote not in the work",
                "overturned in cross-review": "Overturned in cross-review",
                "fits no entry": "Fit no entry on the map", "other reasons": "Set aside for other reasons",
                CUT_LONE: "Cut for naming other voices", UNPLACED: "Never placed by the chair"}


def off_map(run: dict, ent: dict) -> dict[str, list[dict]]:
    """Every point not on the map as shown, grouped by why it isn't there."""
    on = ({i for a in ent["agreed"] for i in a["ids"]} | {i for s in ent["lone"] for i in s["ids"]}
          | {i for c in ent["clashes"] for s in c["sides"] for i in s["ids"]})
    why: dict[str, str] = {}
    for d in ent["dropped"]:
        for i in d["ids"]:
            why.setdefault(i, d["reason"] if d["reason"] in prompts.PLACE_REASONS else "other reasons")
    removed = ((run["meta"].get("checks") or {}).get("chairman") or {}).get("lone", {}).get("removed", [])
    for s in removed:
        for i in s.get("ids") or []:
            why.setdefault(i, CUT_LONE)
    groups: dict[str, list[dict]] = {}
    for p in run["points"]:
        if p["id"] not in on:
            groups.setdefault(why.get(p["id"], UNPLACED), []).append(p)
    # A lone point cut before maps carried ids is kept only as the chair wrote it.
    for s in removed:
        if not s.get("ids"):
            groups.setdefault(CUT_LONE, []).append({"id": None, "label": s.get("seat", ""), "kind": "lone",
                                                    "point": s.get("point", "")})
    order = [*prompts.PLACE_REASONS, "other reasons", CUT_LONE, UNPLACED]
    return dict(sorted(groups.items(), key=lambda g: order.index(g[0])))


def also_raised(run: dict, ent: dict, where: dict) -> str:
    """Every point the chair left off the map, with its voice and a link to its line in Notes."""
    # With no map there's nothing to be off it: before the chair's map is read, every point would show here.
    groups = off_map(run, ent) if run["map"] is not None else {}
    if not groups:
        return ""
    names = {v["label"]: v["name"] for v in run["voices"]}
    sweep = is_sweep(run)
    answers = answered(run["points"])
    kinds = {p["id"]: p["kind"] for p in run["points"]}

    def line(pid: str | None) -> str:
        if pid is None:
            return ""
        if run.get("picture") and kinds.get(pid) == "round1":
            return "#notes-p0"
        if pid in where:
            return f"#notes-p{where[pid][0]}"
        if pid in answers:
            return line(answers[pid])
        return "#notes-loose" if kinds.get(pid) == "round1" else ""

    def items(ps: list[dict]) -> str:
        out = []
        for p in ps:
            who = names.get(p["label"], p["label"]) + (", in cross-review" if p["kind"] in ("missed", "wrong") else "")
            href = line(p["id"])
            lead = "" if sweep else f'<span class="lead">{esc(who)}.</span> '
            out.append(f'<p>{lead}{esc(p["point"])}'
                       + (f' <a class="see" href="{href}">See the line</a>' if href else "") + "</p>")
        return "".join(out)

    body = "".join(f'<h3>{esc(REASON_HEADS.get(r, r[:1].upper() + r[1:]))}</h3>{items(ps)}'
                   for r, ps in groups.items() if r != DUPLICATE)
    if DUPLICATE in groups:
        n = len(groups[DUPLICATE])
        body += (f'<details class="more"><summary>{words(n, cap=True)} '
                 f'{"duplicate" if n == 1 else "duplicates"} of points on the map</summary>'
                 f'{items(groups[DUPLICATE])}</details>')
    return f'<section class="prose wide also" id="also"><h2>Also raised</h2>{body}</section>'


def letter_prose(run: dict, ent: dict, where: dict, carried: dict | None = None) -> str:
    names = {v["label"]: v["name"] for v in run["voices"]}
    created = run["meta"].get("created", "")
    sweep = is_sweep(run)

    def yours(ids: list[str]) -> str:
        mark = since_last.best([i for i in ids if i in (carried or {})], carried or {})
        return f'<span class="yours">{esc(since_last.marked(mark, created))}</span>' if mark else ""

    def see(ids: list[str], marks_of: list[str] | None = None) -> str:
        link = next((f' <a class="see" href="#notes-p{where[i][0]}">See the line</a>' for i in ids if i in where), "")
        return link + yours(ids if marks_of is None else marks_of)

    out = []
    panel = run["meta"].get("panel")
    if panel:
        lines = [f'<p><span class="lead">{esc(r["name"])}.</span> {esc(r["role"])}'
                 + (f' (leans {esc(r["leans"])})' if r.get("leans") else "") + "</p>" for r in panel["recruited"]]
        lines += [f'<p>Left out {esc(k)}: {esc(v)}</p>' for k, v in panel["core_dropped"].items()]
        cost = (f'<p>Who this could cost: {esc(panel["downside"])}</p>' if panel.get("downside") else
                "<p>Who this could cost: the recruiter named no one, so no recruit had to lean against it.</p>")
        out.append('<section class="prose wide"><h2>Who was recruited</h2>' + cost + "".join(lines) + "</section>")
    found = (run["meta"].get("found") or {}).get("certain", [])
    if found:
        out.append('<section class="prose wide"><h2>Found by checks</h2><p>Found by code, not by the council.</p>'
                   + "".join(f'<p><span class="lead">{esc(f["quote"])}.</span> {esc(f["says"])}</p>' for f in found)
                   + "</section>")
    # Side by side only when both columns run long; one or two agreements beside the splits leave a hole.
    width = "half" if len(ent["agreed"]) > 2 and ent["clashes"] else "wide"
    if ent["agreed"]:
        counted = (lambda a: f' ({n_calls(len(a["labels"]))})') if sweep else (lambda a: "")
        out.append(f'<section class="prose {width}"><h2>{"Raised by several" if sweep else "Where they agreed"}</h2>'
                   + "".join(f'<p>{esc(a["text"])}{counted(a)}{see(a["ids"])}</p>' for a in ent["agreed"])
                   + "</section>")
    if ent["clashes"]:
        paras = []
        for c in ent["clashes"]:
            sides = "".join((f'<p class="stance">{esc(s["text"])} ({n_calls(len(s["labels"]))})' if sweep else
                             f'<p class="stance">{esc(_who(s["labels"], names))}: {esc(s["text"])}')
                            + (see([i for s in c["sides"] for i in s["ids"]], s["ids"]) if k == len(c["sides"]) - 1
                               else yours(s["ids"]))
                            + "</p>" for k, s in enumerate(c["sides"]))
            paras.append(f'<div class="clash"><p class="lead">{esc(c["about"].rstrip("."))}.</p>{sides}</div>')
        out.append(f'<section class="prose {width}"><h2>Where they split</h2>' + "".join(paras) + "</section>")
    if ent["lone"]:
        out.append(f'<section class="prose wide"><h2>{"Raised once" if sweep else "Only one voice saw these"}</h2>'
                   + "".join((f'<p>{esc(s["text"])} ({n_calls(1)})' if sweep else
                              f'<p><span class="lead">{esc(names.get(s["seat"], s["seat"]))}.</span> {esc(s["text"])}')
                             + f'{see(s["ids"])}</p>' for s in ent["lone"]) + "</section>")
    if ent["questions"]:
        out.append('<section class="prose wide"><h2>Questions to sit with</h2>'
                   + "".join(f"<p>{esc(q)}</p>" for q in ent["questions"]) + "</section>")
    out.append(also_raised(run, ent, where))
    return "".join(out)


def stages_html(meta: dict) -> str:
    st = meta.get("stages", {})
    chair_s = (st.get("chairman", {}).get("wall_s") or 0) + (st.get("repair", {}).get("wall_s") or 0) + (st.get("place", {}).get("wall_s") or 0)
    stages = [("Calls" if panel_mode(meta) == "sweep" else "Alone", st.get("round1", {}).get("wall_s")),
              ("Together, names hidden", st.get("cross", {}).get("wall_s")),
              ("The chair writes", chair_s or None)]
    return ('<ol class="stages" aria-label="Stages">'
            + "".join(f'<li><span class="done" aria-hidden="true"></span><span>{esc(n)}</span>'
                      f'<span class="t">{esc(_secs(s)) if s else "skipped"}</span></li>' for n, s in stages)
            + "</ol>")


def part_name(field: str) -> str:
    return prompts.LABELS[field]


def check_lines(run: dict, ent: dict) -> tuple[list[str], list[str]]:
    """What a reader asks first about the run, then the bookkeeping behind the map."""
    meta = run["meta"]
    st = meta.get("stages", {})
    checks = meta.get("checks", {})
    found = [src for c in checks.get("round1", {}).values() for src in c.get("quotes", {}).values()]
    lines, inner = [], []
    lines += [line for line in (addressed_line(meta), cleaned_line(meta)) if line]
    if found:
        lines.append(f"{found.count('work')} of {len(found)} quotes from the first round were found "
                     "in the work." if "picture" not in found else
                     f"{found.count('picture')} of {len(found)} quotes from the first round were read off the "
                     "picture, where they can't be checked.")
    scrubbed = st.get("cross", {}).get("names_scrubbed")
    if scrubbed is not None:
        inner.append(f"Voice names taken out of the answers before the voices read each other: {scrubbed}.")
    chair = checks.get("chairman", {})
    ids = chair.get("ids") or {}
    if ids.get("total"):
        left = ids.get("missing")
        left = len(left) if isinstance(left, list) else (left or 0)
        lines.append(f"The chair placed {ids['total'] - left} of {ids['total']} points on the map or set them aside "
                     f"with a reason{', after one retry' if ids.get('repaired') else ''}.")
        if left and "missing_seat" in ids:
            inner.append(f"Left off the map: {len(ids['missing_seat'])} of {ids['seat_points']} points written alone "
                         f"and {len(ids['missing_cross'])} of {ids['cross_notes']} notes written together.")
    if ids.get("placed_twice"):
        inner.append(f"{len({m['id'] for m in ids['placed_twice']})} points the chair put in more than one place "
                     "are shown once: in a split first, then in an agreement, then on their own.")
    if ent.get("merged"):
        inner.append(f"{ent['merged']} map entries repeated a point already on the map and are shown once.")
    flat = chair.get("singletons", []) + [o for side in chair.get("clashes", []) for o in side]
    if flat:
        ok = sum(1 for o in flat if o == "ok")
        noun = "call" if is_sweep(run) else "voice"
        lines.append(f"{ok} of {len(flat)} points the chair credited to a {noun} are in that {noun}'s own words.")
    cached = sum(st.get(s, {}).get("cached_tokens") or 0 for s in st)
    prompt = sum(st.get(s, {}).get("prompt_tokens") or 0 for s in st)
    if cached + prompt:
        inner.append(f"{round(100 * cached / (cached + prompt))}% of prompt tokens came from the cache.")
    if meta.get("server"):
        inner.append(server_line(meta["server"]) + ".")
    return lines, inner


def run_html(run: dict, ent: dict) -> str:
    voices_html, answers_html = [], []
    # A Sweep shows each point once, on the map and in Notes, so its calls get no answers of their own here.
    for k, v in enumerate([] if is_sweep(run) else run["voices"]):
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
        parts = "".join(f'<p class="part"><span class="pn">{esc(part_name(f))}.</span> {esc(content[f]["point"])}</p>'
                        for f in parts_of(content))
        answers_html.append(f'<div class="answer" data-sid="{esc(v["sid"])}"{"" if k == 0 else " hidden"}>'
                            f'<div class="writer">{seed(v["sid"], 26)}{esc(v["name"])}, round one</div>{parts}</div>')

    lines, inner = check_lines(run, ent)
    para = lambda ls: "".join(f"<p>{esc(l)}</p>" for l in ls)  # noqa: E731
    more = f'<details class="more"><summary>More checks</summary>{para(inner)}</details>' if inner else ""
    voices = ("" if not voices_html else f'<div class="speaking">{"".join(answers_html)}</div>'
              f'<ul class="voices" aria-label="Every voice">{"".join(voices_html)}</ul>')
    return voices + f'<section class="checks"><h2>Checks</h2>{para(lines)}{more}</section>' + WAVES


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


def rerun_command(meta: dict, work: str) -> str:
    """Reviews the work again with this run's seats, bench, seed and budget (--like), so the change is what differs.
    It names the run, not the file, so a shared report carries no local paths."""
    source = str(meta.get("source") or "")
    head = ["uv run council review"]
    if source in ASK_KINDS:
        head += ["--ask" if source == "question" else "--decide", shlex.quote(work.strip())]
    elif source in ("text", "stdin", ""):
        # Pasted or piped text has no file to read again: the new version comes on stdin.
        head += ["-"]
    return " ".join(head + ["--like", shlex.quote(str(meta.get("id") or ""))])


def display_source(meta: dict) -> str:
    src = str(meta.get("source") or "")
    if re.match(r"https?://", src):
        return re.sub(r"^https?://(www\.)?", "", src).rstrip("/")
    return meta.get("title") or src or "The work"


LEGEND = ("Bigger means more voices raised it. Close together means they agreed. A circle cut in two is a point "
          "they split on; the warm half is the side with fewer voices. The small ones drifting off were seen by one "
          "voice only.")
LEGEND_SWEEP = ("Bigger means more calls raised it. Close together means they agreed. A circle cut in two is a point "
                "they split on; the warm half is the side fewer calls took. The small ones drifting off were raised by "
                "one call only.")


def render(run_dir: Path) -> str:
    run = load(run_dir)
    meta = run["meta"]
    sweep = panel_mode(meta) == "sweep"
    ent = sweep_entries(entries(run)) if sweep else entries(run)
    after = f"a Sweep: {sweep_words(meta)}" if sweep else council(run["voices"])
    bl = blocks(run["work"])
    where = locate(run["points"], bl)
    items, height = cluster(run, ent)
    saw, notes = notes_html(run, ent, bl, where)
    since = since_last.safe_compare(run_dir, run, ent)
    title = display_source(meta)
    when = meta.get("created", "")[:10]
    secs = total_seconds(meta)
    cmd = rerun_command(meta, run["work"])

    # A Sweep's calls aren't voices to pick between; its Everyone button stays, hidden, for the script.
    filters = "".join(f'<button type="button" class="pick" data-sid="{esc(v["sid"])}" aria-pressed="false">'
                      f'{esc(v["name"])}</button>' for v in ([] if sweep else run["voices"]))
    # No "<" at all inside the script element, so nothing in a mark can end or comment it out.
    given = owner_marks.kept(run_dir)
    given = owner_marks.by_entry(given, sweep_groups(run)) if sweep else given
    kept = json.dumps({"run": meta.get("id", run_dir.name), "marks": given}).replace("<", "\\u003c")
    vals = {
        "marks": kept,
        # Inline, so a report opened from runs/ with no site files beside it still has its icon.
        "favicon": _b64("favicon.svg"),
        "fonts": fonts_css(), "css": CSS.replace("{{meadow}}", _b64("meadow.jpg")), "js": JS,
        "title": esc(title), "title_h1": re.sub(r"([/.])", r"\1<wbr>", esc(title)), "cmd": esc(cmd),
        "letter_line": esc(f"From the chair, after {after}. Not a verdict, the lay of the land."),
        "legend": esc(LEGEND_SWEEP if sweep else LEGEND),
        "raisers": "calls" if sweep else "voices", "everyone": " hidden" if sweep else "",
        "read": read_html(run), "since": since_html(since, meta.get("created", "")),
        "cluster": cluster_html(items, height) if items else "",
        "prose": letter_prose(run, ent, where, (since or {}).get("carried")),
        "notes_line": esc(f"{sweep_line(meta) if sweep else council(run['voices'], cap=True)}. {when}, {_secs(secs)}. "
                          "The lines in dark ink are the ones somebody stopped at."),
        "filters": filters, "saw": saw, "notes": notes,
        "run_line": esc(f"Read {title} · {_secs(secs)} · {sweep_line(meta) if sweep else council(run['voices'])}"),
        "stages": stages_html(meta), "run": run_html(run, ent),
    }
    # One pass, so text from the work can never be read as a placeholder.
    return re.sub(r"\{\{(\w+)\}\}", lambda m: vals[m.group(1)], TEMPLATE)


def write(run_dir: Path) -> Path:
    out = run_dir / "report.html"
    out.write_text(render(run_dir))
    return out


CSS = """
:root{--ink:#13241A;--ink2:#4B5A4D;--forest:#0F3B1E;--link:#29622F;--paper:#FFFDF7;--warm:#F9EED2;
--ghost:#6C776E;--rust:#9C4A24;--night:#07130C;--moon:#EFEADB;--moon2:rgba(239,234,219,.72);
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
.half.warm{position:relative}
.half.warm::after{content:"";position:absolute;inset:0;background:var(--rust);mix-blend-mode:color}
header.top{display:flex;flex-wrap:wrap;align-items:center;gap:12px 44px;padding:26px 48px;max-width:1400px;margin:0 auto}
.mark{font-family:var(--display);font-size:27px;font-weight:340;letter-spacing:-.01em}
nav.views{display:flex;flex-wrap:wrap;gap:4px 28px;font-size:16px}
nav.views a{color:var(--ink2);text-decoration:none;padding:12px 0}
nav.views a[aria-current=page]{color:var(--ink);font-weight:600}
.again{position:relative;margin-left:auto;display:flex;align-items:center;font-size:15px;color:var(--ink2)}
.copied{position:absolute;right:0;top:calc(100% + 8px);white-space:nowrap;font-size:14px}
.savemarks{font:inherit;font-size:15px;color:inherit;background:none;border:0;padding:8px 14px;cursor:pointer;text-decoration:underline;text-underline-offset:3px}
.marks{display:flex;flex-wrap:wrap;gap:4px 14px;margin-top:8px}
.marks button{font:inherit;font-size:13px;color:var(--ink2);background:none;border:0;padding:2px 0;cursor:pointer}
.marks button[aria-pressed=true]{color:var(--ink);font-weight:650;text-decoration:underline;text-underline-offset:3px}
.primary{display:inline-flex;align-items:center;justify-content:center;color:#F1ECDF;background:var(--forest);border:none;padding:13px 22px;border-radius:999px;font-weight:600;cursor:pointer}
.primary .icon{display:none}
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
.prose p.lead{margin-bottom:6px}
.prose p.stance{margin:0 0 6px}
.clash{margin:0 0 30px}
.see{font-family:var(--ui);font-size:15px;color:var(--link)}
.hint{font-size:15px;color:var(--ink2);margin:0}
.readline{margin-top:12px;max-width:900px}
.since{margin-top:52px}
.since h2{margin:0 0 10px;font-family:var(--display);font-weight:300;font-size:30px;line-height:1.1}
.since .count{margin:0;font-family:var(--serif);font-size:19px;line-height:1.5;max-width:900px}
.since .cols{display:flex;flex-wrap:wrap;gap:22px 56px;margin-top:22px}
.since .col{flex:1 1 260px;max-width:400px}
.since h3,.also h3{margin:0 0 10px;font-size:15px;font-weight:600;color:var(--ink2)}
.since .col p{margin:0 0 14px;font-family:var(--serif);font-size:17px;line-height:1.45}
.since .col p.hint{font-family:var(--ui);font-size:14px;margin-bottom:10px}
.yours{display:block;margin-top:2px;font-family:var(--ui);font-size:14px;font-weight:400;color:var(--ink2)}
.also h3{margin:30px 0 12px}
.also h3:first-of-type{margin-top:0}
.prose.also p{font-size:18px;line-height:1.5;margin-bottom:12px}
.also .more summary{padding:22px 0 12px;font-size:15px}
.prose p.hint{font-family:var(--ui);font-size:15px}
.filters{display:flex;flex-wrap:wrap;align-items:center;gap:0 22px;margin-top:34px;font-size:15px}
.everyone,.pick{min-height:44px;padding:0;border:none;background:none;cursor:pointer;color:var(--ink2);text-decoration:underline 2px transparent;text-underline-offset:7px}
.everyone:hover,.pick:hover{color:var(--ink)}
.everyone[aria-pressed=true],.pick[aria-pressed=true]{color:var(--ink);text-decoration-color:currentColor}
.plaintoggle{margin-left:auto;height:44px;padding:0 4px;border:none;background:transparent;font-size:15px;color:var(--link);text-decoration:underline;cursor:pointer}
.notes{padding:40px 0 60px}
.row{display:flex;flex-wrap:wrap;gap:24px 64px;padding:20px 0}
.row .text{flex:1 1 560px;max-width:720px}
.row .side{flex:1 1 340px;max-width:470px;display:flex;flex-direction:column;gap:14px}
.picture{display:block;max-width:100%;height:auto}
.work{margin:0 0 .4em;font-family:var(--serif);font-weight:300;font-size:clamp(22px,2.2vw,30px);line-height:1.45;letter-spacing:-.005em;overflow-wrap:anywhere}
.work.heading{font-weight:400;font-size:clamp(26px,2.6vw,36px)}
.saw{margin-top:18px;color:var(--ink2)}
.saw summary{display:inline-block;padding:8px 0;font-size:15px;cursor:pointer}
.saw summary::before{content:"";display:inline-block;width:0;height:0;margin:0 10px 2px 2px;border-style:solid;border-width:5px 0 5px 7px;border-color:transparent transparent transparent currentColor;transition:transform .2s ease}
.saw[open] summary::before{transform:rotate(90deg)}
.saw .count{color:var(--ink2)}
.saw .row{padding:10px 0 20px}
.preamble{margin:0;font-size:15px;line-height:1.6;white-space:pre-line;color:var(--ink2)}
.preamble .ghost,.preamble .q{color:var(--ink2)}
.preamble .q.ink{color:var(--ink);font-weight:600}
.ghost{color:var(--ghost)}
.q{color:var(--ghost)}
.q.ink{color:var(--ink);font-weight:420}
body.plain .ghost,body.plain .q{color:var(--ink)}
.bubble{display:flex;gap:14px;align-items:flex-start;background:var(--paper);border-radius:26px;padding:18px 22px;box-shadow:0 18px 40px -26px rgba(15,59,30,.5);transition:opacity .35s ease}
.bubble.warm{background:var(--warm)}
.bubble.dim{opacity:.18}
.bubble .who{font-size:14px;font-weight:650;color:var(--ink2)}
.bubble p{margin:4px 0 0;font-size:17px;line-height:1.45}
.bubble .body{min-width:0}
.faces{display:flex;flex:none}
.faces .seed+.seed{margin-left:-10px;box-shadow:0 0 0 2px var(--paper)}
.bubble.warm .faces .seed+.seed{box-shadow:0 0 0 2px var(--warm)}
.bubble.many{flex-direction:column;gap:8px}
.bubble.many .head{display:flex;align-items:center;gap:12px}
.entry+.entry{margin-top:12px}
.expand,.morebtn,.replies summary,.more summary{display:block;align-self:flex-start;border:none;background:none;padding:8px 0 0;font-size:14px;color:var(--link);text-align:left;cursor:pointer;list-style:none}
.replies summary::-webkit-details-marker,.more summary::-webkit-details-marker{display:none}
.expand::before,.morebtn::before,.replies summary::before,.more summary::before{content:"";display:inline-block;width:0;height:0;margin:0 9px 1px 1px;border-style:solid;border-width:4.5px 0 4.5px 6px;border-color:transparent transparent transparent currentColor;transition:transform .2s ease}
.expand[aria-expanded=true]::before,.morebtn[aria-expanded=true]::before,.replies[open] summary::before,.more[open] summary::before{transform:rotate(90deg)}
.expand+.entry{margin-top:10px}
.morebtn{padding:2px 0 0 22px}
.morenotes{display:flex;flex-direction:column;gap:14px}
.morenotes[hidden]{display:none}
.bubble p.answered{margin-top:8px;font-size:14px;line-height:1.4;color:var(--link)}
.splitmark{display:flex;align-items:center;gap:10px;padding-left:22px;font-size:14px;font-weight:650;color:#8F4420}
.splitmark.even{color:var(--link)}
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
.speaking{padding-top:56px}
.writer{display:flex;align-items:center;gap:12px;font-size:15px;color:var(--moon2);margin-bottom:22px}
.part{margin:0 0 26px;max-width:980px;font-weight:300;font-size:clamp(22px,2.4vw,32px);line-height:1.3;letter-spacing:-.01em}
.part .pn{font-weight:500}
.stages{list-style:none;margin:18px 0 0;padding:0;display:flex;flex-wrap:wrap;gap:10px 36px;font-size:16px}
.stages li{display:flex;align-items:center;gap:10px}
.stages .done{width:9px;height:9px;border-radius:50%;background:#CFE8A6}
.stages .t{color:var(--moon2);white-space:nowrap}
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
.checks .more summary{padding:4px 0 8px;font-size:16px;color:var(--moon)}
.waves{position:relative;height:150px;margin-top:40px;overflow:hidden}
.waves svg{position:absolute;left:0;bottom:0}
@keyframes drift{from{transform:translateX(0)}to{transform:translateX(-1440px)}}
.drift{animation:drift 26s linear infinite}
@media (prefers-reduced-motion:reduce){.float,.drift{animation:none}.bubble,.saw summary::before,.expand::before,.morebtn::before,.replies summary::before,.more summary::before{transition:none}}
@media (max-width:700px){header.top{padding:18px 16px;gap:4px 20px}.mark{flex:1 1 100%}nav.views{flex-wrap:nowrap;gap:20px}.wrap{padding:0 16px}
.saw .row{gap:14px}
.letterprose{padding:60px 0 90px;gap:50px}.prose h2{font-size:30px}.prose p{font-size:19px}.row .text,.row .side{flex-basis:100%}}
@media (max-width:460px){.primary{width:44px;height:44px;padding:0}.primary .label{display:none}.primary .icon{display:block}}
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
  if(target){var el=document.getElementById(target);if(el){if(el.tagName==='DETAILS')el.open=true;
    el.scrollIntoView({block:'center',behavior:reduce?'auto':'smooth'})}}
  else if(jump){window.scrollTo(0,0)}
}
window.addEventListener('hashchange',function(){show(location.hash,true)});
show(location.hash,false);

var current=null;
var mores=[].slice.call(document.querySelectorAll('.morenotes'));
function collapse(b){
  var btn=b.querySelector('.expand');
  b.querySelectorAll('.entry').forEach(function(e,i){e.hidden=i>0});
  if(btn)btn.setAttribute('aria-expanded','false');
}
document.querySelectorAll('.expand').forEach(function(btn){btn.addEventListener('click',function(){
  var b=btn.closest('.bubble');
  if(btn.getAttribute('aria-expanded')!=='true'){b.querySelectorAll('.entry').forEach(function(e){e.hidden=false});
    btn.setAttribute('aria-expanded','true')}
  else collapse(b);
})});
document.querySelectorAll('.morebtn').forEach(function(btn){btn.addEventListener('click',function(){
  var m=btn.nextElementSibling,open=m.hidden;
  m.hidden=!open;delete m.dataset.auto;
  btn.setAttribute('aria-expanded',open?'true':'false');
})});
var bubbles=[].slice.call(document.querySelectorAll('.bubble'));
var quoted=[].slice.call(document.querySelectorAll('.q'));
var picks=[].slice.call(document.querySelectorAll('.pick'));
var everyone=document.querySelector('.everyone');
function pick(sid){
  current=(current===sid)?null:sid;
  everyone.setAttribute('aria-pressed',current?'false':'true');
  picks.forEach(function(b){b.setAttribute('aria-pressed',b.dataset.sid===current?'true':'false')});
  bubbles.forEach(function(b){
    var mine=!current||b.dataset.voices.split(' ').indexOf(current)>=0;
    b.classList.toggle('dim',!mine);
    var entries=[].slice.call(b.querySelectorAll('.entry')),btn=b.querySelector('.expand');
    if(entries.length<2)return;
    if(current&&mine){entries.forEach(function(e){e.hidden=e.dataset.voice!==current});if(btn)btn.hidden=true}
    else{collapse(b);if(btn)btn.hidden=false}
  });
  mores.forEach(function(m){
    var has=current&&m.querySelector('.bubble[data-voices~="'+current+'"]');
    if(has&&m.hidden){m.hidden=false;m.dataset.auto='1'}
    else if(!has&&m.dataset.auto){m.hidden=true;delete m.dataset.auto}
    m.previousElementSibling.setAttribute('aria-expanded',m.hidden?'false':'true');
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

var data=JSON.parse(document.getElementById('marks-data').textContent),key='council-marks:'+data.run,marks={};
try{marks=JSON.parse(localStorage.getItem(key)||'{}')}catch(e){marks={}}
function at(m){return Date.parse(m&&m.at)||0}
// Whichever is later wins, the mark made here or the one kept in the run, a cleared mark included.
Object.keys(data.marks).forEach(function(p){if(!(p in marks)||at(marks[p])<at(data.marks[p]))marks[p]=data.marks[p]});
var saveBtn=document.querySelector('.savemarks');
function paint(){
  document.querySelectorAll('.marks').forEach(function(g){var m=marks[g.dataset.pid];
    g.querySelectorAll('button').forEach(function(b){b.setAttribute('aria-pressed',m&&m.mark===b.dataset.mark?'true':'false')})});
  var n=Object.keys(marks).filter(function(p){return marks[p].mark}).length;
  saveBtn.hidden=!Object.keys(marks).length;saveBtn.textContent='Save marks'+(n?' ('+n+')':'');
}
document.addEventListener('click',function(ev){var b=ev.target.closest&&ev.target.closest('.marks button');if(!b)return;
  var p=b.parentNode.dataset.pid,on=marks[p]&&marks[p].mark===b.dataset.mark;
  // A cleared mark is kept as null, so saving it also clears a mark imported earlier.
  marks[p]={mark:on?null:b.dataset.mark,at:new Date().toISOString()};
  try{localStorage.setItem(key,JSON.stringify(marks))}catch(e){said.textContent='Marks last only until this page closes: Save marks first'}
  paint();
});
saveBtn.addEventListener('click',function(){
  var blob=new Blob([JSON.stringify({run:data.run,saved:new Date().toISOString(),marks:marks},null,1)],{type:'application/json'});
  var a=document.createElement('a');a.href=URL.createObjectURL(blob);a.download='marks-'+data.run+'.json';
  document.body.appendChild(a);a.click();a.remove();
  said.textContent='Saved. Then: uv run council marks '+data.run+' <the saved file>';
});
paint();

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
<link rel="icon" type="image/svg+xml" href="data:image/svg+xml;base64,{{favicon}}">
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
  <div class="again"><span class="copied" role="status"></span><button type="button" class="savemarks" hidden>Save marks</button><button type="button" class="primary" data-cmd="{{cmd}}" aria-label="Review again"><span class="label">Review again</span><svg class="icon" width="18" height="18" viewBox="0 0 18 18" aria-hidden="true"><path d="M14.5 9a5.5 5.5 0 1 1-1.8-4.07M14.5 2.5v3.6h-3.6" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg></button></div>
</header>
<main>
<section id="view-letter" class="view" aria-label="Letter">
  <div class="wrap" style="padding-top:60px">
    <h1 class="big">{{title_h1}}</h1>
    <p class="line">{{letter_line}}</p>
    {{read}}
    {{since}}
  </div>
  <div class="wrap">
    <div class="clusterbox" role="img" aria-label="Every point in the map, sized by how many {{raisers}} raised it. The same points are written out below.">{{cluster}}</div>
    <p class="legend">{{legend}}</p>
    <div class="letterprose">{{prose}}</div>
  </div>
</section>
<section id="view-notes" class="view" aria-label="Notes">
  <div class="wrap" style="padding-top:50px">
    <h1 class="big" style="font-weight:280;font-size:clamp(40px,5.6vw,78px)">{{title_h1}}</h1>
    <p class="line" style="margin-top:22px">{{notes_line}}</p>
    {{saw}}
    <div class="filters" role="group" aria-label="Show one voice">
      <button type="button" class="everyone" aria-pressed="true"{{everyone}}>Everyone</button>
      {{filters}}
      <button type="button" class="plaintoggle" aria-pressed="false">Show all the text</button>
    </div>
    <div class="notes">{{notes}}</div>
  </div>
</section>
<section id="view-run" class="view" aria-label="How it ran">
  <div class="glow" aria-hidden="true"></div>
  <div class="wrap">
    <p class="runline">{{run_line}}</p>
    {{stages}}
    {{run}}
  </div>
</section>
</main>
<script type="application/json" id="marks-data">{{marks}}</script>
<script>{{js}}</script>
</body>
</html>
"""
