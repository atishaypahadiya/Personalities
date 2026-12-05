"""Leads before round one: a model lists the facts the work states, and code
compares them. A lead is two statements of what looks like one fact with
different values; the seats judge whether it matters, nothing here does.

The model only lists; every comparison is code, so a lead always rests on two
quotes found in the work."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path

from .checks import ELLIPSIS, normalize, quote_found
from .facts import number

PROMPT = Path(__file__).resolve().parent.parent / "leads" / "facts.md"
MAX_FACTS = 80
MAX_LEADS = 10
# Short enough that a 9B model lists the end of a part as carefully as its start.
CHUNK_CHARS = 8000
# Subjects match when their content words overlap this much (Jaccard). On tuning v2's cached
# calls (seed 101), 0.6 pointed at 3 of 15 planted contradictions, 0.5 at 8, 0.4 at 8 with
# twice the leads on clean versions.
SUBJECT_MATCH = 0.5
STOP = set("a an the of for to in on at by per and or with from is are be this that its their our your "
           "number amount".split())
MONTH_WORDS = {w: i for i, names in enumerate(
    ["jan january", "feb february", "mar march", "apr april", "may", "jun june", "jul july", "aug august",
     "sep sept september", "oct october", "nov november", "dec december"], 1) for w in names.split()}
WEEKDAY_WORDS = {w: i for i, names in enumerate(
    ["mon monday", "tue tues tuesday", "wed weds wednesday", "thu thur thurs thursday", "fri friday",
     "sat saturday", "sun sunday"]) for w in names.split()}
MONTH = "(" + "|".join(sorted(MONTH_WORDS, key=len, reverse=True)) + r")\.?"
DAY_MONTH = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?(?:\s+of)?\s+" + MONTH + r"\b(?:,?\s+(\d{4}))?")
MONTH_DAY = re.compile(r"\b" + MONTH + r"\s+(\d{1,2})(?:st|nd|rd|th)?\b(?:,?\s+(\d{4}))?")
ISO_DATE = re.compile(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")
SLASH_DATE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{2}|\d{4})\b")
WEEKDAY = re.compile(r"\b(" + "|".join(sorted(WEEKDAY_WORDS, key=len, reverse=True)) + r")s?\b")
GENERIC = set("name person people place location date day days week month year time when where value "
              "count total price cost size type kind".split())
EVERY_DAY = re.compile(r"\b(?:every|each) day\b|\bdaily\b|\b(?:seven|7) days a week\b")
EXCEPT = re.compile(r"\b(?:except|apart from|not|closed)\b")
# Words that name one of several things ("adult ticket price", "child ticket price"):
# subjects differing only in these are two facts, not one fact stated twice.
QUALIFIERS = set("first second third fourth fifth last final next previous earlier later early late adult adults "
                 "child children kid kids junior senior student students member members non morning afternoon "
                 "evening night weekday weekend old new current former minimum maximum min max lower upper "
                 "basic standard pro premium plus free paid single double return one two three".split())
DAY_RANGE = re.compile(r"\b(" + "|".join(sorted(WEEKDAY_WORDS, key=len, reverse=True)) + r")s?\s*(?:to|-|–|until|till)\s*("
                       + "|".join(sorted(WEEKDAY_WORDS, key=len, reverse=True)) + r")s?\b")
SCALE_WORDS = {"hundred": 100, "thousand": 1000, "million": 1e6}
APPROX = r"about|around|roughly|nearly|almost|approximately|some|just over|just under"
ABOVE, BELOW = r"over|more than|at least|from", r"under|less than|fewer than|up to|at most"
QUANTITY = re.compile(rf"^(?:(?P<above>{ABOVE})|(?P<below>{BELOW}))?\s*"
                      r"(?P<a>\d[\d,]*(?:\.\d+)?)(?:st|nd|rd|th)?"
                      r"(?:\s*(?:-|–|to)\s*(?P<b>\d[\d,]*(?:\.\d+)?)(?:st|nd|rd|th)?)?\s*(?P<plus>\+)?\s*(?P<unit>.*)$")
BARE_NUMBER = re.compile(r"\b\d+(?:\.\d+)?\b")
# "10.30" alone is as likely a number as a time, so a dot counts only with am or pm.
TIME = re.compile(r"\b(\d{1,2})(?::(\d{2})|\.(\d{2})(?=\s*[ap]\.?m))?\s*(am|pm|a\.m\.|p\.m\.)?(?!\w)")
NOON = re.compile(r"\b(?:noon|midday)\b")
SCALE = {"k": 1e3, "m": 1e6, "mn": 1e6, "million": 1e6, "bn": 1e9, "billion": 1e9}
# The suffix needs a word end ("£5 more" isn't £5m), the amount doesn't ("£2.50pp").
MONEY = re.compile(r"([£$€])\s?(\d[\d,]*(?:\.\d+)?)(?:\s?(k|mn|m|million|bn|billion)\b)?")
PERCENT = re.compile(r"(\d+(?:\.\d+)?)\s?(?:%|per\s?cent)")

SCHEMA = {
    "type": "object",
    "properties": {"facts": {"type": "array", "maxItems": MAX_FACTS, "items": {
        "type": "object",
        "properties": {"about": {"type": "string", "maxLength": 60},
                       "value": {"type": "string", "maxLength": 60},
                       "quote": {"type": "string", "maxLength": 300},
                       "one_of_several": {"type": "boolean"}},
        "required": ["about", "value", "quote", "one_of_several"]}}},
    "required": ["facts"],
}


@dataclass(frozen=True)
class Fact:
    about: str
    value: str
    quote: str
    several: bool = False


def prompt_hash() -> str:
    return hashlib.sha256(PROMPT.read_bytes()).hexdigest()[:12]


def chunks(text: str, limit: int = CHUNK_CHARS) -> list[str]:
    """The work in parts of at most `limit` characters, cut between paragraphs
    (or lines, for a paragraph longer than the limit)."""
    parts, cur = [], ""
    for para in re.split(r"(\n\s*\n)", text):
        pieces = [para] if len(para) <= limit else para.splitlines(keepends=True)
        for p in pieces:
            if cur and len(cur) + len(p) > limit:
                parts.append(cur)
                cur = ""
            cur += p
    if cur.strip():
        parts.append(cur)
    return parts or [text]


def messages(part: str, about: str, i: int, n: int) -> list[dict]:
    where = f"This is part {i + 1} of {n} of the work.\n\n" if n > 1 else ""
    what = f"What this is: {about}\n\n" if about else ""
    return [{"role": "user", "content": PROMPT.read_text().format(work=f"{where}{what}{part}")}]


def parse(content: dict) -> list[Fact]:
    return [Fact(f["about"].strip(), f["value"].strip(), f["quote"].strip(), bool(f.get("one_of_several")))
            for f in content.get("facts", []) if f.get("about") and f.get("value") and f.get("quote")]


def compact(text: str) -> str:
    return re.sub(r"[\W_]+", "", normalize(text))


def grounded(f: Fact, text: str) -> bool:
    """The quote is in the work and the value is in the quote, so a row can't
    carry a value the model made up."""
    return quote_found(f.quote, text) and bool(compact(f.value)) and compact(f.value) in compact(f.quote)


def singular(word: str) -> str:
    if len(word) > 4 and re.search(r"(?:s|x|ch|sh)es$", word):
        return word[:-2]
    return word[:-1] if len(word) > 3 and word.endswith("s") and not word.endswith("ss") else word


QUALIFIER_STEMS = frozenset(singular(w) for w in QUALIFIERS)  # subjects are compared singularised


def subject(about: str) -> frozenset[str]:
    return frozenset(singular(w) for w in re.findall(r"[a-z0-9]+", about.lower()) if w not in STOP)


def same_subject(a: frozenset[str], b: frozenset[str]) -> bool:
    # Sharing only a type word ("person name", "place name") says nothing about being one fact.
    shared = a & b
    if (a - b) & QUALIFIER_STEMS and (b - a) & QUALIFIER_STEMS:
        return False
    return bool(shared - GENERIC) and len(shared) / len(a | b) >= SUBJECT_MATCH


def quantity(value: str) -> dict | None:
    """A count or amount as the range it allows: "over 100" is above 100, "10-12" is
    10 to 12, "3.8+" is 3.8 or more; None when the value isn't one."""
    v = value.strip().lower()
    approx = bool(m := re.match(rf"(?:{APPROX})\s+", v))
    v = v[m.end():] if m else v
    words = v.split()
    if words and (n := number(words[0])) is not None and not re.match(r"\d", words[0]):
        rest = words[1:]
        if rest[:1] and rest[0] in SCALE_WORDS:
            n, rest = n * SCALE_WORDS[rest[0]], rest[1:]
        lo = hi = n
        if rest[:1] in (["to"], ["-"], ["or"]) and len(rest) > 1 and (m2 := number(rest[1])) is not None:
            hi, rest = m2, rest[2:]  # "two to three hours"
        unit = rest
    elif m := QUANTITY.match(v):
        a, b = float(m["a"].replace(",", "")), float((m["b"] or m["a"]).replace(",", ""))
        lo, hi = (a, b)
        # Bounds touch their number: writers use "over 100" and "100" loosely for one figure.
        if m["above"] or m["plus"]:
            lo, hi = a, float("inf")
        elif m["below"]:
            lo, hi = float("-inf"), a
        unit = m["unit"].split()
    else:
        return None
    if approx:
        lo, hi = lo * 0.9, hi * 1.1  # "about 400" allows 420, not 600
    if len(unit) > 3:
        return None
    return {"kind": "number", "lo": lo, "hi": hi, "unit": " ".join(singular(w) for w in unit)}


