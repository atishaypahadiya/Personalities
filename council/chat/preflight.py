"""The context pre-flight: seven slots filled from the work, the chat and past answers, then one line to correct."""
from __future__ import annotations

import re
from datetime import date, datetime

from ..llm import Server

SLOTS = ("for_whom", "stage", "want", "goal", "constraints", "place", "scale")
LABELS = {"for_whom": "For", "stage": "Stage", "want": "Want", "goal": "Goal", "constraints": "Constraints",
          "place": "Place", "scale": "Scale"}
STAGES = ["napkin", "draft", "ready", "live"]
WANTS = ["critique", "deciding", "a stress test", "encouragement"]
QUESTIONS = {"want": "What do you want from the panel?", "stage": "How far along is it?",
             "for_whom": "Who is it for?", "scale": "How big is it meant to get?",
             "place": "Where will it be used?"}
# The gate is fixed rules, not the model's judgment: small models judge ambiguity poorly (CLAMBER 2024).
ASK_ORDER = ("want", "stage", "for_whom", "scale", "place")
MAX_QUESTIONS = 3
PRODUCTS = ("product", "service")
KINDS = ["product", "service", "writing", "plan", "decision", "code", "design", "other"]
# Not remembered: the question belongs to one message, not to the project.
# A guess on these changes the review enough to be asked once per project, even when the model was confident.
ASK_GUESSED = ("want", "stage", "for_whom")
STALE_DAYS = 90
WORK_CHARS = 12_000
CHAT_CHARS = 6_000
VALUE_WORDS = 14
FILL_TOKENS = 1200

def _slot_schema(options: tuple[int, int]) -> dict:
    return {"type": "object", "additionalProperties": False,
            "properties": {"value": {"type": "string"},
                           "basis": {"type": "string", "enum": ["stated_in_work", "stated_in_chat", "guessed", "unsure"]},
                           "quote": {"type": "string"},
                           "options": {"type": "array", "minItems": options[0], "maxItems": options[1],
                                       "items": {"type": "string"}}},
            "required": ["value", "basis", "quote", "options"]}


# Stage and want ask from fixed lists; the others are asked with the model's two or three likely answers.
OFFERED = ("for_whom", "place", "scale")
SCHEMA = {"type": "object", "additionalProperties": False,
          "properties": {"kind": {"type": "string", "enum": KINDS}, "owners_own": {"type": "boolean"},
                         **{s: _slot_schema((2, 3) if s in OFFERED else (0, 0)) for s in SLOTS}},
          "required": ["kind", "owners_own", *SLOTS]}

PROMPT = f"""Before a panel of reviewers reads someone's work, fill in what the work is for, so no reviewer has to guess.

For each slot give a short value (at most {VALUE_WORDS} words) and its basis:
- stated_in_work: the work says it; quote the exact words (up to fifteen) in quote.
- stated_in_chat: the owner's chat messages say it; quote their exact words.
- guessed: a likely reading the text supports but doesn't state; quote is empty.
- unsure: you can't tell; give your best guess as the value, or leave it empty.

Slots:
- for_whom: who the work is for (its readers, users or audience).
- stage: one of {", ".join(STAGES)}.
- want: what the owner wants the panel to answer, in the owner's own words from their message. If they only ask for feedback, say "critique".
- goal: what the work is trying to achieve.
- constraints: limits the owner named (time, money, tools, rules).
- place: where it will be used or sold.
- scale: how many people or how much it is meant to reach.

options: for for_whom, place and scale, two or three likely answers the owner could pick; otherwise empty.
kind: what sort of work this is. owners_own: true if the work is only for the owner themself.
Never invent a quote. A value the text doesn't support is unsure."""


def _norm(s: str) -> str:
    return " ".join(re.sub(r"[^\w\s]", " ", s.lower()).split())


def same(a: str, b: str) -> bool:
    """Equal once case and punctuation are set aside."""
    return _norm(a) == _norm(b)


STOP = set("""that this with from have they their there these those what when where which while will would
could should about into your yours just than then them were been also only some more most very each such
like over onto upon does doing being because before after other every much many make made
plan work thing user page part time need using used good""".split())


def _content(text: str) -> list[str]:
    """Words of four letters or more that carry meaning, plurals folded, so "meetings" meets "meeting"."""
    words = re.findall(r"[a-z]{4,}", text.lower())
    return [w[:-1] if w.endswith("s") and not w.endswith("ss") else w for w in words if w not in STOP]


def sentences(text: str) -> list[str]:
    """Sentences with hard-wrapped lines joined; blank lines, bullets and headings still end one."""
    blocks = re.split(r"\n\s*\n|\n(?=\s*(?:[-*#>]|\d+[.)])\s)", text)
    return [s for b in blocks for s in re.split(r"(?<=[.!?])\s+", " ".join(b.split())) if s]


