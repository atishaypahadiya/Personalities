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

from .cards import ROOT, SECTIONS, TOKEN_RANGE, Card, CardError, estimate_tokens, parse_card
from .inputs import Work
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
# A reason that denies the work has facts, numbers or data, on work with at least this many distinct
# numbers, is refused and the seat stays: the model copied such a reason onto documents full of figures.
# Denial and topic are matched apart because the prompt asks for the seat's topic first ("checks claims;
# this has none"); a false match only keeps a default seat.
DENIES = re.compile(r"\b(no|none|nothing|not|lacks?|lacking|without|zero|free of)\b", re.I)
FACT_WORDS = re.compile(r"\b(fact\w*|claims?|numbers?|numeric|figures?|data|statistics?|stats|evidence|"
                        r"statements?|verif\w*|metrics?)\b", re.I)
FACTLESS_NUMBERS = 5
NUMBER = re.compile(r"\d+(?:[.,:]\d+)*")
RECRUIT_TEMPERATURE = 0.8  # about the core seats' mean (0.6-1.0)
LEANS = ("for", "against", "mixed")
DOWNSIDE_CHARS = 240
FILE_NAMES = ("propose", "write", "template", "refused", "rename")
PROPOSE_TOKENS, WRITE_TOKENS, RENAME_TOKENS = 1200, 2400, 60
WORDS_TARGET, WORDS_MAX = 400, 550  # the write prompt's target; at ~1.5 tokens a word, inside TOKEN_RANGE["seat"]
FIRST_PERSON = {"i", "i'm", "i've", "i'd", "i'll", "my", "me"}
PROPOSE_TEMPERATURES = (0.7, 0.9)
# The core seats have to keep working whatever the recruiter does, so it may
# only leave them out: it never rewrites them.

Call = Callable[[list[dict], dict, int, float], Awaitable[dict]]


class RecruitError(RuntimeError):
    pass


@dataclass
class Panel:
    seats: list[Card]
    dropped: dict[str, str] = field(default_factory=dict)
    recruited: list[dict] = field(default_factory=list)
    rejected: list[dict] = field(default_factory=list)
    downside: str = ""
    hashes: dict[str, str] = field(default_factory=dict)
    refused: dict[str, str] = field(default_factory=dict)

    def meta(self) -> dict:
        return {"core_kept": [c.id for c in self.seats if c.id in CORE],
                "core_dropped": self.dropped, "core_drop_refused": self.refused, "downside": self.downside,
                "recruited": self.recruited, "rejected": self.rejected, "hashes": self.hashes}


def read_texts() -> dict[str, str]:
    """The recruiter's prompt files, read once per panel so every call and the
    recorded hashes see the same text."""
    return {n: (FILES / f"{n}.md").read_text().strip() for n in FILE_NAMES}


def params(core_ids: list[str]) -> dict:
    """The numbers, schemas and core listing order the prompts are filled and constrained with."""
    droppable = [i for i in core_ids if i != ALWAYS]
    return {"lo": MIN_RECRUITED, "hi": MAX_RECRUITED, "drop_hi": MAX_DROPPED, "total_lo": MIN_TOTAL, "total_hi": MAX_TOTAL,
            "propose_schema": propose_schema(droppable, MIN_RECRUITED, MAX_RECRUITED),
            "write_schema": WRITE_SCHEMA, "denies": DENIES.pattern, "fact_words": FACT_WORDS.pattern,
            "factless_numbers": FACTLESS_NUMBERS, "number": NUMBER.pattern, "reason_chars": REASON_CHARS, "propose_temperatures": PROPOSE_TEMPERATURES,
            "write_temperature": RECRUIT_TEMPERATURE, "propose_tokens": PROPOSE_TOKENS,
            "write_tokens": WRITE_TOKENS, "rename_schema": RENAME_SCHEMA, "rename_tokens": RENAME_TOKENS,
            "core_order": core_ids}


def hashes(texts: dict[str, str], core: list[Card]) -> dict[str, str]:
    """Everything that shapes a panel's prompts: the recruiter files as sent, the
    numbers and schemas they're used with, and the core cards, whose job
    paragraphs the propose call lists."""
    sha = lambda s: hashlib.sha256(s.encode()).hexdigest()  # noqa: E731
    out = {f"recruiter/{k}.md": sha(v) for k, v in texts.items()}
    out["recruiter/params"] = sha(json.dumps(params([c.id for c in core]), sort_keys=True))
    out |= {f"card/{c.id}": sha(c.body) for c in core}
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


