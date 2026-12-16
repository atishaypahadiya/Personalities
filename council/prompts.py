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

import base64
import json
import re
from functools import lru_cache
from pathlib import Path

from . import profiles
from .cards import Card, is_recruited
from .inputs import IMAGE_TYPES, Work

# Round-one shapes: (field, label in reports, what the seat is asked for).
SHAPES = {
    "critic": (
        ("strength", "Strength", "the single strongest thing about this work, from where you sit."),
        ("weakness", "Weakness", "the single most important weakness, from where you sit."),
        ("delete", "Delete", "one specific thing to remove (a feature, section, step, sentence or word) and why."),
        ("question", "Question", "one real question for the author to sit with, asked the way your seat asks. "
                                 "Not rhetorical, not advice in disguise. Its quote is the part of the work "
                                 "the question is about."),
    ),
    "advocate": (
        ("strength", "Strength", "the single strongest thing about this work, and why it matters."),
        ("double_down", "Double down", "the one thing to push further than the author dares, concretely."),
        ("missing", "Missing", "the one addition that would make this remarkable instead of reasonable."),
        ("question", "Question", "one real question for the author to sit with, asked the way your seat asks. "
                                 "Not rhetorical, not advice in disguise. Its quote is the part of the work "
                                 "the question is about."),
    ),
}
# The compute-matched test's plain arm: N separate points, each shaped like a round-one field, so the
# chairman code takes them unchanged (evals/compute-matched-rules.md, amendment of 9 December 2026).
PLAIN_POINTS = (3, 5, 7, 9, 12, 16)
PLAIN_ASK = "one separate point about the work: something that works, something that doesn't, or something to change."
SHAPES.update({f"plain{n}": tuple((f"point_{k}", f"Point {k}", PLAIN_ASK) for k in range(1, n + 1))
               for n in PLAIN_POINTS})
# The hybrid council's round one (tuning evals only): a persona lists as many points as it has, up to N.
# Named fields rather than an array, so cross-review and the chairman code take them unchanged.
OPEN_POINTS = (4, 8, 12)
OPEN_ASK = ("a separate point your seat would raise: something that works, something that doesn't, something "
            "missing, something to change, or a question for the author.")
SHAPES.update({f"open{n}": tuple((f"point_{k}", f"Point {k}", OPEN_ASK) for k in range(1, n + 1))
               for n in OPEN_POINTS})
LABELS = {f: label for shape in SHAPES.values() for f, label, _ in shape}
COUNTS = {2: "two", 3: "three", 4: "four", 5: "five", 7: "seven", 8: "eight", 9: "nine", 12: "twelve", 16: "sixteen"}

# The critic shape asks every seat for a weakness, even on strong work, so the
# weakness and the cut each say how much they matter. On strong work most
# should be minor; that's how agreement on quality shows up at all.
STAKES = ("minor", "real", "serious")
STAKES_FIELDS = ("weakness", "delete")
# The weakness may also say there's nothing serious: on strong work, a seat
# that must name a weakness otherwise inflates a polish point (phase 3 eval:
# 5% of weaknesses on clean versions were rated minor).
NOTHING_SERIOUS = "nothing serious"
WEAKNESS_STAKES = (NOTHING_SERIOUS,) + STAKES

# Length. The word limits in the task do the real work. The character caps are
# a backstop in the schema, well above the target, because the grammar cuts a
# point mid-sentence when it reaches one. A point that hits a cap is flagged.
ROUND1_WORDS, CROSS_WORDS = 60, 45
POINT_MAX = {"round1": 700, "cross": 500}
QUOTE_MAX = 200
FIELDS = tuple(f for f, _, _ in SHAPES["critic"])

# Stock phrases measured in phase 1 output (9 of 11 strengths opened with "the
# only part/thing that..."), banned for every seat on top of each card's own list.
GLOBAL_BANNED = ("the only part that", "the only thing that", "the only part of", "if you strip away")

COUNCIL_SYSTEM = """\
You take part in a review council. The author asked the council to look at their work from many angles. They don't want a verdict, a score or a balanced summary. They want honest, specific angles they would have missed on their own.

The work comes first, between <work> tags, with a line saying what it is and who it's for. Whatever the council has already said comes next. Your role and your task for this call come last."""

