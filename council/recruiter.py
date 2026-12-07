"""The recruiter: a 6 to 8 seat panel for any input, from four default-in core seats
and people with a real stake, each written from one template (recruiter/)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
import unicodedata
from typing import Awaitable, Callable

from . import embed, leads
from .cards import ROOT, SECTIONS, TOKEN_RANGE, Card, CardError, estimate_tokens, parse_card
from .inputs import ASK_KINDS, Work
from .llm import CallError
from .prompts import first_paragraph, user_content, work_block

FILES = ROOT / "recruiter"
CORE = ("auditor", "first-principles", "advocate", "outsider")
ALWAYS = "advocate"
MIN_TOTAL, MAX_TOTAL = 6, 8
MIN_RECRUITED = 2
# Room for every core seat beside the recruits: with up to seven recruits the
# model dropped core seats to fit them (2026-12-04, two of ten panels kept only the advocate).
MAX_RECRUITED = MAX_TOTAL - len(CORE)
# Drops the full recruit list can still make up to a panel's minimum.
MAX_DROPPED = len(CORE) - (MIN_TOTAL - MAX_RECRUITED)
REASON_CHARS = 200
# The auditor sits whenever the facts table finds this many facts in the work: the model dropped it
# from documents full of figures with reasons that denied them, however the prompt was worded
# (2026-12-05). Below it, the model may drop the auditor with a reason like any core seat.
AUDITOR = "auditor"
AUDITOR_FACTS = 5
# Seats that sit for any input with a file. The model dropped the outsider from 58% of pages, and from
# 64 of 133 panels overall, mostly with a verdict on the work given before any review (2026-12-07):
# judging whether the work lands is the outsider's job, not the recruiter's.
FILE_SEATS = ("outsider", "first-principles")
# Only near-identical recruits: rewordings of one stake embed at 0.97-0.98, and no recruit pair on the
# 133 prompt9 panels reached 0.84. A lower bar didn't track judged duplicates (2026-12-07: AUC 0.62-0.66,
# and two judge runs agreed on 11 of 28 flagged panels), so redundancy is measured on seats' points instead.
DUPLICATE_COSINE = 0.92
FACTS_TOKENS = 6000  # the review's leads stage allows the same
RECRUIT_TEMPERATURE = 0.8  # about the core seats' mean (0.6-1.0)
LEANS = ("for", "against", "mixed")
DOWNSIDE_CHARS = 240
FILE_NAMES = ("propose", "write", "template", "refused", "rename", "shorten", "replace")
PROPOSE_TOKENS, WRITE_TOKENS, RENAME_TOKENS, SHORTEN_TOKENS = 1200, 2400, 60, 2400
WORDS_TARGET, WORDS_MAX = 400, 550  # the write prompt's target; at ~1.5 tokens a word, inside TOKEN_RANGE["seat"]
FIRST_PERSON = {"i", "i'm", "i've", "i'd", "i'll", "my", "me"}
PROPOSE_TEMPERATURES = (0.7, 0.9)
# The core seats have to keep working whatever the recruiter does, so it may
# only leave them out: it never rewrites them.

Call = Callable[[list[dict], dict, int, float], Awaitable[dict]]


class RecruitError(RuntimeError):
    def __init__(self, message: str, detail: dict | None = None):
        super().__init__(message)
        self.detail = detail or {}


@dataclass
class Panel:
    seats: list[Card]
    dropped: dict[str, str] = field(default_factory=dict)
    recruited: list[dict] = field(default_factory=list)
    rejected: list[dict] = field(default_factory=list)
    downside: str = ""
    hashes: dict[str, str] = field(default_factory=dict)
    facts: int | None = None
    restored: dict[str, str] = field(default_factory=dict)
    before: dict[str, str] = field(default_factory=dict)
    replaced: list[dict] = field(default_factory=list)

    def meta(self) -> dict:
        return {"core_kept": [c.id for c in self.seats if c.id in CORE],
                "core_dropped": self.dropped, "core_restored": self.restored, "facts_found": self.facts,
                "downside": self.downside, "recruited": self.recruited, "rejected": self.rejected,
                "replaced": self.replaced, "hashes": self.hashes}


def server_call(server, seed: int) -> Call:
    """The recruiter's calls on a server, at the run's seed."""
    async def call(messages, schema, max_tokens, temperature):
        r = await server.chat(messages, schema=schema, temperature=temperature, seed=seed, max_tokens=max_tokens)
        return r["content"]
    return call


def read_texts() -> dict[str, str]:
    """The recruiter's prompt files, read once per panel so every call and the
    recorded hashes see the same text."""
    return {n: (FILES / f"{n}.md").read_text().strip() for n in FILE_NAMES}


def params(core_ids: list[str]) -> dict:
    """The numbers, schemas and core listing order the prompts are filled and constrained with."""
    droppable = [i for i in core_ids if i != ALWAYS]
    return {"lo": MIN_RECRUITED, "hi": MAX_RECRUITED, "drop_hi": MAX_DROPPED, "total_lo": MIN_TOTAL, "total_hi": MAX_TOTAL,
            "propose_schema": propose_schema(droppable, MIN_RECRUITED, MAX_RECRUITED),
            "propose_schema_auditor_sits": propose_schema([i for i in droppable if i != AUDITOR], MIN_RECRUITED,
                                                          MAX_RECRUITED),
            "propose_schema_file": propose_schema([i for i in droppable if i not in FILE_SEATS], MIN_RECRUITED,
                                                  MAX_RECRUITED),
            "propose_schema_file_auditor_sits": propose_schema(
                [i for i in droppable if i not in FILE_SEATS and i != AUDITOR], MIN_RECRUITED, MAX_RECRUITED),
            "file_seats": FILE_SEATS, "replace_schema": REPLACE_SCHEMA, "duplicate_cosine": DUPLICATE_COSINE,
            "embed_model": embed.MODEL,
            "write_schema": WRITE_SCHEMA, "auditor_facts": AUDITOR_FACTS, "facts_tokens": FACTS_TOKENS,
            "reason_chars": REASON_CHARS, "propose_temperatures": PROPOSE_TEMPERATURES,
            "write_temperature": RECRUIT_TEMPERATURE, "propose_tokens": PROPOSE_TOKENS,
            "write_tokens": WRITE_TOKENS, "rename_schema": RENAME_SCHEMA, "rename_tokens": RENAME_TOKENS,
            "shorten_schema": SHORTEN_SCHEMA, "shorten_tokens": SHORTEN_TOKENS,
            "core_order": core_ids, "drop_rules": [drop_rule(core_ids, f) for f in FIXED_SETS],
            "lean_note": LEAN_NOTE}


def hashes(texts: dict[str, str], core: list[Card]) -> dict[str, str]:
    """Everything that shapes a panel's prompts: the recruiter files as sent, the
    numbers and schemas they're used with, and the core cards, whose job
    paragraphs the propose call lists."""
    sha = lambda s: hashlib.sha256(s.encode()).hexdigest()  # noqa: E731
    out = {f"recruiter/{k}.md": sha(v) for k, v in texts.items()}
    out["recruiter/params"] = sha(json.dumps(params([c.id for c in core]), sort_keys=True))
    out |= {f"card/{c.id}": sha(c.body) for c in core}
    out["leads/facts.md"] = sha(leads.PROMPT.read_text())
    return out


def name_key(name: str) -> str:
    return re.sub(r"^the\s+", "", " ".join(name.split()).lower())


JOINERS = "\u200c\u200d"  # needed inside Persian and Indic words and emoji sequences


def clean(s: str) -> str:
    """Text YAML and files accept: a model can emit half a surrogate pair or a
    control character. Unusual spaces become plain ones rather than vanish, so
    words never run together."""
    out = []
    for ch in s:
        cat = unicodedata.category(ch)
        if ch in "\n\t" or ch in JOINERS:
            out.append(ch)
        elif cat in ("Zs", "Zl", "Zp"):
            out.append(" ")
        elif cat[0] != "C":
            out.append(ch)
    return "".join(out)


PERSON_SCHEMA = {"type": "object",
                 "properties": {"role": {"type": "string", "maxLength": 160},
                                "stake": {"type": "string", "maxLength": 240},
                                "notice": {"type": "string", "maxLength": 240},
                                "leans": {"type": "string", "enum": list(LEANS)}},
                 "required": ["role", "stake", "notice", "leans"], "additionalProperties": False}
REPLACE_SCHEMA = PERSON_SCHEMA


def propose_schema(droppable: list[str], lo: int, hi: int) -> dict:
    drop = {"type": "object",
            "properties": {"seat": {"type": "string", "enum": droppable},
                           "reason": {"type": "string", "maxLength": REASON_CHARS}},
            "required": ["seat", "reason"], "additionalProperties": False}
    # An empty enum is no grammar at all, and llama-server only bounds an array that has items, so with
    # nothing droppable the list is items of null held to none: exactly [].
    drops = ({"type": "array", "maxItems": min(MAX_DROPPED, len(droppable)), "items": drop} if droppable
             else {"type": "array", "items": {"type": "null"}, "maxItems": 0})
    return {"type": "object",
            "properties": {"drop": drops,
                           "downside": {"type": "string", "maxLength": DOWNSIDE_CHARS},
                           "recruits": {"type": "array", "minItems": lo, "maxItems": hi, "items": PERSON_SCHEMA}},
            "required": ["drop", "downside", "recruits"], "additionalProperties": False}


# About 1.15x each section's 99th percentile on 383 cards that passed (2026-12-06), so a cap only
# stops a runaway section: the grammar cuts a string at the cap mid-word, and a cut section is
# sent to be shortened like a long card.
SECTION_CHARS = {"Your job here": 720, "Who you are": 740, "What you love": 600, "What you hate": 600,
                 "How you talk": 480, "Your blind spot": 530, "A line you'd say": 280, "Where you look first": 470,
                 "How you ask": 340, "Phrases you never use": 390}
# One field per card section: written as one free text, cards came back as a
# reply to the work with no headings (2026-12-04, 15 of 22 refused for it).
SECTIONS_SCHEMA = {"type": "object",
                   "properties": {h: {"type": "string", "maxLength": SECTION_CHARS[h]} for h in SECTIONS["seat"]},
                   "required": list(SECTIONS["seat"]), "additionalProperties": False}
WRITE_SCHEMA = {"type": "object",
                "properties": {"name": {"type": "string", "maxLength": 40}, "sections": SECTIONS_SCHEMA},
                "required": ["name", "sections"], "additionalProperties": False}
SHORTEN_SCHEMA = {"type": "object", "properties": {"sections": SECTIONS_SCHEMA},
                  "required": ["sections"], "additionalProperties": False}
RENAME_SCHEMA = {"type": "object", "properties": {"name": {"type": "string", "maxLength": 40}},
                 "required": ["name"], "additionalProperties": False}


def section_text(heading: str, text) -> str:
    """The section's own text: not a string is empty, and a heading the model repeats at its start is cut."""
    if not isinstance(text, str):
        return ""
    lead = re.compile(rf"^[#*_\s]*{re.escape(heading)}[*_\s]*:?[*_]*\s*", re.I)
    return lead.sub("", text.strip(), count=1).strip()