def _dates(v: str) -> tuple[list[tuple], str]:
    """(month, day, year or None) for every date in v, and v without them."""
    found = []
    for m in ISO_DATE.finditer(v):
        found.append((int(m[2]), int(m[3]), m[1]))
    v = ISO_DATE.sub(" ", v)
    for m in SLASH_DATE.finditer(v):
        a, b = int(m[1]), int(m[2])
        day, month = (b, a) if b > 12 else (a, b)  # day first unless only month-first makes sense
        found.append((month, day, m[3] if len(m[3]) == 4 else "20" + m[3]))
    v = SLASH_DATE.sub(" ", v)
    for m in DAY_MONTH.finditer(v):
        found.append((MONTH_WORDS[m[2]], int(m[1]), m[3]))
    v = DAY_MONTH.sub(" ", v)
    for m in MONTH_DAY.finditer(v):
        found.append((MONTH_WORDS[m[1]], int(m[2]), m[3]))
    return found, MONTH_DAY.sub(" ", v)


def value_of(value: str) -> dict:
    """A comparable form of a value. Amounts, percents, dates, weekdays and
    times are read wherever they sit in it; a value with none of them is a
    count with a unit, or text."""
    v = value.strip().lower()
    parts = {}
    if money := [(m[1], float(m[2].replace(",", "")) * SCALE.get(m[3] or "", 1)) for m in MONEY.finditer(v)]:
        parts["money"] = tuple(money)
    v = MONEY.sub(" ", v)
    if percent := [float(m[1]) for m in PERCENT.finditer(v)]:
        parts["percent"] = tuple(percent)
    v = PERCENT.sub(" ", v)
    dates, v = _dates(v)
    if dates:
        parts["date"] = tuple(dates)
    times = [720] * len(NOON.findall(v))
    for m in TIME.finditer(v):
        if m[2] or m[4]:
            h, half = int(m[1]), (m[4] or "").replace(".", "")
            h = h % 12 + (12 if half == "pm" else 0) if half else h
            times.append(h * 60 + int(m[2] or m[3] or 0))
    v = TIME.sub(lambda m: " " if m[2] or m[4] else m[0], NOON.sub(" ", v))
    if times:
        parts["time"] = tuple(times)
    # "every day except Monday": days named after "except" are taken away, not added.
    cut = m.start() if (m := EXCEPT.search(v)) else len(v)
    days = set()
    for piece, sign in ((v[:cut], 1), (v[cut:], -1)):
        named = set(range(7)) if EVERY_DAY.search(piece) else set()
        for m in DAY_RANGE.finditer(piece):
            a, b = WEEKDAY_WORDS[m[1]], WEEKDAY_WORDS[m[2]]
            named |= {(a + i) % 7 for i in range((b - a) % 7 + 1)}
        rest = DAY_RANGE.sub(" ", EVERY_DAY.sub(" ", piece))
        # "Sun" or "Sat" alone is as likely a name ("the Sun Inn") as a day.
        named |= {WEEKDAY_WORDS[m[1]] for m in WEEKDAY.finditer(rest) if len(m[1]) > 3 or dates or times}
        days = days | named if sign > 0 else days - named
    v = DAY_RANGE.sub(" ", EVERY_DAY.sub(" ", v))
    if days:
        parts["weekday"] = tuple(sorted(days))
    if parts and (left := BARE_NUMBER.findall(v)):
        parts["n"] = tuple(float(x) for x in left)  # "Gate 5 at 10am": the gate is part of the value
    if parts:
        return {"kind": "parts", **parts}
    if q := quantity(value):
        return q
    words = re.findall(r"[a-z0-9]+", value.lower())
    return {"kind": "text", "words": frozenset(words[1:] if words[:1] in (["the"], ["a"], ["an"]) else words)}


