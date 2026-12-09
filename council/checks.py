"""Checks on answers: where each quote came from, whether a point hit the length
limit, and whether the seat fell back on a stock phrase. Checks flag, never fix,
so the report shows what each seat really said."""

from __future__ import annotations

import re
import unicodedata

from .cards import Card
from .prompts import GLOBAL_BANNED

# Gaps a quote may honestly contain: an ellipsis, or an editorial [insertion].
ELLIPSIS = re.compile(r"\s*(?:\.\.\.|…|\[[^\]]*\])\s*")

# Where a quote can come from. "work" (and, in cross-review, "answers": another
# seat's round-one answer) is a real anchor. "card" and "prompt" mean the seat
# quoted its own instructions as if they were the work. "missing" is invented.
# "picture" is a quote from a picture under review: there's no text to check it against.
# "unmatched" is a cross-review quote of a picture that isn't in any answer: it may be read off
# the picture or be another seat's words misquoted, and neither can be told apart.
GOOD_SOURCES = ("work", "answers", "picture", "unmatched")
UNCHECKABLE = ("picture", "unmatched")
SOURCE_NOTES = {
    "picture": "read off the picture, not checked",
    "unmatched": "not in the answers; if read off the picture, not checked",
    "card": "quoted from its own card, not the work",
    "prompt": "quoted from the instructions, not the work",
    "missing": "not found anywhere",
}


def normalize(text: str) -> str:
    """Lowercase, straight quotes, punctuation and markup dropped, whitespace collapsed."""
    text = unicodedata.normalize("NFKC", text).lower()
    text = text.translate(str.maketrans({"‘": "'", "’": "'", "“": '"', "”": '"',
                                         "–": "-", "—": "-"}))
    text = re.sub(r"[^\w\s']", " ", text)
    return " ".join(text.split())


def quote_found(quote: str, text: str) -> bool:
    """True when the quote, or every piece of it around an ellipsis, is in the text.

    Headings count too: "## Model switching" matches a quote of "Model switching".
    "Most seats should raise [obvious flaws] each" matches around the brackets.
    Empty quotes are never found.
    """
    norm = normalize(text)
    pieces = [normalize(p) for p in ELLIPSIS.split(quote.strip().strip("\"'“”"))]
    pieces = [p for p in pieces if p]
    return bool(pieces) and all(p in norm for p in pieces)


INNER = re.compile(r"(?:^|[\s(:])['\"\u2018\u201c]([^'\"\u2019\u201d]{12,})['\"\u2019\u201d]")


def anchors(quote: str) -> list[str]:
    """What to look for: the quote itself, or, when it wraps quoted spans of at
    least three words ("You wrote 'the work was cut here'"), those spans."""
    inner = [m for m in INNER.findall(quote) if len(m.split()) >= 3]
    return inner or [quote]


def quote_source(quote: str, sources: list[tuple[str, str]]) -> str:
    """The name of the first source containing the quote, or "missing"."""
    for name, text in sources:
        if name in UNCHECKABLE or text and (quote_found(quote, text) or all(quote_found(a, text) for a in anchors(quote))):
            return name
    return "missing"


COPY_SHINGLE = 5
COPY_SHARE = 0.6


def _shingles(words: list[str], n: int) -> set[tuple[str, ...]]:
    return {tuple(words[i:i + n]) for i in range(max(1, len(words) - n + 1))}


def copied(point: str, quote: str, source: str) -> bool:
    """True when a point is mostly text lifted from its quote or the work
    instead of something the seat says about it: at least 60% of its
    five-word runs appear there verbatim. Empty points count as copied."""
    words = normalize(point).split()
    if not words:
        return True
    if normalize(point) == normalize(quote):
        return True
    n = min(COPY_SHINGLE, len(words))
    mine = _shingles(words, n)
    theirs = _shingles(normalize(quote).split(), n) | _shingles(normalize(source).split(), n)
    return len(mine & theirs) / len(mine) >= COPY_SHARE


