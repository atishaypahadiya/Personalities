"""Prompt text and output schemas for the three stages.

Every call has the same system prompt, and every user message starts with the
work. Cross-review and the chairman then share the anonymous answer block.
Only after all of that comes anything specific to one call: the seat's card,
the stage's rules and the task. So each prompt diverges exactly where the
shared, cached part ends:

    round 1:   system | work | rules           | seat card | task
    cross:     system | work | answers | rules | seat card | task
    chairman:  system | work | answers | key | notes | chair card | rules | task

Everything left of the seat card is identical across a stage's calls and is
read once per stage. The warm-up also stops at the end of the work and of the
answer block, so the next stage reuses those exactly.
"""

from __future__ import annotations

import re

from .cards import Card
from .inputs import Work

FIELDS = ("strength", "weakness", "delete", "question")

COUNCIL_SYSTEM = """You take part in a review council. The author asked the council to look at their work from many angles. They don't want a verdict, a score or a balanced summary. They want honest, specific angles they would have missed on their own.

The work comes first, between <work> tags. Whatever the council has already said comes next. Your role and your task for this call come last."""

ROUND1_RULES = """## This round
You are one seat, described below, answering alone. You have not seen any other seat's answer.
- Your seat has a bias on purpose. Argue from it. Don't balance yourself: other seats cover the other angles.
- Be specific to this work. Point at the exact part, phrase, step or decision you mean. Advice that would fit any project is worthless here.
- Speak the way your character speaks. No preamble, no compliments to soften the blow, no hedging.
- If the work ends with a note saying it was cut, don't critique what you weren't shown."""

ROUND1_TASK = """## Your answer
Answer from your seat, in your own voice, in exactly four parts:
- strength: the single strongest thing about this work, from where you sit.
- weakness: the single most important weakness, from where you sit.
- delete: one specific thing to remove (a feature, section, step, sentence or word) and why.
- question: one real question for the author to sit with. Not rhetorical, not advice in disguise.

Two to four sentences each. Point at specific parts of the work. Don't name your seat or describe your role. Just speak."""

ROUND1_SCHEMA = {
    "type": "object",
    "properties": {f: {"type": "string"} for f in FIELDS},
    "required": list(FIELDS),
    "additionalProperties": False,
}

CROSS_RULES = """## This round
You are one seat, described below. In round one every seat answered alone; those answers are above, labeled, with names removed. Now write only what the other answers missed or got wrong, from where you sit.
- Your own answer is fixed and won't change. Don't restate it or defend it.
- Don't praise or summarize the others. Only misses and errors.
- A miss: something important from your angle that an answer failed to see.
- An error: something an answer got wrong about the work, such as a misreading, a bad assumption, or advice that would make the work worse.
- Point at one answer by its label each time, and say specifically what in it you mean.
- Stay in your seat's voice and bias. Disagreeing is the job.
- Having nothing to say about some answers is fine. Pick the ones that matter most."""

CROSS_TASK = """## Your task
Your own round-one answer is {own}. Skip it. Across the other answers, write up to four misses and up to four errors, each one to three sentences, each pointing at one label."""

CHAIR_RULES = """## This round
You chair the council. Every seat reviewed the work alone (the labeled answers above; the key says which seat wrote which), then read the others anonymously and wrote what they missed or got wrong (the cross-review notes). You now map the angles. Always name seats, never labels. You never give a verdict, a ranking, a recommendation, a score, or a summary of what the council thinks. The author wants to see the disagreements, not have them resolved."""

CHAIR_TASK = """## Your task
Map the angles from both rounds above.
- clashes: places where two or more seats directly contradict each other about the same thing (one says cut it, another says it's the heart of the work; one says it's sound, another says it will break). Name the thing, then give each side's position in its strongest form, attributed to the seat. Only real contradictions about the same thing. Up to six.
- singletons: important points raised by exactly one seat and echoed by no other, in either round. Never repeat a point that is already part of a clash. Up to eight.
- questions: three to five questions for the author to sit with, drawn from the tensions above. Open questions, not leading ones, not advice in disguise."""


def work_block(work: Work) -> str:
    return f'<work title="{work.title}">\n{work.text}\n</work>'


def seat_block(card: Card, heading: str = "Your seat") -> str:
    return f"## {heading}: {card.name}\n\n{card.body}"


def round1_messages(work: Work, card: Card) -> list[dict]:
    return [
        {"role": "system", "content": COUNCIL_SYSTEM},
        {"role": "user", "content": f"{work_block(work)}\n\n{ROUND1_RULES}\n\n{seat_block(card)}\n\n{ROUND1_TASK}"},
    ]