def propose_schema(droppable: list[str], lo: int, hi: int) -> dict:
    person = {"type": "object",
              "properties": {"role": {"type": "string", "maxLength": 160},
                             "stake": {"type": "string", "maxLength": 240},
                             "notice": {"type": "string", "maxLength": 240},
                             "leans": {"type": "string", "enum": list(LEANS)}},
              "required": ["role", "stake", "notice", "leans"], "additionalProperties": False}
    drop = {"type": "object",
            "properties": {"seat": {"type": "string", "enum": droppable},
                           "reason": {"type": "string", "maxLength": REASON_CHARS}},
            "required": ["seat", "reason"], "additionalProperties": False}
    return {"type": "object",
            "properties": {"drop": {"type": "array", "maxItems": min(MAX_DROPPED, len(droppable)), "items": drop},
                           "downside": {"type": "string", "maxLength": DOWNSIDE_CHARS},
                           "recruits": {"type": "array", "minItems": lo, "maxItems": hi, "items": person}},
            "required": ["drop", "downside", "recruits"], "additionalProperties": False}


# One field per card section: written as one free text, cards came back as a
# reply to the work with no headings (2026-12-04, 15 of 22 refused for it).
WRITE_SCHEMA = {"type": "object",
                "properties": {"name": {"type": "string", "maxLength": 40},
                               "sections": {"type": "object",
                                            "properties": {h: {"type": "string"} for h in SECTIONS["seat"]},
                                            "required": list(SECTIONS["seat"]), "additionalProperties": False}},
                "required": ["name", "sections"], "additionalProperties": False}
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


def propose_messages(texts: dict[str, str], work: Work, core: list[Card]) -> list[dict]:
    listing = "\n".join(f"- {c.id}: {first_paragraph(c.body, 'Your job here')}" for c in core)
    task = texts["propose"].format(core=listing, lo=MIN_RECRUITED, hi=MAX_RECRUITED, drop_hi=MAX_DROPPED,
                                  total_lo=MIN_TOTAL, total_hi=MAX_TOTAL)
    return [{"role": "user", "content": user_content(work, f"{work_block(work)}\n\n{task}")}]


def rename_messages(texts: dict[str, str], person: dict, problem: str) -> list[dict]:
    return [{"role": "user", "content": texts["rename"].format(problem=problem, **person)}]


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


def reason_text(seat: str, raw: str) -> str:
    return re.sub(rf"^{re.escape(seat)}\s*:\s*", "", " ".join(raw.split()), flags=re.I)[:REASON_CHARS]


def numbers_in(work: Work) -> int:
    # Distinct, so a digest's claims header repeating the text's figures doesn't count them twice. A
    # picture's text is a one-line stand-in, so the guard can't see its figures and stays off for it.
    return len(set(NUMBER.findall(work.text)))


def refuse_factless_drops(prop: dict, work: Work) -> tuple[dict, dict[str, str]]:
    """The proposal without drops whose reason denies facts the work plainly has, and those refused drops."""
    if numbers_in(work) < FACTLESS_NUMBERS:
        return prop, {}
    refused = {d["seat"]: reason_text(d["seat"], d["reason"]) for d in prop.get("drop", [])
               if d["seat"] in CORE and d["seat"] != ALWAYS
               and DENIES.search(d["reason"]) and FACT_WORDS.search(d["reason"])}
    return {**prop, "drop": [d for d in prop.get("drop", []) if d["seat"] not in refused]}, refused


def check_proposal(prop: dict, core: list[Card]) -> tuple[dict[str, str], list[dict], str]:
    """The core drops, the recruits trimmed to fit and the downside; raises when the
    proposal can't make a panel."""
    ids = {c.id for c in core}
    dropped: dict[str, str] = {}
    for d in prop.get("drop", []):
        seat = d["seat"]
        reason = reason_text(seat, d["reason"])
        if seat == ALWAYS:
            raise RecruitError("the advocate always sits")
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