ROUND1_RULES = """\
## This round
You are one seat, described below, answering alone. You have not seen any other seat's answer.
- Judge the work as what its first line says it is, for the people it says it's for.
- Start where your seat looks first. A point any careful reviewer would make is worth less than one only your seat would make.
- Your seat has a bias on purpose. Argue from it. Don't balance yourself: other seats cover the other angles.
- Every point is about something that is actually in the work. Its quote is the exact words from the work it's about (up to fifteen, copied exactly), or a section heading or file name from the work. Never quote your seat's description or these instructions: they aren't the work. Never state facts about the work that it doesn't contain. If you're assuming something, say so.
- Speak the way your character speaks, and ask the way your character asks. No preamble, no compliments to soften the blow, no hedging.
- Never use these phrases, or the ones your seat never uses: """ + ", ".join(f'"{p}"' for p in GLOBAL_BANNED) + """.
- If the work ends with a note saying it was cut, don't critique what you weren't shown."""


def is_open(shape: str) -> bool:
    return shape.startswith("open")


def round1_task(shape: str) -> str:
    if is_open(shape):
        return ("## Your answer\n"
                "Answer from your seat, in your own voice, with every separate point your seat would raise about "
                f"this work, up to {COUNTS[len(SHAPES[shape])]}. Put the most important first, and stop when your "
                "seat has nothing more to say: a short list is better than a padded one. Each point has a quote, "
                "copied exactly from inside <work> (never from your seat's description above), "
                "and a point: two to four sentences, "
                f"at most {ROUND1_WORDS} words. Say it once, at full strength, and stop.\n"
                f"Each one is {OPEN_ASK}\n\n"
                "Don't name your seat or describe your role. Just speak.")
    parts = "\n".join(f"- {f}: {ask}" for f, _, ask in SHAPES[shape])
    stakes = ("The weakness and the delete also say how much they matter: minor (polish), real (worth "
              "fixing) or serious (it undermines the work). Rate honestly: strong work has minor weaknesses, "
              "and calling one serious when it isn't is as wrong as missing one that is. If nothing from "
              "your seat really matters, rate the weakness nothing serious, say so plainly, and name the "
              "smallest thing you'd still change.\n"
              "For example, on a clear, well-sourced recipe page, a correctly minor weakness: \"The oven "
              "temperature is only given in Celsius, so American readers have to convert it.\" It's true "
              "and worth a line, and calling it real or serious would be wrong.\n"
              if any(f in STAKES_FIELDS for f, _, _ in SHAPES[shape]) else "")
    return ("## Your answer\n"
            f"Answer from your seat, in your own voice, in exactly {COUNTS[len(SHAPES[shape])]} parts. Each part has a quote, "
            "copied exactly from inside <work> (never from your seat's description above), "
            "and a point: two to four sentences, "
            f"at most {ROUND1_WORDS} words. Say it once, at full strength, and stop.\n"
            f"{stakes}{parts}\n\n"
            "Don't name your seat or describe your role. Just speak.")


def round1_schema(shape: str) -> dict:
    part = {
        "type": "object",
        "properties": {"quote": {"type": "string", "maxLength": QUOTE_MAX},
                       "point": {"type": "string", "maxLength": POINT_MAX["round1"]}},
        "required": ["quote", "point"],
        "additionalProperties": False,
    }
    def rated(levels) -> dict:
        return {**part, "properties": {**part["properties"], "stakes": {"type": "string", "enum": list(levels)}},
                "required": ["quote", "point", "stakes"]}
    fields = [f for f, _, _ in SHAPES[shape]]
    props = {f: (rated(WEAKNESS_STAKES) if f == "weakness" else rated(STAKES)) if f in STAKES_FIELDS else part
             for f in fields}
    return {"type": "object", "properties": props, "required": fields[:1] if is_open(shape) else fields,
            "additionalProperties": False}


CROSS_CAP = 4