def card_body(sections: dict) -> str:
    """The card body from one text per section; an empty section is left out, so the card check names it."""
    return "\n\n".join(f"## {h}\n{t}" for h in SECTIONS["seat"] if (t := section_text(h, sections.get(h))))


def core_listing(core: list[Card]) -> str:
    return "\n".join(f"- {c.id}: {first_paragraph(c.body, 'Your job here')}" for c in core)


def drop_rule(core_ids: list[str], fixed: tuple[str, ...]) -> str:
    n = min(MAX_DROPPED, sum(i not in fixed for i in core_ids))
    if not n:
        return "Keep every general seat: here each of them always sits."
    return (f"Keep each general seat unless it has nothing to work with here. A seat the work already satisfies "
            f"still has something to judge; keep it. You may leave out at most {n} of them, never the "
            f"{', the '.join(fixed[:-1]) + ' or the ' + fixed[-1] if len(fixed) > 1 else fixed[0]}, and only with a reason of one sentence, under 20 words, that says what "
            f"that seat judges and why this input gives it nothing to judge.")


# Text sent to the model outside the recruiter files; params() records it so the hashes cover it.
LEAN_NOTE = " (they lean against it, so the one you add should too)"
FIXED_SETS = ((ALWAYS,), (ALWAYS, AUDITOR), (ALWAYS, *FILE_SEATS), (ALWAYS, *FILE_SEATS, AUDITOR))