def _differ(a: tuple, b: tuple, key: str) -> bool:
    if key == "weekday":
        if len(a) > 1 and len(b) > 1:
            return set(a) != set(b)  # "every day" against "Wednesday to Sunday"
        return not set(a) & set(b)  # "Saturday" is one of "Saturdays and Sundays"
    if len(a) != len(b):
        # "£12" against "£12 or £20 for two" isn't a clash; a date's missing year matches any.
        same = (lambda x: x[:2]) if key == "date" else (lambda x: x)
        return not {same(x) for x in a} & {same(x) for x in b}
    if key == "date":
        return any(x[:2] != y[:2] or (x[2] and y[2] and x[2] != y[2]) for x, y in zip(sorted(a), sorted(b)))
    return sorted(a) != sorted(b)


def clash(a: dict, b: dict) -> bool:
    """Two values of one fact that can't both be true. Only parts both sides
    give are compared, so "Saturday" and "14 March" aren't a clash."""
    if a["kind"] != b["kind"]:
        return False
    if a["kind"] == "parts":
        return any(_differ(a[k], b[k], k) for k in a.keys() & b.keys() - {"kind"})
    if a["kind"] == "number":
        apart = a["hi"] < b["lo"] or b["hi"] < a["lo"]
        return apart and (a["unit"] == b["unit"] or not a["unit"] or not b["unit"])
    wa, wb = a["words"], b["words"]
    return bool(wa and wb) and not wa <= wb and not wb <= wa