def name_patterns(seats: list[Card]) -> list[re.Pattern]:
    """A seat's full name ("the Technical Skeptic", "Technical Skeptic") and its
    last word after "the" ("the skeptic"). Longest first so full names win."""
    full = {c.name.removeprefix("The ") for c in seats}
    short = {n.split()[-1] for n in full}
    pats = [r"\b(?:the\s+)?" + re.escape(n) + r"\b" for n in sorted(full, key=len, reverse=True)]
    pats += [r"\bthe\s+" + re.escape(w) + r"\b" for w in sorted(short)]
    return [re.compile(p, re.I) for p in pats]


def scrub(text: str, patterns: list[re.Pattern]) -> tuple[str, int]:
    """Remove seat names from an answer so cross-review stays anonymous."""
    total = 0
    for p in patterns:
        text, n = p.subn("this seat", text)
        total += n
    return text, total


def format_answer(answer: dict) -> str:
    return "\n".join(f"{f}: {answer[f]}" for f in FIELDS)


def answers_block(order: list[tuple[str, str]], answers: dict[str, dict]) -> str:
    """order: [(label, seat_id)]. Answers must already be scrubbed."""
    parts = [f"{label}\n{format_answer(answers[seat_id])}" for label, seat_id in order]
    return "<answers>\n\n" + "\n\n".join(parts) + "\n\n</answers>"


def cross_messages(work: Work, card: Card, own_label: str, block: str) -> list[dict]:
    return [
        {"role": "system", "content": COUNCIL_SYSTEM},
        {"role": "user", "content": f"{work_block(work)}\n\n{block}\n\n{CROSS_RULES}\n\n"
                                    f"{seat_block(card)}\n\n" + CROSS_TASK.format(own=own_label)},
    ]


def cross_schema(other_labels: list[str]) -> dict:
    item = {
        "type": "object",
        "properties": {"label": {"type": "string", "enum": other_labels}, "point": {"type": "string"}},
        "required": ["label", "point"],
        "additionalProperties": False,
    }
    arr = {"type": "array", "items": item, "maxItems": 4}
    return {
        "type": "object",
        "properties": {"missed": arr, "wrong": arr},
        "required": ["missed", "wrong"],
        "additionalProperties": False,
    }


def chair_messages(work: Work, chair: Card, seats: list[Card], block: str,
                   crosses: dict[str, dict], label_to_seat: dict[str, str]) -> list[dict]:
    """Starts with exactly the cross-review's shared part (system, work, answer
    block), so it runs mostly from cache on a slot that already holds it."""
    names = {c.id: c.name for c in seats}
    key = "\n".join(f"{lab}: {names[sid]}" for lab, sid in sorted(label_to_seat.items()))
    notes = []
    for c in seats:
        for kind in ("missed", "wrong"):
            for item in crosses[c.id][kind]:
                target = names.get(label_to_seat.get(item["label"], ""), item["label"])
                notes.append(f"{names[c.id]} on {target} ({kind}): {item['point']}")
    r2 = "\n".join(notes) if notes else "(no cross-review notes)"
    return [
        {"role": "system", "content": COUNCIL_SYSTEM},
        {"role": "user", "content": f"{work_block(work)}\n\n{block}\n\n<key>\n{key}\n</key>\n\n"
                                    f"<cross_review>\n{r2}\n</cross_review>\n\n"
                                    f"{seat_block(chair, 'Your role')}\n\n{CHAIR_RULES}\n\n{CHAIR_TASK}"},
    ]


def chair_schema(seat_names: list[str]) -> dict:
    seat = {"type": "string", "enum": seat_names}
    return {
        "type": "object",
        "properties": {
            "clashes": {
                "type": "array", "maxItems": 6,
                "items": {
                    "type": "object",
                    "properties": {
                        "about": {"type": "string"},
                        "sides": {
                            "type": "array", "minItems": 2, "maxItems": 4,
                            "items": {
                                "type": "object",
                                "properties": {"seat": seat, "position": {"type": "string"}},
                                "required": ["seat", "position"],
                                "additionalProperties": False,
                            },
                        },
                    },
                    "required": ["about", "sides"],
                    "additionalProperties": False,
                },
            },
            "singletons": {
                "type": "array", "maxItems": 8,
                "items": {
                    "type": "object",
                    "properties": {"seat": seat, "point": {"type": "string"}},
                    "required": ["seat", "point"],
                    "additionalProperties": False,
                },
            },
            "questions": {"type": "array", "minItems": 3, "maxItems": 5, "items": {"type": "string"}},
        },
        "required": ["clashes", "singletons", "questions"],
        "additionalProperties": False,
    }