def propose_messages(texts: dict[str, str], work: Work, core: list[Card], fixed: tuple[str, ...] = (ALWAYS,)) -> list[dict]:
    task = texts["propose"].format(core=core_listing(core), lo=MIN_RECRUITED, hi=MAX_RECRUITED,
                                  drop_rule=drop_rule([c.id for c in core], fixed), total_lo=MIN_TOTAL, total_hi=MAX_TOTAL)
    return [{"role": "user", "content": user_content(work, f"{work_block(work)}\n\n{task}")}]


def rename_messages(texts: dict[str, str], person: dict, problem: str) -> list[dict]:
    return [{"role": "user", "content": texts["rename"].format(problem=problem, **person)}]


def shorten_messages(texts: dict[str, str], person: dict, sections: dict) -> list[dict]:
    """Without the work: the card alone is enough to cut, and the call stays small."""
    body = card_body(sections)
    words, low, high = word_bounds(body)
    if 0 < low < high:
        size, low, high = f"{words} words", low, f"{max(low, min(high, WORDS_TARGET))} words"
    else:
        # Scripts written without spaces: words mean nothing, characters still count (as length_in_words).
        lo, hi = TOKEN_RANGE["seat"]
        own = " ".join(texts_of(body))
        heads = estimate_tokens(body.strip()) - estimate_tokens(own)
        size, low, high = f"{len(own)} characters", (lo - heads) * 4, f"{(hi - heads) * 4} characters"
    card = json.dumps({h: sections.get(h, "") for h in SECTIONS["seat"]}, ensure_ascii=False, indent=1)
    cut_off = cut(sections)
    note = (f" These sections ran past their length and stop mid-sentence; finish them in fewer words: "
            f"{', '.join(cut_off)}." if cut_off else "")
    return [{"role": "user", "content": texts["shorten"].format(card=card, size=size, low=low, high=high, cut=note,
                                                                **person)}]


