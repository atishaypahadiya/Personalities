"""Persona cards: Markdown with YAML frontmatter, validated on load."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
PERSONAS = ROOT / "personas"

SECTIONS = (
    "Your job here", "Who you are", "What you love", "What you hate",
    "How you talk", "Your blind spot", "A line you'd say",
)
KINDS = ("seat", "bench", "chairman")
# Rough size limits (characters / 4). Thick enough to hold a voice,
# small enough that fourteen of them never crowd out the work.
TOKEN_RANGE = {"seat": (350, 750), "bench": (350, 750), "chairman": (250, 750)}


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
    missing = [s for s in SECTIONS if s not in headings]
    if missing:
        raise CardError(f"{path}: missing sections: {', '.join(missing)}")

    lo, hi = TOKEN_RANGE[kind]
    n = estimate_tokens(body)
    if not lo <= n <= hi:
        raise CardError(f"{path}: body is ~{n} tokens, expected {lo}-{hi}")

    temperature = float(meta.get("temperature", 0.8))
    if not 0 <= temperature <= 2:
        raise CardError(f"{path}: temperature {temperature} out of range")

    return Card(
        id=str(meta["id"]), name=str(meta["name"]), kind=kind,
        order=int(meta.get("order", 0)), temperature=temperature,
        revision=int(meta.get("revision", 1)), body=body, path=path,
    )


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
