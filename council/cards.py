"""Persona cards: Markdown with YAML frontmatter, validated on load."""

from __future__ import annotations

import re
import tomllib
from dataclasses import dataclass, replace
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
# What a seat is for, by the kind of ask: core seats always sit, maybe seats may
# be added, the rest are left out (council/picker.py).
ASK_TYPES = ("document", "image", "question", "decision")
ROLES = ("core", "maybe")


class CardError(ValueError):
    pass


RECRUITED_ID = re.compile(r"r\d+-")


def is_recruited(card_or_meta) -> bool:
    cid = card_or_meta.id if isinstance(card_or_meta, Card) else card_or_meta["id"]
    return bool(RECRUITED_ID.match(cid))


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
    inputs: tuple[tuple[str, str], ...] = (("document", "core"),)

    def role(self, ask: str) -> str | None:
        return dict(self.inputs).get(ask)

    @property
    def tokens(self) -> int:
        return estimate_tokens(self.body)


def parse_card(text: str, path: Path) -> Card:
    m = re.match(r"\A---\n(.*?)\n---\n(.*)\Z", text, re.S)
    if not m:
        raise CardError(f"{path}: missing frontmatter")
    try:
        meta = yaml.safe_load(m.group(1)) or {}
    except yaml.YAMLError as e:
        raise CardError(f"{path}: frontmatter is not valid YAML: {e}") from e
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

    inputs = meta.get("inputs", {"document": "core"})
    if not isinstance(inputs, dict):
        raise CardError(f"{path}: inputs must map ask types to core or maybe")
    for ask, role in inputs.items():
        if ask not in ASK_TYPES or role not in ROLES:
            raise CardError(f"{path}: inputs takes {', '.join(ASK_TYPES)}, each core or maybe; not {ask}: {role}")
    # Documents keep every seat until FlawBench has enough pieces per type to
    # show a seat can be left out without losing catches.
    if kind == "seat" and inputs.get("document") != "core":
        raise CardError(f"{path}: every seat is core for documents")

    temperature = float(meta.get("temperature", 0.8))
    if not 0 <= temperature <= 2:
        raise CardError(f"{path}: temperature {temperature} out of range")

    return Card(
        id=str(meta["id"]), name=str(meta["name"]), kind=kind,
        order=int(meta.get("order", 0)), temperature=temperature,
        revision=int(meta.get("revision", 1)), body=body, path=path,
        shape=shape, banned=section_bullets(body, "Phrases you never use"),
        inputs=tuple((a, inputs[a]) for a in ASK_TYPES if a in inputs),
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
CONFIG = ROOT / "council.toml"


def seat_sets(config: Path = CONFIG) -> dict:
    """The seat sets in council.toml, and which one is the default."""
    sets = tomllib.loads(config.read_text())["seat_sets"]
    default = sets.pop("default")
    if default not in sets:
        raise CardError(f"council.toml: default seat set '{default}' isn't defined")
    return {"default": default, "sets": sets}


def review_settings(config: Path = CONFIG) -> dict:
    """The [review] table in council.toml: switches for how a review runs."""
    return {"endorse": False, "leads": False, "checklist": False, **tomllib.loads(config.read_text()).get("review", {})}


def generic_seats(n: int = 11, line: str = "", start: int = 1, prefix: str = "generic") -> list[Card]:
    """Plain reviewer seats; `line` is added to the prompt for a variant."""
    body = GENERIC_PROMPT + (f" {line}" if line else "")
    name = "Generic reviewer" if not line else "Cross-checking reviewer"
    return [Card(id=f"{prefix}-{i}", name=f"{name} {i}", kind="seat", order=start + i - 1,
                 temperature=GENERIC_TEMPERATURE, revision=1, body=body, path=Path("<generic>"))
            for i in range(1, n + 1)]


def plain_seats(points: int, temperatures: list[float]) -> list[Card]:
    """The compute-matched test's plain arm: the control prompt asking for N points, call k at persona seat k's temperature."""
    body = GENERIC_PROMPT + f" Give at least {points} separate points."
    return [Card(id=f"plain-{i}", name=f"Reviewer {i}", kind="seat", order=i, temperature=t, revision=1, body=body,
                 path=Path("<plain>"), shape=f"plain{points}")
            for i, t in enumerate(temperatures, 1)]


SWEEP_POINTS = 9


def sweep(cards: list[Card]) -> tuple[list[Card], Card]:
    """Sweep: the tuning's plain-9 arm, call k at persona seat k's temperature, merged by the personas' chairman."""
    seats, chair = council(cards)
    return plain_seats(SWEEP_POINTS, [c.temperature for c in seats]), chair


def open_seats(seats: list[Card], points: int) -> list[Card]:
    """The same seats answering round one with an open list of up to `points` points."""
    return [replace(c, shape=f"open{points}") for c in seats]


def seat_set(name: str, cards: list[Card], config: Path = CONFIG) -> tuple[list[Card], Card]:
    """The seats and chairman for a named set in council.toml."""
    seats, chair = council(cards)
    sets = seat_sets(config)["sets"]
    if name not in sets:
        raise CardError(f"seat set must be one of {', '.join(sets)}, not '{name}'")
    spec = sets[name]
    chosen = spec.get("seats", [])
    if chosen == "all":
        picked = seats
    else:
        picked, _ = council(cards, chosen) if chosen else ([], chair)
    n = spec.get("generic", 0)
    n = len(seats) if n == "same" else n
    line = spec.get("generic_line", "")
    extra = generic_seats(n, line, start=len(picked) + 1, prefix="checker" if line else "generic") if n else []
    if len(picked) + len(extra) < 2:
        raise CardError(f"seat set '{name}' has fewer than two seats")
    return picked + extra, chair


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