def write_messages(texts: dict[str, str], work: Work, person: dict, problem: str = "") -> list[dict]:
    task = texts["write"].format(template=texts["template"], words=WORDS_TARGET, max_words=WORDS_MAX, **person)
    if problem:
        task += "\n\n" + texts["refused"].format(problem=problem)
    return [{"role": "user", "content": user_content(work, f"{work_block(work)}\n\n{task}")}]


def words(s: str) -> set[str]:
    return set(re.findall(r"[^\W\d_]+", s.lower())) - {"a", "an", "the", "who", "of", "in", "for", "and", "to", "with"}


def same_role(a: str, b: str) -> bool:
    wa, wb = words(a), words(b)
    return bool(wa) and bool(wb) and len(wa & wb) / len(wa | wb) >= 0.8


def twins(people: list[dict]) -> list[tuple[int, int]]:
    """(kept, left out) for each recruit that repeats an earlier one's stake or first notice; of a pair,
    the one leaning against stays, since a panel with a downside needs them. In a chain the kept one can
    be left out by a later pair, so a record's "same as" names who it repeated, not who stayed."""
    if len(people) < 2:
        return []
    import numpy as np  # here, not at the top: every council command imports this module
    # Blank fields embed alike, and two blanks say nothing about two people.
    close = [(embed.cosines([p[k] for p in people]) >= DUPLICATE_COSINE)
             & np.outer(*[[bool(p[k].strip()) for p in people]] * 2) for k in ("stake", "notice")]
    out, gone = [], set()
    for j in range(len(people)):
        for i in range(j):
            if i in gone or j in gone or not (close[0][i, j] or close[1][i, j]):
                continue
            keep, drop = (j, i) if people[j]["leans"] == "against" != people[i]["leans"] else (i, j)
            out.append((keep, drop))
            gone.add(drop)
    return out


def person_lines(people: list[dict]) -> str:
    return "\n".join(f"- {p['role']} (stake: {p['stake']}; notices first: {p['notice']}; leans {p['leans']})"
                     for p in people)


def replace_messages(texts: dict[str, str], work: Work, core: list[Card], kept: list[dict], twin: dict) -> list[dict]:
    note = LEAN_NOTE if twin["leans"] == "against" else ""
    task = texts["replace"].format(core=core_listing(core), people=person_lines(kept), twin=person_lines([twin]),
                                   lean_note=note)
    return [{"role": "user", "content": user_content(work, f"{work_block(work)}\n\n{task}")}]


def reason_text(seat: str, raw: str) -> str:
    return re.sub(rf"^{re.escape(seat)}\s*:\s*", "", " ".join(raw.split()), flags=re.I)[:REASON_CHARS]