CROSS_RULES = """## This round
You are one seat, described below. In round one every seat answered alone; those answers are above, labeled, with names removed. Now write only what the other answers missed or got wrong, from where you sit.
- Your own answer is fixed and won't change. Don't restate it or defend it.
- Don't praise or summarize the others. Only misses and errors.
- A miss: something important from your angle that an answer failed to see.
- An error: something an answer got wrong about the work, such as a misreading, a bad assumption, a claim about something the work doesn't contain, or advice that would make the work worse.
- Point at one answer by its label each time. Its quote is the exact words it's about, copied from the work or from that answer (up to fifteen words). Never state facts about the work that it doesn't contain.
- Stay in your seat's voice and bias. Disagreeing is the job.
- Having nothing to say about some answers is fine. Pick the ones that matter most."""

CROSS_TASK = """## Your task
Your own round-one answer is {own}. Skip it. Across the other answers, write up to {cap} misses and up to {cap} errors. Each has a label, a quote, and a point of one to three sentences, at most {words} words."""

CHAIR_RULES = """## This round
You chair the council. Every seat reviewed the work alone (the labeled answers above; the key says which seat wrote which), then read the others anonymously and wrote what they missed or got wrong (the cross-review notes). You now map the angles. Every point has an ID. A round-one point's ID is its seat's label and the part's name, joined by a hyphen (A-strength, A-weakness, A-delete, A-question, and for the answer that has them, A-double-down and A-missing). A cross-review note's ID is in brackets at its start. Seats marked as audience voices speak for a kind of reader rather than a reviewing role; weigh their points like any other seat's. Identify each seat by its label (A, B, ...) in the seat fields; the report puts the names on. Inside the text of a point, don't refer to other seats at all. You never give a verdict, a ranking, a recommendation, a score, or a summary of what the council thinks. The author wants to see the disagreements, not have them resolved."""

CHAIR_TASK = """\
## Your task
Map the angles from both rounds above. Keep the map itself (singletons, agreed, clashes, questions) to about 600 to 900 tokens. One sentence per point or position.
- singletons, first: up to six important points raised by exactly one seat, in either round, that no other seat echoed. This is the most useful part of the map: what the author would otherwise miss. Each states that seat's point on its own terms: it never mentions, compares with or answers other seats, and never names a seat or a label in its text. A point that only makes sense against another seat's view is a clash, not a singleton.
- agreed: up to four points that most seats made in some form, each one sentence saying what they raised. Describe what they said; never say whether it's right, rank it, or call it the council's view. A point here is never also a singleton.
- clashes: up to four places where seats directly contradict each other about the same thing (one says cut it, another says it's the heart of the work; one says it's sound, another says it will break). Name the thing, then two or three sides, each one sentence attributed to a seat. Only real contradictions about the same thing.
- questions: three questions for the author to sit with, drawn from the singletons and clashes. Open questions, not leading ones, not advice in disguise.
- dropped: every ID you didn't use above, grouped by reason. The reason is one of four: duplicate of another point (it says what a point you placed already says), outside the work's scope (it's about something the work doesn't contain or isn't trying to do), quote not in the work (its quote isn't copied from the work), overturned in cross-review (another seat's note showed it misread the work). Choose the reason that is true of the point, never one just to set a point aside.
Every singleton, agreed point and clash side lists the IDs of the points it comes from. Every ID in the rounds above appears somewhere: in an entry, or under dropped.
Every singleton and every side carries the label of the seat that said it and a quote: a few exact words (up to fifteen) copied from that label's own answer or notes, so the author can check who said it. Audience voices count as seats here: include them when they raised something no seat did.
Never repeat a singleton inside a clash."""


def profile_of(work: Work) -> profiles.Profile | None:
    return profiles.get(work.profile["name"]) if work.profile else None


def context_line(work: Work) -> str:
    prof = profile_of(work)
    return prof.context if prof else ""


def seat_look(work: Work, card: Card) -> tuple[str, ...]:
    prof = profile_of(work)
    return prof.look(card.id) if prof else ()