# A point "raised by one seat only" must stand alone. It fails when it refers
# to a seat: a label ("Seat L"), seats in general ("other seats"), or a seat by
# name used as a seat ("the Recruiter seat", "the Skeptic's point"). A bare
# name is an ordinary word ("recruiters want a title") and a contrast word on
# its own ("whereas") is ordinary prose, so neither counts by itself; contrast
# words are reported when they sit within a few words of a seat reference.
SEAT_REFS = [
    re.compile(r"\b[Ss]eats?\s+[A-Z]\b(?!\w)"),
    re.compile(r"\b(?:other|another|the other|some|several|most|many|all|remaining|those)\s+"
               r"(?:seats?|voices?|reviewers?|members? of the council)\b", re.I),
    re.compile(r"\b(?:the|a|one|each|every)\s+(?:seat|voice)\b(?!\s+(?:that|which|who))", re.I),
]
SEAT_WORDS = r"(?:seat|voice|view|perspective|side|camp|position|argument|point|claim|critique|answer|concern)"
CONTRAST = re.compile(r"\b(?:whereas|contrary to|in contrast|unlike|counter(?:s|ed|ing)?|contradict\w*|"
                      r"disagree\w*|missed by|ignored by|overlooked by|dismissed by|rejected by)\b", re.I)
NEAR_WORDS = 6


# The chair sometimes starts a point with its own section key ("A singletons: ..."). Only the map's five
# section names count, not its field names, so "About: ...", "A point: ..." or "Pricing: ..." stays.
CHAIR_KEYS = r"(?:singletons|agreed|clashes|questions|dropped)"
ECHOED_LABEL = re.compile(rf"^\s*(?:[A-Z]\s+)?(?i:{CHAIR_KEYS})\s*:\s*")


def strip_echoed_labels(m: dict) -> tuple[dict, int]:
    """The map with any echoed section label cut from the start of its texts, and how many were cut."""
    n = 0

    def clean(text: str) -> str:
        nonlocal n
        cut = ECHOED_LABEL.sub("", text, count=1)
        if cut != text and cut:
            n += 1
            return cut
        return text

    def fields(d: dict, *keys: str) -> dict:
        return {**d, **{k: clean(d[k]) for k in keys if isinstance(d.get(k), str)}}

    out = {**m,
           "singletons": [fields(s, "point") for s in m.get("singletons", [])],
           "agreed": [fields(a, "point") for a in m.get("agreed", [])],
           "clashes": [{**fields(c, "about"), "sides": [fields(s, "position") for s in c.get("sides", [])]}
                       for c in m.get("clashes", [])],
           "questions": [clean(q) if isinstance(q, str) else q for q in m.get("questions", [])]}
    return out, n


def lone_point_refs(point: str, own_name: str, names: list[str]) -> list[str]:
    """Seat references in a singleton, plus contrast words next to them.
    Empty when the point stands alone."""
    spans: list[tuple[int, int, str]] = []
    for p in SEAT_REFS:
        spans += [(m.start(), m.end(), m.group(0)) for m in p.finditer(point)]
    for name in names:
        if name == own_name:
            continue
        bare = re.escape(name.removeprefix("The "))
        # A last word like the 3 in "Reviewer 3" isn't a name: it would match "3 points".
        last = name.split()[-1]
        alias = f"{bare}|{re.escape(last)}" if last.isalpha() else bare
        for pat in (rf"\b(?:the\s+)?(?:{alias})(?:'s)?\s+{SEAT_WORDS}s?\b", rf"\b(?:{alias})'s\b"):
            spans += [(m.start(), m.end(), m.group(0)) for m in re.finditer(pat, point, re.I)]
    if not spans:
        return []
    # One reference matched by two patterns ("the Skeptic's point", "Skeptic's") counts once.
    spans = [s for s in spans if not any(o != s and o[0] <= s[0] and s[1] <= o[1] for o in spans)]
    hits = [t for _, _, t in sorted(spans)]
    word_at = [m.start() for m in re.finditer(r"\S+", point)]

    def word_index(pos: int) -> int:
        return sum(1 for w in word_at if w <= pos) - 1

    for m in CONTRAST.finditer(point):
        i = word_index(m.start())
        if any(abs(i - word_index(a)) <= NEAR_WORDS or abs(i - word_index(b - 1)) <= NEAR_WORDS
               for a, b, _ in spans):
            hits.append(m.group(0))
    return list(dict.fromkeys(hits))