def sentence_for(value: str, text: str) -> str:
    """The input's sentence holding most of value's content words, else "": a reworded part still counts as quoted."""
    want = set(_content(value))
    best, score = "", 0
    for s in sentences(text):
        if _found(value, s):
            return s
        hits = len(want & set(_content(s)))
        # One content word proves little ("live" is in "we live in town"), so it needs the exact phrase.
        if len(want) >= 2 and hits * 2 > len(want) and hits > score:
            best, score = s, hits
    return best


def clause_for(value: str, quote: str) -> str:
    """The clause of a quoted sentence that says the value, so a long sentence isn't cut off mid-thought."""
    if len(quote.split()) <= VALUE_WORDS:
        return quote
    want = set(_content(value))
    parts = [c.strip() for c in re.split(r"[,;:]|\s[-\u2013\u2014]\s", quote) if c.strip()]
    return max(parts, key=lambda c: len(want & set(_content(c))), default=quote)


def _found(quote: str, text: str) -> bool:
    """Two words or more, matched on word boundaries, so "art" never counts as found in "start"."""
    q = _norm(quote)
    return len(q.split()) >= 2 and f" {q} " in f" {_norm(text)} "


def messages(work_text: str, chat_lines: list[str]) -> list[dict]:
    chat = "\n".join(f"- {l}" for l in chat_lines)[-CHAT_CHARS:]
    user = f"<work>\n{work_text[:WORK_CHARS]}\n</work>\n\n<chat>\n{chat or '(nothing else)'}\n</chat>"
    return [{"role": "system", "content": PROMPT}, {"role": "user", "content": user}]


async def ask_model(server: Server, work_text: str, chat_lines: list[str]) -> dict:
    out = await server.chat(messages(work_text, chat_lines), schema=SCHEMA, temperature=0.2, seed=1,
                            max_tokens=FILL_TOKENS)
    return out["content"]


def _short(value: str) -> str:
    words = " ".join(str(value).split()).split(" ")
    return " ".join(words[:VALUE_WORDS]).strip(" .")


def _day(iso: str) -> str:
    try:
        d = datetime.fromisoformat(iso).date()
    except (TypeError, ValueError):
        return ""
    return f"{d.day} {d.strftime('%b')}"


def stale(iso: str, today: date | None = None) -> bool:
    try:
        d = datetime.fromisoformat(iso).date()
    except (TypeError, ValueError):
        return True
    return ((today or date.today()) - d).days > STALE_DAYS


def merge(model: dict, work_text: str, chat_lines: list[str], source: str, remembered: dict,
          today: date | None = None) -> dict:
    """Each slot from its best source; a past answer the work now contradicts shows beside it and is asked."""
    chat = "\n".join(chat_lines)
    slots = {}
    for name in SLOTS:
        m = model.get(name) or {}
        value, basis, quote = _short(m.get("value", "")), m.get("basis", "unsure"), m.get("quote", "")
        # A quote is kept only as the input's own sentence, so the line never cites words nobody wrote; a value
        # the input supports is quoted whatever the model labelled it, since the model rewords and under-claims.
        claimed = basis in ("stated_in_work", "stated_in_chat")
        if claimed and _found(quote, work_text if basis == "stated_in_work" else chat):
            pass
        elif claimed or basis == "guessed":
            basis = "guessed"
            for where, text in (("stated_in_work", work_text), ("stated_in_chat", chat)):
                hit = next((s for s in (sentence_for(quote, text), sentence_for(value, text)) if s), "")
                if hit:
                    basis, quote = where, hit
                    break
        # Want is the panel's question, so only the owner's own words count; a guess at it is asked.
        if name == "want" and basis not in ("stated_in_work", "stated_in_chat"):
            basis = "unsure"
        elif name == "want":
            # The quote is checked against the input but a value could still be paraphrased, so the quote is the Want.
            value = _short(clause_for(value, quote))
        # A guessed limit would have every seat review against a rule the owner never set.
        if name == "constraints" and basis not in ("stated_in_work", "stated_in_chat"):
            value, basis = "", "none"
        if name == "stage" and value.lower() not in STAGES:
            # Not one of the four, so not even a guess the owner could take.
            value, basis = "", "unsure"
        stated = value and basis in ("stated_in_work", "stated_in_chat")
        # Each review asks its own question: a Want the owner just wrote beats one they gave last time.
        mem = None if name == "want" and stated else remembered.get(name)
        said = source if basis == "stated_in_work" else "this chat"
        old = mem and mem.get("value") and stale(mem.get("at", ""), today)
        if old and stated and _norm(mem["value"]) == _norm(value):
            # An old answer the work still states needs no asking.
            mem = None
        settled = mem and _norm(mem.get("over", "")) == _norm(value)
        if mem and mem.get("value") and stated and _norm(mem["value"]) != _norm(value) and not settled:
            # The work moved on from what the owner told us: neither wins quietly, so both show and it asks once.
            slot = {"value": value, "basis": "conflict", "source": said, "quote": quote, "was": mem["value"],
                    "was_source": f"you, {_day(mem.get('at', ''))}"}
        elif mem and mem.get("value"):
            if stale(mem.get("at", ""), today):
                slot = {"value": "", "basis": "unknown", "guess": mem["value"], "remembered": True,
                        "source": f"you, {_day(mem.get('at', ''))} · still true?"}
            else:
                slot = {"value": mem["value"], "basis": "you", "source": f"you, {_day(mem.get('at', ''))}"}
        elif value and basis == "stated_in_work":
            slot = {"value": value, "basis": "stated", "source": source, "quote": quote}
        elif value and basis == "stated_in_chat":
            slot = {"value": value, "basis": "stated", "source": "this chat", "quote": quote}
        elif value and basis == "guessed":
            slot = {"value": value, "basis": "guessed", "source": "guessed"}
        elif basis == "none":
            slot = {"value": "", "basis": "none"}
        else:
            slot = {"value": "", "basis": "unknown", **({"guess": value} if value else {})}
        opts = [_short(o) for o in m.get("options", []) if str(o).strip()][:3]
        if opts:
            slot["options"] = opts
        slots[name] = slot
    kind = model.get("kind") if model.get("kind") in KINDS else "other"
    return {"slots": slots, "kind": kind, "own": bool(model.get("owners_own"))}