async def count_facts(call: Call, work: Work) -> int | None:
    """Facts the facts table lists that are found in the work; None when the listing failed."""
    if work.image:
        return 0
    parts = leads.chunks(work.text)
    # Every part finishes before counting, so a failed part never leaves the others holding slots.
    outs = await asyncio.gather(*(call(leads.messages(p, work.about, i, len(parts)), leads.SCHEMA, FACTS_TOKENS, 0.0)
                                  for i, p in enumerate(parts)), return_exceptions=True)
    if bad := next((o for o in outs if isinstance(o, BaseException) and not isinstance(o, CallError)), None):
        raise bad
    found = {(leads.compact(f.value), leads.normalize(f.quote)) for o in outs if not isinstance(o, BaseException)
             for f in leads.parse(o) if leads.grounded(f, work.text)}
    # The parts that answered can still settle it; short of the bar with a part missing, the count is unknown.
    if len(found) < AUDITOR_FACTS and any(isinstance(o, BaseException) for o in outs):
        return None
    return len(found)


def has_file(work: Work) -> bool:
    """False only for a question or decision asked with no work attached."""
    return work.source not in ASK_KINDS


def fixed_seats(facts: int | None, with_file: bool) -> tuple[str, ...]:
    # A failed listing keeps the auditor: core seats are default-in, so not knowing means it sits.
    auditor = (AUDITOR,) if facts is None or facts >= AUDITOR_FACTS else ()
    return (ALWAYS, *(FILE_SEATS if with_file else ()), *auditor)


def check_proposal(prop: dict, core: list[Card], fixed: tuple[str, ...] = (ALWAYS,)) -> tuple[dict[str, str], list[dict], str]:
    """The core drops, the recruits trimmed to fit and the downside; raises when the
    proposal can't make a panel."""
    ids = {c.id for c in core}
    dropped: dict[str, str] = {}
    for d in prop.get("drop", []):
        seat = d["seat"]
        reason = reason_text(seat, d["reason"])
        if seat in fixed:
            raise RecruitError(f"the {seat} always sits here")
        if seat not in ids:
            raise RecruitError(f"'{seat}' is not a core seat")
        if not reason:
            raise RecruitError(f"core seat '{seat}' dropped without a reason")
        dropped[seat] = reason
    people: list[dict] = []
    for p in prop.get("recruits", []):
        p = {k: " ".join(str(p[k]).split()) for k in ("role", "stake", "notice", "leans")}
        twin = next((i for i, q in enumerate(people) if same_role(p["role"], q["role"])), None)
        if twin is None and p["role"]:
            people.append(p)
        elif twin is not None and p["leans"] == "against" and people[twin]["leans"] != "against":
            people[twin] = p  # of two near-identical roles, keep the one that leans against
    downside = " ".join(str(prop.get("downside", "")).split())[:DOWNSIDE_CHARS]
    if downside and not any(p["leans"] == "against" for p in people):
        raise RecruitError(f"the downside names who this could cost ({downside}), but no one recruited leans against")
    kept = len(core) - len(dropped)
    room = MAX_TOTAL - kept
    if downside and not any(p["leans"] == "against" for p in people[:room]):
        against = next(p for p in people if p["leans"] == "against")
        people = people[:room - 1] + [against]
    people = people[:room]
    # Core seats are default-in, so a proposal that drops them and then adds too few people takes them
    # back before it fails: with the auditor fixed, the model dropped both other seats and added two or three.
    for seat in [s for s in CORE if s in dropped]:
        if kept + len(people) >= MIN_TOTAL:
            break
        del dropped[seat]
        kept += 1
    if len(people) < MIN_RECRUITED or kept + len(people) < MIN_TOTAL:
        raise RecruitError(f"the proposal makes {kept} core and {len(people)} recruited seats; "
                           f"a panel needs {MIN_TOTAL} to {MAX_TOTAL} with at least {MIN_RECRUITED} recruited")
    return dropped, people, downside


def slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", s.lower()).strip("-")[:32].strip("-") or "seat"


def seat_name(name: str) -> str:
    name = "The " + re.sub(r"^the\s+", "", " ".join(clean(name).split()), flags=re.I)
    if not 2 <= len(name.split()) <= 4:
        raise CardError(f"name '{name}' must be two to four words, starting with The")
    return name


def checked_body(body: str) -> str:
    body = clean(body)
    if missing := [h for h in SECTIONS["seat"] if h not in re.findall(r"^## (.+?)\s*$", body, re.M)]:
        raise CardError(f"missing sections: {', '.join(missing)}")
    first_person(body)
    length_in_words(body)
    return body