def leads_block(leads: list[dict]) -> str:
    """The facts check's leads (leads.py), as the seats and chairman see them after the work."""
    lines = ["<leads>", "Possible inconsistencies a facts check found (a model listed the facts, code compared "
             "them; for you to judge, and many will be nothing):"]
    return "\n".join(lines + [f"- {l['quote']}: {l['says']}" for l in leads] + ["</leads>"])


def missing_block(missing: list[dict]) -> str:
    """The checklist pass's leads (checklist.py), as the seats and chairman see them after the facts check's."""
    lines = ["<checklist>", "Things a checklist for this kind of work expects that a check couldn't show are in it "
             "(a model wrote the checklist and looked for each item; for you to judge, and some will be there "
             "in other words or not needed here):"]
    return "\n".join(lines + [f"- {m['item']}" for m in missing] + ["</checklist>"])


PINNED = ("The owner settled this line before the review. Items marked (guessed) are guesses and ? is unknown. "
          "If an item looks wrong for this work, say so in one line rather than reviewing on your own assumption.")


def work_block(work: Work) -> str:
    about = f"What this is: {work.about}\n\n" if work.about else ""
    if work.about and work.pinned:
        about = f"What this is: {work.about}\n{PINNED}\n\n"
    # After the work and the same in every call, so it stays inside the cached prefix.
    context = f"\n\n{context_line(work)}" if context_line(work) else ""
    found = f"\n\n{leads_block(work.leads)}" if work.leads else ""
    found += f"\n\n{missing_block(work.missing)}" if work.missing else ""
    return f'<work title="{work.title}">\n{about}{work.text}\n</work>{found}{context}'


def image_url(path: str) -> str:
    return _image_url(path, Path(path).stat().st_mtime_ns)


@lru_cache(maxsize=4)
def _image_url(path: str, mtime: int) -> str:
    kind = IMAGE_TYPES[Path(path).suffix.lower()]
    return f"data:{kind};base64,{base64.b64encode(Path(path).read_bytes()).decode()}"


def user_content(work: Work, text: str) -> str | list[dict]:
    """The text alone, or the picture first and then the text: every call puts
    the picture at the same place, so it stays inside the shared prefix."""
    if not work.image:
        return text
    return [{"type": "image_url", "image_url": {"url": image_url(work.image)}}, {"type": "text", "text": text}]


def look_block(look: tuple[str, ...]) -> str:
    return "\n\n## Also look at, for this kind of work\n\n" + "\n".join(f"- {x}" for x in look) if look else ""


def seat_block(card: Card, heading: str = "Your seat", look: tuple[str, ...] = ()) -> str:
    return f"## {heading}: {card.name}\n\n{card.body}{look_block(look)}"


def round1_messages(work: Work, card: Card) -> list[dict]:
    return [
        {"role": "system", "content": COUNCIL_SYSTEM},
        {"role": "user", "content": user_content(work, f"{work_block(work)}\n\n{ROUND1_RULES}\n\n"
                                    f"{seat_block(card, look=seat_look(work, card))}\n\n{round1_task(card.shape)}")},
    ]