def length_in_words(body: str) -> None:
    """The card size check, said in words for the model's own text: it can count words, not tokens."""
    lo, hi = TOKEN_RANGE["seat"]
    n = estimate_tokens(body.strip())
    if lo <= n <= hi:
        return
    own = " ".join(texts_of(body))
    w = len(own.split())
    if not w:
        raise CardError("the body is empty")
    per = estimate_tokens(own) / w
    heads = n - estimate_tokens(own)
    low, high = round((lo - heads) / per) + 5, round((hi - heads) / per) - 5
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


async def write_one(call: Call, texts: dict[str, str], work: Work, n: int, person: dict) -> tuple[Card | None, str]:
    """A card for one person, rewritten once if it fails the card checks; a call that
    fails outright drops the card, like a refused one."""
    problem = ""
    for _ in range(2):
        try:
            out = await call(write_messages(texts, work, person, problem), WRITE_SCHEMA, WRITE_TOKENS,
                             RECRUIT_TEMPERATURE)
        except CallError as e:
            return None, f"the call failed: {e}"
        name, body = out["name"], card_body(out["sections"])
        try:
            checked_body(body)
        except CardError as e:
            problem = str(e)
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
            return build_card(n, name, body, person), ""
        except CardError as e:
            problem = str(e)
    return None, problem


async def recruit(call: Call, work: Work, core: list[Card]) -> Panel:
    if sorted(c.id for c in core) != sorted(CORE):
        raise RecruitError(f"the core is {', '.join(CORE)}")
    texts = read_texts()
    droppable = [c.id for c in core if c.id != ALWAYS]
    schema = propose_schema(droppable, MIN_RECRUITED, MAX_RECRUITED)
    ask = propose_messages(texts, work, core)
    try:
        prop, refused = refuse_factless_drops(await call(ask, schema, PROPOSE_TOKENS, PROPOSE_TEMPERATURES[0]), work)
        dropped, people, downside = check_proposal(prop, core)
    except RecruitError:
        # One more proposal; a second bad one ends the run, since a panel can't be guessed.
        prop, refused = refuse_factless_drops(await call(ask, schema, PROPOSE_TOKENS, PROPOSE_TEMPERATURES[1]), work)
        dropped, people, downside = check_proposal(prop, core)
    written = await asyncio.gather(*(write_one(call, texts, work, i + 1, p) for i, p in enumerate(people)))
    seats = [c for c in core if c.id not in dropped]
    recruited, rejected = [], []
    names = {name_key(c.name) for c in seats}
    for person, (card, problem) in zip(people, written):
        if card is None or name_key(card.name) in names:
            rejected.append({**person, "why": problem or "same name as another seat"})
            continue
        names.add(name_key(card.name))
        seats.append(card)
        recruited.append({"id": card.id, "name": card.name, **person})
    if len(recruited) < MIN_RECRUITED or len(seats) < MIN_TOTAL:
        raise RecruitError(f"only {len(recruited)} recruited cards passed the checks "
                           f"({len(seats)} seats); a panel needs {MIN_TOTAL} with {MIN_RECRUITED} recruited")
    if downside and not any(r["leans"] == "against" for r in recruited):
        raise RecruitError("every recruit who leans against this was dropped (card checks, a failed call "
                           "or a duplicate name)")
    return Panel(seats, dropped, recruited, rejected, downside, hashes(texts, core), refused)


def save(run_dir: Path, panel: Panel) -> None:
    """Recruited cards beside the run, so it can be read and resumed with exactly its panel."""
    d = run_dir / "seats"
    d.mkdir(exist_ok=True)
    for c in panel.seats:
        if c.id not in CORE:
            (d / f"{c.id}.md").write_text(front(c.id, c.name, c.order, c.temperature, c.revision) + c.body + "\n")


def core_drops(metas: list[dict]) -> dict[str, dict[str, Counter]]:
    """For each input type: per core seat, how often it was dropped and the reasons,
    and under _runs, how many panels named no downside (so a recruiter that dodges
    the against-seat rule by naming none shows up) and each seat whose drop was refused."""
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
        for seat in panel.get("core_drop_refused", {}):
            seats["_runs"][f"refused {seat}"] += 1
    return out