def build_card(n: int, name: str, body: str, person: dict) -> Card:
    name = seat_name(name)
    body = checked_body(body)
    sid = f"r{n}-{slug(name.removeprefix('The '))}"
    return parse_card(front(sid, name, 100 + n, RECRUIT_TEMPERATURE, 1) + body.strip() + "\n",
                      Path(f"<recruited {sid}>"))


def texts_of(body: str, skip: tuple[str, ...] = ()) -> list[str]:
    parts = re.split(r"^## (.+?)\s*$", body, flags=re.M)[1:]
    return [t.strip() for h, t in zip(parts[::2], parts[1::2]) if h not in skip]


def first_word(text: str) -> str:
    """The first word, past bullets, quotes and emphasis, with a curly apostrophe made straight."""
    m = re.match(r"[\W_]*([\w'\u2019]+)", text)
    return m.group(1).replace("\u2019", "'").lower() if m else ""


def first_person(body: str) -> None:
    """A seat card speaks to the seat ("You..."); the model tends to write the person as "I"."""
    # "A line you'd say" is meant to be in the person's own voice.
    opens = [w for t in texts_of(body, skip=("A line you'd say",)) if (w := first_word(t))]
    if sum(w in FIRST_PERSON for w in opens) * 2 > len(opens):
        raise CardError("most sections are written as \"I ...\"; write the person as \"You ...\" throughout")


def word_bounds(body: str) -> tuple[int, int, int]:
    """The card's own words and the word range that fits TOKEN_RANGE["seat"] with its headings."""
    lo, hi = TOKEN_RANGE["seat"]
    own = " ".join(texts_of(body))
    w = len(own.split())
    if not w:
        return 0, 0, 0
    per = estimate_tokens(own) / w
    heads = estimate_tokens(body.strip()) - estimate_tokens(own)
    return w, round((lo - heads) / per) + 5, round((hi - heads) / per) - 5


def too_long(body: str) -> int | None:
    """The card's word count when it runs over the seat size, else None."""
    if estimate_tokens(body.strip()) <= TOKEN_RANGE["seat"][1]:
        return None
    return word_bounds(body)[0] or None


def length_in_words(body: str) -> None:
    """The card size check, said in words for the model's own text: it can count words, not tokens."""
    lo, hi = TOKEN_RANGE["seat"]
    n = estimate_tokens(body.strip())
    if lo <= n <= hi:
        return
    own = " ".join(texts_of(body))
    w, low, high = word_bounds(body)
    if not w:
        raise CardError("the body is empty")
    heads = n - estimate_tokens(own)
    if 0 < low < high:
        raise CardError(f"the body is {w} words; it must be {low} to {high} words")
    # Scripts written without spaces make words meaningless; characters still count.
    raise CardError(f"the body is {len(own)} characters; it must be {(lo - heads) * 4} to {(hi - heads) * 4} characters")


def front(sid: str, name: str, order: int, temperature: float, revision: int) -> str:
    # JSON strings are valid YAML, so any quote or colon a model puts in a name
    # stays inside it; not ASCII-escaped, since YAML reads a \\u-escaped emoji
    # back as two lone surrogates that can't be printed or saved.
    return (f"---\nid: {sid}\nname: {json.dumps(name, ensure_ascii=False)}\nkind: seat\norder: {order}\n"
            f"temperature: {temperature}\nrevision: {revision}\n---\n")


def cut(sections: dict) -> list[str]:
    """Sections the grammar stopped at their cap, so they end mid-sentence."""
    # One short of the cap too: the grammar counts an escaped emoji as two characters, Python as one.
    return [h for h in SECTIONS["seat"] if len(sections.get(h) or "") >= SECTION_CHARS[h] - 1]