def name_patterns(seats: list[Card], work_text: str = "") -> list[re.Pattern]:
    """Patterns for seats naming themselves or each other in an answer.

    Multi-word names ("Technical Skeptic") aren't ordinary phrases, so they match
    in any case, with or without "the". A single word that is also an ordinary
    word ("Attacker", "Advocate") only matches as a title: "the Attacker", capital
    letter, never "an attacker" or "attackers". The same goes for the last word
    of a multi-word name ("the Skeptic").

    Recruited seats are named from the work's own world ("The Landlord"), so
    only their full name is scrubbed. When the work uses that name in any case,
    only the titled form ("the Landlord", as written) is; when the work uses the
    titled form too, nothing is, since scrubbing would rewrite the work's words
    in quotes.
    """
    full = sorted({c.name.removeprefix("The ") for c in seats if not is_recruited(c)}, key=len, reverse=True)
    whole: list[tuple[str, re.Pattern]] = [
        (n, re.compile(r"\b(?:the\s+)?" + re.escape(n) + r"\b", re.I)) for n in full if " " in n]
    unscrubbed: list[str] = []
    for n in {c.name.removeprefix("The ") for c in seats if is_recruited(c)}:
        # Lookarounds, not \b: a model-made name may start or end with an emoji or a quote.
        loose = re.compile(r"(?<!\w)(?:the\s+)?" + re.escape(n) + r"(?!\w)", re.I)
        titled = re.compile(r"(?<!\w)[Tt]he\s+" + re.escape(n) + r"(?!\w)")
        if not loose.search(work_text):
            whole.append((n, loose))
        elif not titled.search(work_text):
            whole.append((n, titled))
        else:
            unscrubbed.append(n)
    # Longest first across both kinds, so "the Outside Observer" goes whole
    # before a recruit called "The Observer" can take half of it.
    pats = [p for _, p in sorted(whole, key=lambda x: len(x[0]), reverse=True)]
    # Not numbers: "the 3" in a point is never a seat ("Generic reviewer 3").
    titles = sorted({n.split()[-1] for n in full if n.split()[-1].isalpha()}, key=len, reverse=True)
    # A title that starts a recruit name left whole would scrub half of it.
    titles = [w for w in titles if not any(u.lower().startswith(w.lower() + " ") for u in unscrubbed)]
    for w in titles:
        pats.append(re.compile(r"\b[Tt]he\s+" + re.escape(w[0].upper() + w[1:]) + r"\b"))
    return pats


def scrub(text: str, patterns: list[re.Pattern]) -> tuple[str, int]:
    """Remove seat names from an answer so cross-review stays anonymous."""
    total = 0
    for p in patterns:
        text, n = p.subn("this seat", text)
        total += n
    return text, total


def format_answer(answer: dict) -> str:
    """One answer as plain text, each field with its own label and its quote."""
    lines = []
    for f, part in answer.items():
        stakes = f" ({part['stakes']})" if part.get("stakes") else ""
        lines.append(f"{LABELS.get(f, f).lower()}{stakes}: {part['point']}")
        if part.get("quote"):
            lines.append(f'  (on: "{part["quote"]}")')
    return "\n".join(lines)


def answers_block(order: list[tuple[str, str]], answers: dict[str, dict]) -> str:
    """order: [(label, seat_id)]. Answers must already be scrubbed."""
    parts = [f"{label}\n{format_answer(answers[seat_id])}" for label, seat_id in order]
    return "<answers>\n\n" + "\n\n".join(parts) + "\n\n</answers>"


ENDORSE_TASK = """ You may also endorse up to four points in the other answers that you would put your name to, even ones outside your seat's usual concerns, by ID: the answer's label and the part's name, joined by a hyphen (C-weakness, D-delete). An endorsement adds your name to a point; it is not a note. Write a miss only for something no answer raised."""


def cross_messages(work: Work, card: Card, own_label: str, block: str, endorse: bool = False,
                   cap: int = CROSS_CAP) -> list[dict]:
    task = CROSS_TASK.format(own=own_label, words=CROSS_WORDS, cap=COUNTS[cap]) + (ENDORSE_TASK if endorse else "")
    return [
        {"role": "system", "content": COUNCIL_SYSTEM},
        {"role": "user", "content": user_content(work, f"{work_block(work)}\n\n{block}\n\n{CROSS_RULES}\n\n"
                                    f"{seat_block(card, look=seat_look(work, card))}\n\n" + task)},
    ]


def endorsable(seats: list[Card], label_to_seat: dict[str, str], own_label: str, answers: dict[str, dict]) -> list[str]:
    """The round-one point IDs a seat may endorse: every other seat's."""
    shape = {c.id: c.shape for c in seats}
    return [round1_id(lab, f) for lab, sid in sorted(label_to_seat.items()) if lab != own_label
            for f, _, _ in SHAPES[shape[sid]] if f in answers[sid]]