def find(facts: list[Fact], text: str) -> tuple[list[dict], dict]:
    """Leads from the listed facts, and counts of what was dropped on the way."""
    kept = [f for f in facts if grounded(f, text)]
    counts = {"facts": len(facts), "ungrounded": len(facts) - len(kept)}
    leads, seen = [], set()
    # A list's items differ on purpose ("5 March", "12 March"), so they're never compared with
    # each other; a single mention is a lead only when it matches none of its list's items.
    single = [f for f in kept if not f.several]
    listed = [f for f in kept if f.several]
    paragraphs = [normalize(x) for x in re.split(r"\n\s*\n", text)]

    def where(quote: str) -> set[int]:
        q = max((normalize(x) for x in ELLIPSIS.split(quote)), key=len, default="")
        return {i for i, x in enumerate(paragraphs) if q and q in x}

    for f in single:
        items = [g for g in listed if same_subject(subject(f.about), subject(g.about))]
        # A row in the same sentence or paragraph as its list is most likely an item the
        # model forgot to mark ("5, 12 and 19 March" with only two marked), not a clash.
        if any(where(g.quote) & where(f.quote) for g in items):
            continue
        if items and all(clash(value_of(f.value), value_of(g.value)) for g in items):
            key = (subject(f.about), compact(f.value))
            if key not in seen:
                seen.add(key)
                quotes = list(dict.fromkeys(g.quote for g in items))
                leads.append({"kind": "not in the list", "quote": " / ".join([f.quote] + quotes[:3]),
                              "says": f"'{f.value}' is none of the values listed for '{items[0].about}': "
                                      + ", ".join(dict.fromkeys(g.value for g in items))})
    for i, f in enumerate(single):
        for g in single[i + 1:]:
            if normalize(f.quote) in normalize(g.quote) or normalize(g.quote) in normalize(f.quote):
                continue  # one statement listed twice, or a comparison within one sentence
            if not same_subject(subject(f.about), subject(g.about)) or not clash(value_of(f.value), value_of(g.value)):
                continue
            key = (subject(f.about) | subject(g.about), frozenset((compact(f.value), compact(g.value))))
            if key in seen:
                continue
            seen.add(key)
            leads.append({"kind": "two statements", "quote": f"{f.quote} / {g.quote}",
                          "says": f"two values for '{f.about}': {f.value} and {g.value}"})
    counts["leads"] = len(leads)
    if len(leads) > MAX_LEADS:
        counts["leads_cut"] = len(leads) - MAX_LEADS
    return leads[:MAX_LEADS], counts