def phrase_hits(text: str, phrases) -> list[str]:
    """The phrases that appear in the text as whole words, after normalizing both."""
    norm = normalize(text)
    return [p for p in dict.fromkeys(phrases)
            if (n := normalize(p)) and re.search(rf"(?<!\w){re.escape(n)}(?!\w)", norm)]


def banned_hits(text: str, card: Card) -> list[str]:
    """Banned phrases (global and the card's own) that appear in the text."""
    return phrase_hits(text, GLOBAL_BANNED + card.banned)


def check_answer(answer: dict, card: Card, sources: list[tuple[str, str]], point_max: int) -> dict:
    """Round one: {field: source} for each quote, fields cut at the length
    limit, fields that only copy text, and stock phrases. `sources` is in
    priority order, the work first."""
    text = " ".join(part.get("point", "") for part in answer.values())
    work = sources[0][1]
    return {
        "quotes": {f: quote_source(part.get("quote", ""), sources) for f, part in answer.items()},
        "cut": [f for f, part in answer.items() if len(part.get("point", "")) >= point_max],
        "copied": [f for f, part in answer.items()
                   if copied(part.get("point", ""), part.get("quote", ""), work)],
        "banned": banned_hits(text, card),
    }


NOTE_KINDS = ("missed", "wrong")


def check_cross(notes: dict, card: Card, sources: list[tuple[str, str]], point_max: int) -> dict:
    """Cross-review: the same checks, per note, as lists in note order."""
    out = {"quotes": {}, "cut": {}, "copied": {}, "banned": []}
    text = []
    seen = "\n".join(t for name, t in sources if name in GOOD_SOURCES)
    for kind, items in notes.items():
        if kind not in NOTE_KINDS:
            continue  # endorsements are point IDs, not notes
        out["quotes"][kind] = [quote_source(i.get("quote", ""), sources) for i in items]
        out["cut"][kind] = [n for n, i in enumerate(items) if len(i.get("point", "")) >= point_max]
        out["copied"][kind] = [n for n, i in enumerate(items)
                               if copied(i.get("point", ""), i.get("quote", ""), seen)]
        text += [i.get("point", "") for i in items]
    out["banned"] = banned_hits(" ".join(text), card)
    return out


def seat_words(answer: dict, notes: dict) -> str:
    """Everything one seat wrote, in both rounds."""
    parts = [f"{p.get('quote', '')}\n{p.get('point', '')}" for p in answer.values()]
    parts += [f"{i.get('quote', '')}\n{i.get('point', '')}" for kind, items in notes.items()
              if kind in NOTE_KINDS for i in items]
    return "\n".join(parts)


def check_chairman(chair: dict, words: dict[str, str]) -> dict:
    """For each singleton and clash side: "ok" when its quote is in the named
    seat's own words, the seat it really came from, or "missing". `words` maps
    the seat field's values (labels; names in older runs) to everything that
    seat wrote."""
    def owner(entry: dict) -> str:
        q = entry.get("quote", "")
        if quote_found(q, words.get(entry["seat"], "")):
            return "ok"
        for name, text in words.items():
            if name != entry["seat"] and quote_found(q, text):
                return name
        return "missing"
    return {"singletons": [owner(s) for s in chair["singletons"]],
            "clashes": [[owner(side) for side in c["sides"]] for c in chair["clashes"]]}


# Chairman cards have no phrase section, so the list lives here.
CHAIR_VERDICT = ("overall", "on balance", "all things considered", "in conclusion", "the council agrees",
                 "the council thinks", "the council believes", "the council recommends", "the council's view",
                 "the consensus is", "the best path", "the best option", "the right call", "the verdict",
                 "we recommend", "i recommend", "my recommendation")


def md_escape(text: str) -> str:
    """Model-written text kept literal inside Markdown."""
    return re.sub(r"([\\`*_\[\]<>|])", r"\\\1", " ".join(text.split()))


def id_label(point_id: str) -> str:
    """The seat label an ID belongs to: "C" for both "C-weakness" and "C-n4"."""
    return point_id.split("-", 1)[0]