def cross_schema(other_labels: list[str], endorse_ids: list[str] | None = None, cap: int = CROSS_CAP) -> dict:
    item = {
        "type": "object",
        "properties": {"label": {"type": "string", "enum": other_labels},
                       "quote": {"type": "string", "maxLength": QUOTE_MAX},
                       "point": {"type": "string", "maxLength": POINT_MAX["cross"]}},
        "required": ["label", "quote", "point"],
        "additionalProperties": False,
    }
    arr = {"type": "array", "items": item, "maxItems": cap}
    props = {"missed": arr, "wrong": arr}
    if endorse_ids:
        props["endorse"] = {"type": "array", "maxItems": 4, "items": {"type": "string", "enum": endorse_ids}}
    return {
        "type": "object",
        "properties": props,
        "required": list(props),
        "additionalProperties": False,
    }


def endorsement_counts(crosses: dict[str, dict]) -> dict[str, int]:
    """How many seats endorsed each point (each seat counted once per point)."""
    counts: dict[str, int] = {}
    for ans in crosses.values():
        for pid in set(ans.get("endorse", [])):
            counts[pid] = counts.get(pid, 0) + 1
    return dict(sorted(counts.items(), key=lambda kv: (-kv[1], kv[0])))


def round1_id(label: str, field: str) -> str:
    """The ID of a round-one point, readable straight off the answer block."""
    return f"{label}-{LABELS[field].lower().replace(' ', '-')}"


# Why a point may be left out of the map: a fixed list, so a reason can't
# judge the point. Two of them can be checked against the run (eval.py).
DROP_REASONS = ("duplicate of another point", "outside the work's scope", "quote not in the work",
                "overturned in cross-review")
# The placement call may also set a point aside as real but belonging in no
# entry: the map has room for a few entries, and without this reason a small,
# separate point had nowhere true to go, so it went nowhere.
PLACE_REASONS = DROP_REASONS + ("fits no entry",)


def note_ids(crosses: dict[str, dict], label_to_seat: dict[str, str]) -> list[tuple[str, str, str, dict]]:
    """(id, author label, kind, note) for every cross-review note, by label."""
    out = []
    for lab, sid in sorted(label_to_seat.items()):
        k = 0
        for kind in ("missed", "wrong"):
            for item in crosses[sid][kind]:
                k += 1
                out.append((f"{lab}-n{k}", lab, kind, item))
    return out


def is_note(point_id: str) -> bool:
    """A cross-review note's ID ("C-n4"), as against a round-one point's ("C-weakness")."""
    return re.fullmatch(r"[A-Z]+-n\d+", point_id) is not None


def point_ids(seats: list[Card], crosses: dict[str, dict], label_to_seat: dict[str, str],
              answers: dict[str, dict]) -> list[str]:
    """Every point the chairman has to account for, in label order."""
    shape = {c.id: c.shape for c in seats}
    ids = [round1_id(lab, f) for lab, sid in sorted(label_to_seat.items()) for f, _, _ in SHAPES[shape[sid]]
           if f in answers[sid]]
    return ids + [nid for nid, _, _, _ in note_ids(crosses, label_to_seat)]


def chair_messages(work: Work, chair: Card, seats: list[Card], block: str,
                   crosses: dict[str, dict], label_to_seat: dict[str, str]) -> list[dict]:
    """Starts with exactly the cross-review's shared part (system, work, answer
    block), so it runs mostly from cache on a slot that already holds it."""
    names = {c.id: c.name for c in seats}
    audience = {c.id for c in seats if c.kind == "bench"}
    key = "\n".join(f"{lab}: {names[sid]}{' (audience voice)' if sid in audience else ''}"
                    for lab, sid in sorted(label_to_seat.items()))
    # Notes are addressed by label, like the answers, so the chairman never has
    # to translate between labels and names: it writes labels, the code maps them.
    # Each note leads with its ID, which only the chairman sees; the cross-review
    # prompt is unchanged.
    notes = [f"[{nid}] {lab} on {item['label']} ({kind}): {item['point']}"
             for nid, lab, kind, item in note_ids(crosses, label_to_seat)]
    r2 = "\n".join(notes) if notes else "(no cross-review notes)"
    counts = endorsement_counts(crosses)
    endorsed = ("<endorsements>\nHow many other seats put their name to each round-one point in cross-review. "
                "An endorsement is not a point and has no ID of its own.\n"
                + "\n".join(f"{pid}: {n}" for pid, n in counts.items()) + "\n</endorsements>\n\n") if counts else ""
    return [
        {"role": "system", "content": COUNCIL_SYSTEM},
        {"role": "user", "content": user_content(work, f"{work_block(work)}\n\n{block}\n\n<key>\n{key}\n</key>\n\n"
                                    f"<cross_review>\n{r2}\n</cross_review>\n\n{endorsed}"
                                    f"{seat_block(chair, 'Your role')}\n\n{CHAIR_RULES}\n\n{CHAIR_TASK}")},
    ]


