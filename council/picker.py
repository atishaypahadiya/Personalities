"""Which seats sit in a review, by the kind of ask: rules first, the model only
when the rules leave a choice open."""

from __future__ import annotations

from typing import Awaitable, Callable

from .cards import ASK_TYPES, Card, CardError

MIN_SEATS, MAX_SEATS = 5, 7
DOCUMENT_INPUTS = ("text", "document", "page", "folder")

Chooser = Callable[[list[Card], int, int], Awaitable[list[str]]]


def ask_type(input_kind: str) -> str:
    ask = "document" if input_kind in DOCUMENT_INPUTS else input_kind
    if ask not in ASK_TYPES:
        raise CardError(f"no seats are set up for {input_kind} input; cards take {', '.join(ASK_TYPES)}")
    return ask


def check(seats: list[Card]) -> None:
    """Fails when the cards can't give 5 to 7 seats for some ask type."""
    for ask in ASK_TYPES:
        by_rules(seats, ask)


def by_rules(seats: list[Card], ask: str) -> tuple[list[Card], list[Card], str]:
    """The seats the rules settle, the maybe seats left to choose from (empty when
    settled), and how they were picked."""
    if ask == "document":
        return list(seats), [], "every seat (documents keep them all)"
    core = [s for s in seats if s.role(ask) == "core"]
    maybe = [s for s in seats if s.role(ask) == "maybe"]
    if len(core) > MAX_SEATS:
        raise CardError(f"{len(core)} seats are core for {ask}; at most {MAX_SEATS} may be")
    if len(core) >= MIN_SEATS:
        return core, [], f"the seats core for {ask}"
    if len(core) + len(maybe) <= MAX_SEATS:
        if len(core) + len(maybe) < MIN_SEATS:
            raise CardError(f"only {len(core) + len(maybe)} seats take {ask}; a review needs {MIN_SEATS}")
        return core + maybe, [], f"every seat that takes {ask}"
    return core, maybe, ""


async def pick(seats: list[Card], ask: str, choose: Chooser | None = None) -> tuple[list[Card], str]:
    chosen, open_, how = by_rules(seats, ask)
    if not open_:
        return chosen, how
    lo, hi = MIN_SEATS - len(chosen), MAX_SEATS - len(chosen)
    ids = {s.id: s for s in open_}
    picked: list[str] = []
    if choose is not None:
        try:
            picked = [i for i in dict.fromkeys(await choose(open_, lo, hi)) if i in ids][:hi]
        except Exception:  # noqa: BLE001 - a failed suggestion falls back to card order, never fails the review
            picked = []
    extra = [ids[i] for i in picked]
    extra += [s for s in open_ if s not in extra][:max(0, lo - len(extra))]
    how = (f"the seats core for {ask}, and ones the model chose for this ask" if picked
           else f"the seats core for {ask}, and the first maybe seats in card order")
    if picked and len(picked) < lo:
        how += ", topped up in card order"
    return sorted(chosen + extra, key=lambda c: (c.order, c.id)), how