def map_rules(chair: dict, label_name: dict[str, str], work: str = "") -> dict:
    """The chairman's rules the schema can't hold, checked on the final map:
    verdict wording anywhere in it, an agreed point from half the seats or
    fewer, a singleton whose IDs come from more than one seat, a clash whose
    sides are all one seat, and agreed points or clash text that refer to
    seats (singletons are checked, fixed and dropped earlier). `label_name`
    maps every seat label to its plain name; seat fields from older runs hold
    names, which pass through. A verdict phrase the work itself uses ("the
    Overall Score widget") isn't counted, nor is a seat name the work uses
    (a recruited "The Tenant" on a lease)."""
    n = len(label_name)
    names = [x for x in label_name.values()
             if not phrase_hits(work, [x.removeprefix("The ")] + ([x.split()[-1]] if x.split()[-1].isalpha() else []))]
    texts = [(f"singleton {k}", s["point"]) for k, s in enumerate(chair.get("singletons", []), 1)]
    texts += [(f"agreed {k}", a["point"]) for k, a in enumerate(chair.get("agreed", []), 1)]
    for k, c in enumerate(chair.get("clashes", []), 1):
        texts += [(f"clash {k}", c["about"])]
        texts += [(f"clash {k}, side {j}", side["position"]) for j, side in enumerate(c["sides"], 1)]
    texts += [(f"question {k}", q) for k, q in enumerate(chair.get("questions", []), 1)]
    phrases = [p for p in CHAIR_VERDICT if not phrase_hits(work, [p])]
    verdict = [{"where": w, "phrases": hits} for w, t in texts if (hits := phrase_hits(t, phrases))]

    def seats_of(ids: list[str]) -> list[str]:
        return sorted({id_label(i) for i in ids} & label_name.keys())

    few = []
    for k, a in enumerate(chair.get("agreed", []), 1):
        seats = seats_of(a.get("ids", []))
        if 2 * len(seats) <= n:
            few.append({"entry": k, "seats": seats, "of": n})
    shared = [{"entry": k, "seats": seats} for k, s in enumerate(chair.get("singletons", []), 1)
              if len(seats := seats_of(s.get("ids", []))) > 1]
    one_seat = [k for k, c in enumerate(chair.get("clashes", []), 1) if len({side["seat"] for side in c["sides"]}) < 2]

    refs = []
    for k, a in enumerate(chair.get("agreed", []), 1):
        if hits := lone_point_refs(a["point"], "", names):
            refs.append({"where": f"agreed {k}", "refs": hits})
    for k, c in enumerate(chair.get("clashes", []), 1):
        if hits := lone_point_refs(c["about"], "", names):
            refs.append({"where": f"clash {k}", "refs": hits})
        for j, side in enumerate(c["sides"], 1):
            own = label_name.get(side["seat"], side["seat"])
            if hits := lone_point_refs(side["position"], own, names):
                refs.append({"where": f"clash {k}, side {j}", "refs": hits})
    return {"verdict": verdict, "agreed_few": few, "singleton_shared": shared, "clash_one_seat": one_seat,
            "refs": refs}


RULE_LINES = {"verdict": "lines with verdict wording", "agreed_few": "agreed points from half the seats or fewer",
              "singleton_shared": "singletons from more than one seat", "clash_one_seat": "clashes with one seat on every side",
              "refs": "agreed points or clash lines that refer to seats"}


def rule_counts(rules: dict) -> dict[str, int]:
    return {k: len(rules.get(k, [])) for k in RULE_LINES}


def tally(checks: dict) -> dict:
    """Counts across seats: quotes per source, cut points, answers with stock phrases."""
    by_source: dict[str, int] = {}
    cut = banned = n_copied = 0
    for ch in checks.values():
        quotes = ch["quotes"].values()
        flat = [s for q in quotes for s in (q if isinstance(q, list) else [q])]
        for s in flat:
            by_source[s] = by_source.get(s, 0) + 1
        c = ch["cut"]
        cut += sum(len(v) for v in c.values()) if isinstance(c, dict) else len(c)
        cp = ch.get("copied", [])
        n_copied += sum(len(v) for v in cp.values()) if isinstance(cp, dict) else len(cp)
        banned += bool(ch["banned"])
    return {"quotes": by_source, "total": sum(by_source.values()), "cut": cut, "copied": n_copied,
            "banned": banned}