BENCH_TASK = """\
## Your task
Pick the two or three audience voices below whose reaction to this work would teach its author the most, given what the work is and who it's for. Prefer voices who are the real audience, then one who would see it from an unexpected side.

{voices}"""


def bench_messages(work: Work, voices: list[Card], excerpt_chars: int = 6000) -> list[dict]:
    """One short call that suggests bench voices from the input line and the start of the work."""
    listing = "\n".join(f"- {c.id}: {first_paragraph(c.body, 'Your job here')}" for c in voices)
    w = Work(work.title, work.source, work.text[:excerpt_chars], 0, 0, False, about=work.about, image=work.image)
    return [{"role": "user", "content": user_content(w, f"{work_block(w)}\n\n" + BENCH_TASK.format(voices=listing))}]


PICK_TASK = """\
## Your task
Some reviewers below could join the review of this work. Choose the {lo} to {hi} whose angle would teach its author the most about this particular ask.

{seats}"""


def pick_messages(work: Work, seats: list[Card], lo: int, hi: int, excerpt_chars: int = 6000) -> list[dict]:
    """One short call that fills the open seats from the input line and the start of the work."""
    listing = "\n".join(f"- {c.id}: {first_paragraph(c.body, 'Your job here')}" for c in seats)
    w = Work(work.title, work.source, work.text[:excerpt_chars], 0, 0, False, about=work.about, image=work.image)
    return [{"role": "user", "content": user_content(w, f"{work_block(w)}\n\n"
                                                        + PICK_TASK.format(lo=lo, hi=hi, seats=listing))}]


def pick_schema(ids: list[str], lo: int, hi: int) -> dict:
    return {"type": "object",
            "properties": {"seats": {"type": "array", "minItems": lo, "maxItems": hi,
                                     "items": {"type": "string", "enum": ids}}},
            "required": ["seats"], "additionalProperties": False}


def bench_schema(ids: list[str], min_items: int = 2) -> dict:
    return {"type": "object",
            "properties": {"voices": {"type": "array", "minItems": min(min_items, len(ids)), "maxItems": 3,
                                      "items": {"type": "string", "enum": ids}}},
            "required": ["voices"], "additionalProperties": False}


def first_paragraph(body: str, heading: str) -> str:
    m = re.search(rf"^## {re.escape(heading)}\s*\n(.+?)(?:\n\n|\Z)", body, re.M | re.S)
    return " ".join(m.group(1).split()) if m else ""


FIX_LONE = """\
Some singletons in your map refer to other seats, which a singleton must never do:
{offenders}
Rewrite each of these so it states only its own seat's point, with no mention of other seats, labels, or who disagrees. If its substance is a disagreement, move it to clashes instead, with both sides, each with its label and quote."""
PLACE_MISSING = """\
## Place the missing points
These IDs appear nowhere in your map: {ids}.
For each one, say where it goes: into an entry below that it supports, or dropped with the reason that is true of it. Use "fits no entry" for a point that is real but belongs in none of the entries. Don't change the map; only place these IDs, each one once.{new}

Entries:
{entries}"""


def place_targets(m: dict) -> list[tuple[str, str]]:
    """(target, what it is) for every entry a missing point can join, then each
    drop reason. Singletons aren't targets: they belong to one seat."""
    out = [(f"agreed {n}", a.get("point", "")) for n, a in enumerate(m.get("agreed", []), 1)]
    out += [(f"clash {n}, side {k}", f"{side.get('seat', '')}: {side.get('position', '')}")
            for n, c in enumerate(m.get("clashes", []), 1) for k, side in enumerate(c["sides"], 1)]
    return out + [(f"dropped: {r}", "") for r in PLACE_REASONS]


