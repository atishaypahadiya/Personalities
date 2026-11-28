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
GOOD_SOURCES = ("work", "answers")
SOURCE_NOTES = {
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
        if text and (quote_found(quote, text) or all(quote_found(a, text) for a in anchors(quote))):
            return name
    return "missing"


def banned_hits(text: str, card: Card) -> list[str]:
    """Banned phrases (global and the card's own) that appear in the text."""
    norm = normalize(text)
    hits = []
    for phrase in dict.fromkeys(GLOBAL_BANNED + card.banned):
        p = normalize(phrase)
        if p and re.search(rf"(?<!\w){re.escape(p)}(?!\w)", norm):
            hits.append(phrase)
    return hits


def check_answer(answer: dict, card: Card, sources: list[tuple[str, str]], point_max: int) -> dict:
    """Round one: {field: source} for each quote, fields cut at the length
    limit, and stock phrases. `sources` is in priority order, the work first."""
    text = " ".join(part.get("point", "") for part in answer.values())
    return {
        "quotes": {f: quote_source(part.get("quote", ""), sources) for f, part in answer.items()},
        "cut": [f for f, part in answer.items() if len(part.get("point", "")) >= point_max],
        "banned": banned_hits(text, card),
    }


def check_cross(notes: dict, card: Card, sources: list[tuple[str, str]], point_max: int) -> dict:
    """Cross-review: the same checks, per note, as lists in note order."""
    out = {"quotes": {}, "cut": {}, "banned": []}
    text = []
    for kind, items in notes.items():
        out["quotes"][kind] = [quote_source(i.get("quote", ""), sources) for i in items]
        out["cut"][kind] = [n for n, i in enumerate(items) if len(i.get("point", "")) >= point_max]
        text += [i.get("point", "") for i in items]
    out["banned"] = banned_hits(" ".join(text), card)
    return out


def seat_words(answer: dict, notes: dict) -> str:
    """Everything one seat wrote, in both rounds."""
    parts = [f"{p.get('quote', '')}\n{p.get('point', '')}" for p in answer.values()]
    parts += [f"{i.get('quote', '')}\n{i.get('point', '')}" for items in notes.values() for i in items]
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


def tally(checks: dict) -> dict:
    """Counts across seats: quotes per source, cut points, answers with stock phrases."""
    by_source: dict[str, int] = {}
    cut = banned = 0
    for ch in checks.values():
        quotes = ch["quotes"].values()
        flat = [s for q in quotes for s in (q if isinstance(q, list) else [q])]
        for s in flat:
            by_source[s] = by_source.get(s, 0) + 1
        c = ch["cut"]
        cut += sum(len(v) for v in c.values()) if isinstance(c, dict) else len(c)
        banned += bool(ch["banned"])
    return {"quotes": by_source, "total": sum(by_source.values()), "cut": cut, "banned": banned}