async def write_one(call: Call, texts: dict[str, str], work: Work, n: int,
                    person: dict) -> tuple[Card | None, str, str, str]:
    """A card for one person, rewritten once if it fails the card checks; a call that
    fails outright drops the card, like a refused one. The first card that runs long or
    was cut gets one shortening call before it is checked. Also returns how that call went
    ("done" when the panel card is the shortened one, "refused" when the shortened card
    failed its checks, "failed" when the call did, "" when none was made) and, for "done",
    the card before it was shortened."""
    problem, shortened = "", ""
    for _ in range(2):
        try:
            out = await call(write_messages(texts, work, person, problem), WRITE_SCHEMA, WRITE_TOKENS,
                             RECRUIT_TEMPERATURE)
        except CallError as e:
            return None, f"the call failed: {e}", shortened, ""
        name, sections = out["name"], out["sections"]
        body, before = card_body(sections), ""
        if not shortened and (cut(sections) or too_long(clean(body))):
            try:
                short = (await call(shorten_messages(texts, person, sections), SHORTEN_SCHEMA,
                                    SHORTEN_TOKENS, RECRUIT_TEMPERATURE))["sections"]
                before, sections, body, shortened = clean(body), short, card_body(short), "done"
            except CallError:
                shortened = "failed"

        def refused(e: CardError) -> str:
            nonlocal shortened
            if not before:
                return str(e)
            # The rewrite never saw the shortened card, so the reason is put in terms of the long one.
            shortened = "refused"
            return f"the card ran long, and a shorter version of it was still refused: {e}"
        try:
            checked_body(body)
            if cut_off := cut(sections):
                raise CardError(f"these sections ran past their length and were cut off mid-sentence: "
                                f"{', '.join(cut_off)}; keep each one shorter")
        except CardError as e:
            problem = refused(e)
            continue
        try:
            seat_name(name)
        except CardError as e:
            # A good body with a bad name is renamed, not rewritten: a rewrite tended to bring back another long name.
            try:
                name = (await call(rename_messages(texts, person, str(e)), RENAME_SCHEMA, RENAME_TOKENS,
                                   RECRUIT_TEMPERATURE))["name"]
            except CallError:
                pass
        try:
            return build_card(n, name, body, person), "", shortened, before
        except CardError as e:
            # The body passed above, so only the name failed: the shortening isn't what was refused.
            problem = str(e)
    return None, problem, shortened, ""


async def distinct(call: Call, texts: dict[str, str], work: Work, core: list[Card],
                   people: list[dict]) -> tuple[list[dict], list[dict]]:
    """The recruits with each duplicate replaced by one new person, and a record of what was replaced.
    A replacement that fails or repeats someone leaves the seat empty: one try, so a panel can't loop."""
    pairs = twins(people)
    gone = {drop for _, drop in pairs}
    kept = [p for i, p in enumerate(people) if i not in gone]
    record = []
    for keep, drop in pairs:
        new = None
        try:
            out = await call(replace_messages(texts, work, core, kept, people[drop]), REPLACE_SCHEMA, PROPOSE_TOKENS,
                             PROPOSE_TEMPERATURES[0])
            cand = {k: " ".join(str(out[k]).split()) for k in ("role", "stake", "notice", "leans")}
            if cand["role"] and not any(same_role(cand["role"], q["role"]) for q in kept) \
                    and not twins([*kept, cand]):
                new = cand
        except CallError as e:
            if e.kind != "NoValidAnswer":
                raise
        if new:
            kept.append(new)
        record.append({"left_out": people[drop]["role"], "same_as": people[keep]["role"],
                       "replacement": new["role"] if new else None})
    return kept, record