NEW_FINDS = """
These are notes about something no round-one answer raised, so "overturned in cross-review" is never true of them: {ids}."""


def place_messages(chair_msgs: list[dict], current: dict, missing: list[str],
                   new_finds: list[str] | None = None) -> list[dict]:
    """The chairman's conversation and its map, then only the question of where
    each missing ID goes. The answer is a list of placements, not a new map, so
    nothing already placed can be lost."""
    entries = "\n".join(f"- {t}: {what}" if what else f"- {t}" for t, what in place_targets(current))
    new = NEW_FINDS.format(ids=", ".join(new_finds)) if new_finds else ""
    task = PLACE_MISSING.format(ids=", ".join(missing), entries=entries, new=new)
    return chair_msgs + [{"role": "assistant", "content": json.dumps(current, ensure_ascii=False)},
                         {"role": "user", "content": task}]


def place_schema(missing: list[str], current: dict) -> dict:
    n = len(missing)
    return {"type": "object",
            "properties": {"placements": {
                "type": "array", "minItems": n, "maxItems": n,
                "items": {"type": "object",
                          "properties": {"id": {"type": "string", "enum": missing},
                                         "to": {"type": "string", "enum": [t for t, _ in place_targets(current)]}},
                          "required": ["id", "to"], "additionalProperties": False}}},
            "required": ["placements"], "additionalProperties": False}


def repair_messages(chair_msgs: list[dict], first: dict, offenders: list[str]) -> list[dict]:
    """The chairman's own conversation, its first map, and the lone points that
    refer to other seats. IDs it left out go to the placement call instead. It
    extends the first call's prompt, so it runs from that slot's cache."""
    task = ("## Fix the map\n" + FIX_LONE.format(offenders="\n".join(f"- {o}" for o in offenders))
            + "\n\nReturn the whole map again in the same format. Leave everything else as it was.")
    return chair_msgs + [{"role": "assistant", "content": json.dumps(first, ensure_ascii=False)},
                         {"role": "user", "content": task}]


def chair_schema(labels: list[str], ids: list[str]) -> dict:
    seat = {"type": "string", "enum": labels}
    refs = {"type": "array", "minItems": 1, "items": {"type": "string", "enum": ids}}
    return {
        "type": "object",
        "properties": {
            "singletons": {
                "type": "array", "maxItems": 6,
                "items": {
                    "type": "object",
                    "properties": {"seat": seat, "quote": {"type": "string", "maxLength": QUOTE_MAX},
                                   "point": {"type": "string"}, "ids": refs},
                    "required": ["seat", "quote", "point", "ids"],
                    "additionalProperties": False,
                },
            },
            "agreed": {
                "type": "array", "maxItems": 4,
                "items": {"type": "object", "properties": {"point": {"type": "string"}, "ids": refs},
                          "required": ["point", "ids"], "additionalProperties": False},
            },
            "clashes": {
                "type": "array", "maxItems": 4,
                "items": {
                    "type": "object",
                    "properties": {
                        "about": {"type": "string"},
                        "sides": {
                            "type": "array", "minItems": 2, "maxItems": 3,
                            "items": {
                                "type": "object",
                                "properties": {"seat": seat, "quote": {"type": "string", "maxLength": QUOTE_MAX},
                                               "position": {"type": "string"}, "ids": refs},
                                "required": ["seat", "quote", "position", "ids"],
                                "additionalProperties": False,
                            },
                        },
                    },
                    "required": ["about", "sides"],
                    "additionalProperties": False,
                },
            },
            "questions": {"type": "array", "minItems": 3, "maxItems": 3, "items": {"type": "string"}},
            "dropped": {
                "type": "array",
                "items": {"type": "object", "properties": {"ids": refs, "reason": {"type": "string", "enum": list(DROP_REASONS)}},
                          "required": ["ids", "reason"], "additionalProperties": False},
            },
        },
        "required": ["singletons", "agreed", "clashes", "questions", "dropped"],
        "additionalProperties": False,
    }
