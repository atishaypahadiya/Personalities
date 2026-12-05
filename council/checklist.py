"""The checklist pass before round one: a model writes what this kind of work
must contain, a second call says which items the work covers, and code checks
every "covered" against a quote found in the work. Items nobody could show are
there become leads ("maybe missing"); the seats judge them, nothing here does.

Models notice omissions poorly and check presence well, so the model is never
asked what is missing, only what should be there and whether each item is."""

from __future__ import annotations

import hashlib
from pathlib import Path

from .checks import ELLIPSIS, normalize, quote_found
from .leads import chunks

DIR = Path(__file__).resolve().parent.parent / "checklist"
ITEMS, CHECK = DIR / "items.md", DIR / "check.md"
MIN_ITEMS, MAX_ITEMS = 5, 12
# Every lead is something the seats must weigh on a clean version too; more than this and a
# confused checklist would drown the review.
MAX_MISSING = 6
# Without a stated purpose the item call sees the opening of the work, to tell what kind it is.
OPENING_CHARS = 1500
# A quote this short ("the date") could stand for almost any item, so it shows nothing is there.
MIN_QUOTE_WORDS = 3

ITEMS_SCHEMA = {
    "type": "object",
    "properties": {"items": {"type": "array", "minItems": MIN_ITEMS, "maxItems": MAX_ITEMS,
                             "items": {"type": "string", "maxLength": 120}}},
    "required": ["items"],
}


def check_schema(n: int) -> dict:
    return {
        "type": "object",
        "properties": {"items": {"type": "array", "minItems": n, "maxItems": n, "items": {
            "type": "object",
            "properties": {"number": {"type": "integer", "minimum": 1, "maximum": n},
                           "present": {"type": "boolean"},
                           "quote": {"type": "string", "maxLength": 300}},
            "required": ["number", "present", "quote"]}}},
        "required": ["items"],
    }


def prompt_hash() -> str:
    return hashlib.sha256(ITEMS.read_bytes() + b"\0" + CHECK.read_bytes()).hexdigest()[:12]


def items_messages(about: str, text: str) -> list[dict]:
    if about:
        what = f"The work is: {about}"
    else:
        what = f"The work's opening, to tell what kind of work it is:\n\n<opening>\n{text[:OPENING_CHARS]}\n</opening>"
    return [{"role": "user", "content": ITEMS.read_text().format(what=what)}]


def parse_items(content: dict) -> list[str]:
    seen, out = set(), []
    for it in content.get("items", []):
        line = " ".join(str(it).split())
        if line and line.casefold() not in seen:
            seen.add(line.casefold())
            out.append(line)
    return out[:MAX_ITEMS]


def check_messages(part: str, about: str, items: list[str], i: int, n: int) -> list[dict]:
    where = f"This is part {i + 1} of {n} of the work.\n\n" if n > 1 else ""
    what = f"What this is: {about}\n\n" if about else ""
    listed = "\n".join(f"{k}. {it}" for k, it in enumerate(items, 1))
    return [{"role": "user", "content": CHECK.read_text().format(work=f"{where}{what}{part}", items=listed)}]


def shows(quote: str, text: str) -> bool:
    """The quote is in the work and long enough to show something specific is there."""
    words = max((len(normalize(p).split()) for p in ELLIPSIS.split(quote)), default=0)
    return words >= MIN_QUOTE_WORDS and quote_found(quote, text)


def missing(items: list[str], answers: list[dict], text: str) -> tuple[list[dict], dict]:
    """Leads for items no part showed present, and counts. An item called present with a quote
    the work doesn't hold counts as not shown."""
    shown, unshown_claims = set(), 0
    for ans in answers:
        for row in ans.get("items", []):
            k = row.get("number")
            if not isinstance(k, int) or not 1 <= k <= len(items) or not row.get("present"):
                continue
            if shows(row.get("quote", ""), text):
                shown.add(k)
            else:
                unshown_claims += 1
    leads = [{"kind": "maybe missing", "item": it} for k, it in enumerate(items, 1) if k not in shown]
    counts = {"items": len(items), "present": len(shown), "unshown": unshown_claims, "missing": len(leads)}
    if len(leads) > MAX_MISSING:
        counts["missing_cut"] = len(leads) - MAX_MISSING
    return leads[:MAX_MISSING], counts


def parts(text: str) -> list[str]:
    return chunks(text)