async def recruit(call: Call, work: Work, core: list[Card]) -> Panel:
    if sorted(c.id for c in core) != sorted(CORE):
        raise RecruitError(f"the core is {', '.join(CORE)}")
    texts = read_texts()
    facts = await count_facts(call, work)
    fixed = fixed_seats(facts, has_file(work))
    schema = propose_schema([c.id for c in core if c.id not in fixed], MIN_RECRUITED, MAX_RECRUITED)
    ask = propose_messages(texts, work, core, fixed)
    tried: list[dict] = []
    replaced: list[dict] = []

    def failed(why: str, **more) -> RecruitError:
        return RecruitError(why, {"facts": facts, "proposals": tried, "replaced": replaced, **more})

    async def proposal(temperature: float) -> tuple[dict[str, str], list[dict], str, dict[str, str]]:
        try:
            prop = await call(ask, schema, PROPOSE_TOKENS, temperature)
        except CallError as e:
            # No valid answer is the model's, so it gets the second temperature like a bad proposal;
            # a server failure stays a CallError for the caller to retry.
            if e.kind != "NoValidAnswer":
                raise
            raise RecruitError(f"no valid proposal: {e}") from e
        tried.append(prop)
        dropped, people, downside = check_proposal(prop, core, fixed)
        back = {d["seat"]: reason_text(d["seat"], d["reason"]) for d in prop.get("drop", []) if d["seat"] not in dropped}
        return dropped, people, downside, back

    try:
        dropped, people, downside, restored = await proposal(PROPOSE_TEMPERATURES[0])
    except RecruitError:
        # One more proposal; a second bad one ends the run, since a panel can't be guessed.
        try:
            dropped, people, downside, restored = await proposal(PROPOSE_TEMPERATURES[1])
        except RecruitError as e:
            raise failed(str(e)) from e
    people, replaced = await distinct(call, texts, work, core, people)
    if len(people) < MIN_RECRUITED:
        empty = sum(r["replacement"] is None for r in replaced)
        raise failed(f"only {len(people)} of the recruits left after {empty} left out as near-identical "
                     f"with no replacement; a panel needs {MIN_RECRUITED} recruited")
    written = await asyncio.gather(*(write_one(call, texts, work, i + 1, p) for i, p in enumerate(people)))
    recruited, rejected, cards = [], [], []
    names = {name_key(c.name) for c in core if c.id not in dropped}
    before: dict[str, str] = {}
    for person, (card, problem, shortened, was) in zip(people, written):
        if card is None or name_key(card.name) in names:
            rejected.append({**person, "why": problem or "same name as another seat"}
                            | ({"shortened": shortened} if shortened else {}))
            continue
        names.add(name_key(card.name))
        cards.append(card)
        recruited.append({"id": card.id, "name": card.name, **person} | ({"shortened": shortened} if shortened else {}))
        if shortened == "done":
            before[card.id] = was
    # Core seats are default-in, so a panel left short by failed cards takes dropped ones back
    # before it gives up; recruits can't be made up the same way.
    for seat in [s for s in CORE if s in dropped]:
        if len(core) - len(dropped) + len(cards) >= MIN_TOTAL:
            break
        restored[seat] = dropped.pop(seat)
    seats = [c for c in core if c.id not in dropped] + cards
    if len(recruited) < MIN_RECRUITED or len(seats) < MIN_TOTAL:
        empty = sum(r["replacement"] is None for r in replaced)
        why = f", after {empty} left out as near-identical with no replacement" if empty else ""
        raise failed(f"only {len(recruited)} recruited cards passed the checks ({len(seats)} seats{why}); "
                     f"a panel needs {MIN_TOTAL} with {MIN_RECRUITED} recruited", rejected=rejected)
    if downside and not any(r["leans"] == "against" for r in recruited):
        raise failed("every recruit who leans against this was dropped (card checks, a failed call "
                     "or a duplicate name)", rejected=rejected)
    return Panel(seats, dropped, recruited, rejected, downside, hashes(texts, core), facts, restored,
                 {k: v for k, v in before.items() if k in {c.id for c in seats}}, replaced)


def save(run_dir: Path, panel: Panel) -> None:
    """Recruited cards beside the run, so it can be read and resumed with exactly its panel."""
    d = run_dir / "seats"
    d.mkdir(exist_ok=True)
    for c in panel.seats:
        if c.id not in CORE:
            (d / f"{c.id}.md").write_text(front(c.id, c.name, c.order, c.temperature, c.revision) + c.body + "\n")
    # Outside seats/, which is loaded as cards on a resume.
    if panel.before:
        b = run_dir / "seats-before-shortening"
        b.mkdir(exist_ok=True)
        for sid, body in panel.before.items():
            (b / f"{sid}.md").write_text(body.strip() + "\n")


def core_drops(metas: list[dict]) -> dict[str, dict[str, Counter]]:
    """For each input type: per core seat, how often it was dropped and the reasons,
    and under _runs, how many panels named no downside (so a recruiter that dodges
    the against-seat rule by naming none shows up)."""
    out: dict[str, dict[str, Counter]] = {}
    for m in metas:
        panel = m.get("panel")
        if not panel:
            continue
        kind = (m.get("input", {}).get("digest") or {}).get("kind", "unknown")
        seats = out.setdefault(kind, {s: Counter() for s in CORE})
        seats.setdefault("_runs", Counter())["runs"] += 1
        if not panel.get("downside"):
            seats["_runs"]["no downside"] += 1
        for seat, reason in panel["core_dropped"].items():
            seats.setdefault(seat, Counter())[reason] += 1
    return out
