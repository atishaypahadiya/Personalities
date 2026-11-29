"""Persona cards: Markdown with YAML frontmatter, validated on load."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
PERSONAS = ROOT / "personas"

BASE_SECTIONS = (
    "Your job here", "Who you are", "What you love", "What you hate",
    "How you talk", "Your blind spot", "A line you'd say",
)
# Added after phase 1: each seat looks through its own lens first, asks its own
# kind of question, and names the stock phrases it must not drift into.
VOICE_SECTIONS = ("Where you look first", "How you ask", "Phrases you never use")
SECTIONS = {"seat": BASE_SECTIONS + VOICE_SECTIONS, "bench": BASE_SECTIONS + VOICE_SECTIONS,
            "chairman": BASE_SECTIONS}
KINDS = ("seat", "bench", "chairman")
SHAPES = ("critic", "advocate")
# Rough size limits (characters / 4). Thick enough to hold a voice,
# small enough that fourteen of them never crowd out the work.
TOKEN_RANGE = {"seat": (450, 900), "bench": (450, 900), "chairman": (250, 750)}


class CardError(ValueError):
    pass


def estimate_tokens(text: str) -> int:
    return round(len(text) / 4)


@dataclass(frozen=True)
class Card:
    id: str
    name: str
    kind: str
    order: int
    temperature: float
    revision: int
    body: str
    path: Path
    shape: str = "critic"
    banned: tuple[str, ...] = ()

    @property
    def tokens(self) -> int:
        return estimate_tokens(self.body)


def parse_card(text: str, path: Path) -> Card:
    m = re.match(r"\A---\n(.*?)\n---\n(.*)\Z", text, re.S)
    if not m:
        raise CardError(f"{path}: missing frontmatter")
    meta = yaml.safe_load(m.group(1)) or {}
    body = m.group(2).strip()

    for key in ("id", "name", "kind"):
        if not meta.get(key):
            raise CardError(f"{path}: frontmatter needs '{key}'")
    kind = meta["kind"]
    if kind not in KINDS:
        raise CardError(f"{path}: kind must be one of {', '.join(KINDS)}, not '{kind}'")

    headings = re.findall(r"^## (.+?)\s*$", body, re.M)
    missing = [s for s in SECTIONS[kind] if s not in headings]
    if missing:
        raise CardError(f"{path}: missing sections: {', '.join(missing)}")

    lo, hi = TOKEN_RANGE[kind]
    n = estimate_tokens(body)
    if not lo <= n <= hi:
        raise CardError(f"{path}: body is ~{n} tokens, expected {lo}-{hi}")

    shape = str(meta.get("shape", "critic"))
    if shape not in SHAPES:
        raise CardError(f"{path}: shape must be one of {', '.join(SHAPES)}, not '{shape}'")

    temperature = float(meta.get("temperature", 0.8))
    if not 0 <= temperature <= 2:
        raise CardError(f"{path}: temperature {temperature} out of range")

    return Card(
        id=str(meta["id"]), name=str(meta["name"]), kind=kind,
        order=int(meta.get("order", 0)), temperature=temperature,
        revision=int(meta.get("revision", 1)), body=body, path=path,
        shape=shape, banned=section_bullets(body, "Phrases you never use"),
    )


def section_bullets(body: str, heading: str) -> tuple[str, ...]:
    """The bullet items under one '## heading', with quotes and trailing dots removed."""
    m = re.search(rf"^## {re.escape(heading)}\s*\n(.*?)(?=^## |\Z)", body, re.M | re.S)
    if not m:
        return ()
    items = [l[2:].strip() for l in m.group(1).splitlines() if l.startswith("- ")]
    return tuple(i.strip('"\u201c\u201d').rstrip(".…").strip() for i in items if i)


def load_cards(root: Path = PERSONAS) -> list[Card]:
    cards = [parse_card(p.read_text(), p) for p in sorted(root.rglob("*.md"))]
    seen: dict[str, Path] = {}
    for c in cards:
        if c.id in seen:
            raise CardError(f"duplicate id '{c.id}' in {seen[c.id]} and {c.path}")
        seen[c.id] = c.path
    return cards


def council(cards: list[Card], only: list[str] | None = None) -> tuple[list[Card], Card]:
    """Standing seats in order, and the one chairman."""
    seats = sorted((c for c in cards if c.kind == "seat"), key=lambda c: (c.order, c.id))
    if only:
        unknown = set(only) - {c.id for c in seats}
        if unknown:
            raise CardError(f"unknown seats: {', '.join(sorted(unknown))}")
        seats = [c for c in seats if c.id in only]
    if len(seats) < 2:
        raise CardError("a review needs at least two seats")
    chairs = [c for c in cards if c.kind == "chairman"]
    if len(chairs) != 1:
        raise CardError(f"expected exactly one chairman card, found {len(chairs)}")
    return seats, chairs[0]


# The control for the eval: one plain reviewer prompt in every seat, no persona.
# If the persona council finds no more than eleven copies of this, the personas
# aren't what's doing the work.
GENERIC_PROMPT = """\
You are a reviewer. Read the work carefully and review it honestly: what works, what doesn't, and what \
the author should change. Be specific, and point at the exact text you mean."""
GENERIC_TEMPERATURE = 0.8  # about the persona seats' mean (0.6-1.0)
SEAT_SETS = ("personas", "generic")


def generic_seats(n: int = 11) -> list[Card]:
    return [Card(id=f"generic-{i}", name=f"Generic reviewer {i}", kind="seat", order=i,
                 temperature=GENERIC_TEMPERATURE, revision=1, body=GENERIC_PROMPT, path=Path("<generic>"))
            for i in range(1, n + 1)]


def seat_set(name: str, cards: list[Card]) -> tuple[list[Card], Card]:
    """The seats and chairman for an eval: the persona council, or the control."""
    seats, chair = council(cards)
    if name == "generic":
        return generic_seats(len(seats)), chair
    if name != "personas":
        raise CardError(f"seat set must be one of {', '.join(SEAT_SETS)}, not '{name}'")
    return seats, chair


def bench(cards: list[Card], ids: list[str]) -> list[Card]:
    """Audience voices by id, in card order."""
    voices = {c.id: c for c in cards if c.kind == "bench"}
    unknown = [i for i in ids if i not in voices]
    if unknown:
        raise CardError(f"unknown bench voices: {', '.join(unknown)} "
                        f"(the bench is {', '.join(sorted(voices))})")
    return sorted((voices[i] for i in dict.fromkeys(ids)), key=lambda c: (c.order, c.id))


def is_audience(card_or_meta) -> bool:
    kind = card_or_meta["kind"] if isinstance(card_or_meta, dict) else card_or_meta.kind
    return kind == "bench"