def matters(name: str, ctx: dict) -> bool:
    if name in ("want", "stage"):
        return True
    if name == "for_whom":
        return not ctx.get("own")
    if name in ("scale", "place"):
        return ctx.get("kind") in PRODUCTS
    return False


def questions(ctx: dict) -> list[dict]:
    """At most three: disagreements with a past answer first, then unknown or unanswered slots the rules pick."""
    out = []
    for name in SLOTS:
        s = ctx["slots"][name]
        if s["basis"] == "conflict" and len(out) < MAX_QUESTIONS:
            out.append({"slot": name, "ask": f"Your work says {s['value']}; you said {s['was']} "
                                             f"({s['was_source']}). Which is it now?",
                        "options": [s["value"], s["was"]], "guess": "", "conflict": True})
    for name in ASK_ORDER:
        if len(out) == MAX_QUESTIONS:
            break
        slot = ctx["slots"][name]
        guessed = slot["basis"] == "guessed" and name in ASK_GUESSED
        if not (slot["basis"] == "unknown" or guessed) or not matters(name, ctx):
            continue
        options = {"want": WANTS, "stage": STAGES}.get(name) or slot.get("options", [])
        guess = slot["value"] if guessed else slot.get("guess", "")
        out.append({"slot": name, "ask": QUESTIONS[name], "options": options[:4], "guess": guess,
                    **({"still": True} if slot.get("remembered") else {})})
    return out


def shown(ctx: dict) -> list[str]:
    """Slots on the line: every one with a value, and the unknown ones that would change the review."""
    return [n for n in SLOTS if ctx["slots"][n]["value"] or ctx["slots"][n]["basis"] == "none" or matters(n, ctx)]


def parts(ctx: dict) -> list[dict]:
    """The line as the page shows it: each slot's text and where it came from."""
    out = []
    for name in shown(ctx):
        s = ctx["slots"][name]
        value = s["value"] or ("none stated" if s["basis"] == "none" else f"{s['guess']}?" if s.get("remembered") else "?")
        text = f"For {value}" if name == "for_whom" and s["value"] else f"{LABELS[name]}: {value}"
        out.append({"slot": name, "text": text, "source": s.get("source", ""), "basis": s["basis"],
                    **({"was": s["was"], "was_source": s["was_source"]} if s["basis"] == "conflict" else {})})
    return out


def seat_line(ctx: dict) -> str:
    """The line every seat gets: guesses marked, unknowns as ?, sources left out."""
    out = []
    for p in parts(ctx):
        mark = (" (guessed)" if p["basis"] == "guessed"
                else f" (the owner earlier said {p['was']})" if p["basis"] == "conflict" else "")
        out.append(p["text"] + mark)
    return " · ".join(out)


def set_slot(ctx: dict, name: str, value: str, today: date | None = None) -> dict:
    """The owner's correction or answer: theirs from now on, and dated for the project's memory."""
    value = _short(value)
    slots = dict(ctx["slots"])
    if value:
        d = today or date.today()
        slots[name] = {"value": value, "basis": "you", "source": f"you, {d.day} {d.strftime('%b')}"}
    else:
        slots[name] = {"value": "", "basis": "unknown"}
    return {**ctx, "slots": slots}


def want(ctx: dict) -> str:
    return ctx["slots"]["want"]["value"]


def title(ctx: dict) -> str:
    """The pinned title: the owner's question, unless Want is only a kind of review, which names nothing."""
    w = want(ctx)
    return "" if w.lower() in WANTS else w
