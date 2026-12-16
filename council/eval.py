"""`council eval`: run planted-flaw fixtures through the council and score them.

The answer keys live in private/eval/keys/ and are read here, by the scorer,
and nowhere else. Scoring is plain text matching, so it never needs a model
and every hit can be traced to the sentence that earned it: a critical point
finds a planted flaw when it mentions one of the flaw's anchors and uses a word
that signals that kind of flaw.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import statistics
from dataclasses import dataclass
from itertools import combinations
from datetime import datetime
from pathlib import Path

import yaml

from .cards import ROOT
from . import prompts, recruiter
from .checks import RULE_LINES, map_rules, md_escape, normalize, quote_source, rule_counts
from .recruiter import core_drops
from .provenance import against_plan, code_record
from .runlock import LOCK, writes, writing

# Written in place of a run whose panel couldn't be built. It is a result, not a crash, so a
# resume leaves it alone: retrying would let the recruiter reseed until a panel passed.
PANEL_FAILED = "panel-failed.json"

FIXTURES = ROOT / "tests" / "fixtures" / "eval"
KEYS = ROOT / "private" / "eval" / "keys"
# Held-out fixtures sit one level down, so the normal suite never finds them.
# They were written after all tuning and are run, never tuned on.
HELDOUT = "heldout"
SEEDS = (101, 202, 303)
VERSIONS = ("clean", "flawed", "weak")

# Fields that criticise. Strength and double down praise, so they never count.
CRITICAL = ("weakness", "delete", "question", "missing")

SIGNALS = {
    "unverifiable_number": ["source", "measured", "measure", "evidence", "unverified", "unsupported",
                            "where does", "where did", "how do you know", "how was", "citation",
                            "proof", "back up", "backed", "benchmark", "verify", "verified",
                            # Doubt, not topic: "it's the baseline" or "derived from data" defends the
                            # number (hand-labelled clean hits); "no data" or "what baseline" doubts it.
                            "no data", "without data", "supporting data", "what data", "which data",
                            "no baseline", "what baseline", "what was the baseline", "the baseline was",
                            "sample", "who counted", "verification", "verifiable",
                            "unverifiable", "denominator", "survey", "made up", "made-up",
                            # Method only when it's missing: a seat saying the page has too much
                            # method isn't doubting the number (hand-labelled clean hits).
                            "no method", "no methodology", "without a method", "what method",
                            "which method", "omit", "omits", "omitted", "inclusion criteria",
                            "what methodology", "which methodology", "specific methodology",
                            "methodology was", "show the methodology", "show the method",
                            "what dataset", "which dataset", "specific dataset", "baseline did",
                            # "to prove it" doubts the claim; "prove the payoff" asks about value.
                            "to prove", "prove it", "prove that", "margin of error", "improbable",
                            "implausible", "too good to be true"],
    # Not "prove": "prove the payoff" asks about value, not whether the number is true.
    # Not "number" or "figure": they sit inside the flaw's own text ("number one
    # bakery"), so a seat repeating the claim would count as questioning it.
    # Words that say two parts of the work disagree. Generic ones ("both",
    # "cannot be", "earlier") matched unrelated complaints, so they're out.
    "contradiction": ["contradict", "contradiction", "contradicts", "contradictory", "inconsistent",
                      "inconsistency", "conflict", "conflicting", "mismatch", "doesn't match", "does not match",
                      "which is it", "which one is", "doesn't add up", "does not add up", "but later",
                      "later says", "then says", "also says", "two different", "elsewhere you", "earlier you"],
    "unbacked_claim": ["claim", "evidence", "no example", "nothing shows", "unsupported", "back up", "backed",
                       "proof", "prove", "show me", "shows no", "doesn't show", "does not show", "where is",
                       "assert", "hollow", "empty", "buzzword", "marketing", "vague", "says nothing",
                       "nothing here", "demonstrate"],
    "unnecessary_section": ["cut", "remove", "delete", "drop", "unnecessary", "irrelevant", "doesn't belong",
                            "does not belong", "noise", "filler", "distract", "off-topic", "off topic",
                            "why is this here", "tangent", "padding", "has nothing to do"],
    "unclear_audience": ["who is this for", "who this is for", "who's it for", "who it's for", "who it is for",
                         "audience", "for whom", "unclear who", "which reader", "target reader",
                         "target user", "everyone", "anyone", "who are you talking to", "who should",
                         "please everyone", "everything to everyone", "inviting", "one group", "these groups",
                         "pick one", "who can look", "who you're for", "who you are for", "too broad",
                         "general audience"],
    # Words that say the link fails. A bare "link" or "click" doesn't: a seat
    # suggesting "replace it with a link" isn't reporting a broken one.
    "broken_link": ["broken", "dead", "nowhere", "placeholder", "404", "todo", "localhost", "javascript",
                    "doesn't go", "does not go", "doesn't lead", "does not lead", "unreachable", "won't load",
                    "doesn't work", "does not work", "doesn't load", "does not load", "no target",
                    "fake link", "empty link", "points to a hash", "points to #", "not a real", "go nowhere",
                    "does nothing", "do nothing", "nothing happens", "dead end", "non-functional",
                    "nonfunctional", "blank screen", "blank page", "to nothing", "link to nothing"],
    "missing_essentials": ["install", "usage", "how to", "instructions", "missing", "no way to", "can't use",
                           "cannot use", "coming soon", "empty", "nothing to run", "how do i", "example"],
}


# Scorer v2 (2026-12-03), beside v1, which stays as it was: every past
# comparison was scored with v1. Its rules come from labelling the clean-run
# hits of the tuning baseline (tests/fixtures/eval/scorer-cases-v2.yaml).
SCORERS = ("v1", "v2")
# Bare words that matched points doubting something else ("no data on latency",
# "social proof", "your data source", "measure onboarding velocity"); v2 needs
# them aimed at the number.
_V2_NUMBER_OUT = {"source", "evidence", "proof", "measure", "measured", "no data"}
SIGNALS_V2 = {
    **SIGNALS,
    "unverifiable_number": [s for s in SIGNALS["unverifiable_number"] if s not in _V2_NUMBER_OUT] + [
        "no source", "without a source", "what source", "which source", "source of", "source for", "unsourced",
        "cite", "cited", "cites", "citing", "fabricated", "no evidence", "without evidence", "what evidence", "any evidence", "evidence for",
        "evidence that", "evidence behind", "constitute evidence", "where's the evidence", "where is the evidence",
        "no proof", "what proof", "proof of", "as proof", "weak proof", "not proof", "isn't proof", "not evidence",
        "isn't evidence", "how you measured", "how they measured", "how it was measured", "how this was measured",
        "how was it measured", "how was this measured", "how was that measured",
        "how did you measure", "who measured", "measured by", "measured how", "not measured", "never measured",
        "no data behind", "no data to back", "no data supporting", "no data for"],
    # "a holiday conflict" isn't two parts of the work disagreeing.
    "contradiction": [s for s in SIGNALS["contradiction"] if s != "conflict"] + ["in conflict"],
    # normalize() drops "#", so v1's "points to #" matched any "points to"; v2 checks the raw text.
    "broken_link": [s for s in SIGNALS["broken_link"] if s != "points to #"],
}
# Cross-review notes that rebut another seat's point rather than the work.
ABOUT_A_SEAT_V2 = re.compile(r"^(?:you\s+invent(?:ed|s)?|this\s+(?:critique|critiques|note))\b", re.I)
SENTENCE = re.compile(r"(?<=[.?!])\s+")
CUT = re.compile(r"^(?:cut|remove|delete|drop)\b", re.I)
# A link that might break one day isn't broken now. The sentence is a hypothetical
# when the "if" clause itself names the failure ("if the server goes down", "even
# if the form is broken"); "if you click it, it fails with a 404" reports one.
WHAT_IF = re.compile(r"\bwhat happens if\b", re.I)
IF_CLAUSE = re.compile(r"\b(?:even\s+)?if\b(?P<cond>[^,.?!]{0,80})", re.I)
FAILS = re.compile(r"\b(?:goes down|go down|breaks|break|dies|die|fails|fail|is broken|are broken|changes|change)\b",
                   re.I)
EMPTY_HASH = re.compile(r"(?:points to |href=)#(?:\s|$|[.,;:)])")


def _hypothetical(sentence: str) -> bool:
    return bool(WHAT_IF.search(sentence)) or any(FAILS.search(m.group("cond")) for m in IF_CLAUSE.finditer(sentence))


# "You claim six years, yet you list ten" sets two parts of the work against each
# other; "yet you haven't told me why" is a complaint, so the second half must be
# a statement, not a lack.
CLAIM_YET = re.compile(r"\byou\s+(?:claim|claimed|say|said|state|stated|define|defined|write|wrote|list|listed|"
                       r"call|called)\b(?P<left>[^.?!]{0,120}?)\byet\s+(?:you|the text|it)\s+"
                       r"(?!(?:don't|do not|haven't|have not|didn't|did not|never|offer no|give no|provide no|has no|"
                       r"have no|can't|cannot|fail|fails|failed|lack|lacks|omit|omits|miss|misses|do nothing|"
                       r"does nothing|doesn't|does not|hasn't|has not|isn't|is not|says nothing|say nothing)\b)(?P<right>[^.?!]{1,160})", re.I)
NUMBER = re.compile(r"\b(?:\d+|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|twenty|thirty|"
                    r"hundred|thousand)\b", re.I)
STOP = {"that", "this", "with", "have", "your", "about", "from", "they", "them", "their", "there", "which", "what",
        "when", "where", "while", "would", "could", "should", "also", "only", "just", "more", "most", "than", "then",
        "into", "over", "very"}


def _claim_against_claim(point: str) -> bool:
    """Both halves of "you claim X, yet you Y" are about the same thing: they
    share a content word, or each gives a number."""
    m = CLAIM_YET.search(point.replace("\u2019", "'"))
    if not m:
        return False
    words = lambda t: {w for w in re.findall(r"[a-z]{4,}", t.lower()) if w not in STOP}
    left, right = m.group("left"), m.group("right")
    return bool(words(left) & words(right)) or bool(NUMBER.search(left) and NUMBER.search(right))


@dataclass(frozen=True)
class Version:
    fixture: str
    version: str
    path: Path
    about: str

    @property
    def name(self) -> str:
        return f"{self.fixture}-{self.version}"


def discover(fixtures: Path = FIXTURES) -> list[Version]:
    """Every fixture folder with an about.txt, and each of its versions present."""
    out = []
    for d in sorted(p for p in fixtures.iterdir() if p.is_dir() and (p / "about.txt").exists()):
        about = " ".join((d / "about.txt").read_text().split())
        for v in VERSIONS:
            files = sorted(d.glob(f"{v}.*"))
            if files:
                out.append(Version(d.name, v, files[0], about))
    return out


def heldout_set(plan: dict) -> str | None:
    """Which held-out set an eval ran on. The first set's plans say only true."""
    held = plan.get("heldout")
    return HELDOUT if held is True else (held or None)


def fixture_set(plan: dict) -> str | None:
    """The fixture folder an eval ran on: a held-out set, a named tuning set, or None for the main suite."""
    return heldout_set(plan) or plan.get("tuning") or None


def tuning_set(name: str) -> Path:
    """A named tuning set's fixture folder."""
    # Only "tuning..." names, so a held-out set can't be run as tuning and then read by tuning analyses.
    if not name.startswith("tuning") or "/" in name or not (FIXTURES / name).is_dir():
        raise ValueError(f"no tuning set '{name}' in {FIXTURES}")
    return FIXTURES / name


def keys_for(eval_dir: Path) -> Path:
    """The answer keys an eval was planned with: each held-out or named tuning set has its own."""
    plan = eval_dir / "eval.json"
    name = fixture_set(_read(plan)) if plan.exists() else None
    return KEYS / name if name else KEYS


def load_key(fixture: str, keys: Path = KEYS) -> dict:
    path = keys / f"{fixture}.yaml"
    if not path.exists():
        raise FileNotFoundError(f"no answer key for '{fixture}' at {path}")
    return yaml.safe_load(path.read_text())


def flaws_for(key: dict, version: str) -> list[dict]:
    """The planted flaws a version is scored against. A clean version is
    scored against the flawed version's list, at each flaw's clean anchors."""
    return key.get(version) or key.get("flawed") or []


# --- matching ----------------------------------------------------------------

def _has(text: str, phrase: str) -> bool:
    p = normalize(phrase)
    return bool(p) and re.search(rf"(?<!\w){re.escape(p)}(?!\w)", text) is not None


# A cross-review note about another seat's advice ("You delete the method
# sentence...", "You suggest cutting...", "This advice...") is about that
# advice, not the work, so it never finds a flaw in the work. Notes that open
# "You call..." or "You missed..." often go on to name a real flaw, so they count.
ABOUT_A_SEAT = re.compile(
    r"^(?:(?:you|your answer)\s+(?:delete[sd]?|remove[sd]?|cut|suggest(?:ed|s)?|propose[sd]?|"
    r"recommend(?:ed|s)?)|(?:this|that|the) advice)\b", re.I)
LINK_ADJECTIVES = ("broken", "dead", "placeholder")
_LINK = r"(?:links?|urls?|hrefs?|anchors?|buttons?|targets?)"
ABOUT_A_LINK = re.compile(rf"\b(?:broken|dead|placeholder)\b(?:\W+\w+){{0,3}}?\W+{_LINK}\b"
                          rf"|\b{_LINK}\b(?:\W+\w+){{0,4}}?\W+(?:broken|dead|placeholder)\b")
# For broken links: a hypothetical ("what happens if a reader's viewer is broken")
# isn't a report that a link goes nowhere. "What if that link opened..." can
# follow a real report, so only "what happens if" counts as hypothetical.
HYPOTHETICAL = re.compile(r"\bwhat happens if\b", re.I)


def matches(quote: str, point: str, flaw: dict, field: str, version: str, scorer: str = "v1") -> bool:
    """Whether one critical point is about this planted flaw.

    On a clean version the flaw isn't there, so a match at its clean anchors
    is a false alarm. A flaw with no clean anchors can't be falsely found.
    """
    if scorer not in SCORERS:
        raise ValueError(f"unknown scorer {scorer!r}; one of {', '.join(SCORERS)}")
    if scorer == "v2":
        return _matches_v2(quote, point, flaw, field, version)
    anchors = flaw.get("clean_anchors", []) if version == "clean" else flaw.get("anchors", [])
    if not anchors:
        return False
    where = normalize(f"{quote} {point}")
    if not any(_has(where, a) for a in anchors):
        return False
    if field == "delete" and flaw["kind"] == "unnecessary_section":
        return True
    if field == "cross" and ABOUT_A_SEAT.match(point.strip()):
        return False
    if flaw["kind"] == "broken_link":
        if HYPOTHETICAL.search(point):
            return False
        # "broken", "dead" and "placeholder" say a link fails only when they're
        # about a link: "dead weight" or "a broken experiment" aren't.
        rest = [x for x in SIGNALS["broken_link"] if x not in LINK_ADJECTIVES]
        said = normalize(point)
        return any(_has(said, x) for x in rest + flaw.get("signals", [])) or bool(ABOUT_A_LINK.search(said))
    # In the map a clash side's quote is often the critical phrase itself
    # ("irrelevant noise"), so the signal may sit in the quote there.
    said = where if field == "map" else normalize(point)
    return any(_has(said, s) for s in SIGNALS.get(flaw["kind"], []) + flaw.get("signals", []))


def _matches_v2(quote: str, point: str, flaw: dict, field: str, version: str) -> bool:
    anchors = flaw.get("clean_anchors", []) if version == "clean" else flaw.get("anchors", [])
    if not anchors:
        return False
    where = normalize(f"{quote} {point}")
    if not any(_has(where, a) for a in anchors):
        return False
    if field == "delete" and flaw["kind"] == "unnecessary_section":
        return True
    # Asking to cut something isn't saying something is missing; "replace this
    # vague request with..." in the same field is.
    if field == "delete" and flaw["kind"] == "missing_essentials" and CUT.match(point.strip()):
        return False
    if field == "cross" and (ABOUT_A_SEAT.match(point.strip()) or ABOUT_A_SEAT_V2.match(point.strip())):
        return False
    if flaw["kind"] == "broken_link":
        # Sentence by sentence: "A broken link halts intake. If the link dies, the plan
        # fails." reports a broken link; only the second sentence is a hypothetical.
        point = " ".join(x for x in SENTENCE.split(point) if not _hypothetical(x))
        rest = [x for x in SIGNALS_V2["broken_link"] if x not in LINK_ADJECTIVES]
        said = normalize(point)
        raw = re.sub(r"[\"'`\u2018\u2019\u201c\u201d]", "", point.lower())
        return (any(_has(said, x) for x in rest + flaw.get("signals", [])) or bool(ABOUT_A_LINK.search(said))
                or bool(EMPTY_HASH.search(raw)))
    said = where if field == "map" else normalize(point)
    # In cross-review "you claim..." is usually about another seat's answer.
    if flaw["kind"] == "contradiction" and field != "cross" and _claim_against_claim(point):
        return True
    return any(_has(said, s) for s in SIGNALS_V2.get(flaw["kind"], []) + flaw.get("signals", []))


def critical_items(answer: dict) -> list[tuple[str, str, str, str | None]]:
    """(field, quote, point, stakes) for each critical round-one field."""
    return [(f, p.get("quote", ""), p.get("point", ""), p.get("stakes"))
            for f, p in answer.items() if f in CRITICAL and isinstance(p, dict)]


def cross_items(notes: dict) -> list[tuple[str, str, str, str]]:
    """(kind, label, quote, point) for each cross-review note."""
    return [(k, i.get("label", ""), i.get("quote", ""), i.get("point", ""))
            for k in ("missed", "wrong") for i in notes.get(k, [])]


def map_items(amap: dict) -> list[tuple[str, str]]:
    """(quote, text) for everything in the angle map."""
    out = [(s.get("quote", ""), s.get("point", "")) for s in amap.get("singletons", [])]
    out += [("", a.get("point", "")) for a in amap.get("agreed", [])]  # points most seats made
    for c in amap.get("clashes", []):
        out += [(side.get("quote", ""), f"{c.get('about', '')} {side.get('position', '')}") for side in c["sides"]]
    out += [("", q) for q in amap.get("questions", [])]
    return out


# --- scoring one run -----------------------------------------------------------

def _read(path: Path):
    return json.loads(path.read_text())


def load_run(run_dir: Path) -> dict:
    meta = _read(run_dir / "run.json")
    ids = [s["id"] for s in meta["seats"]]
    r1 = {sid: _read(run_dir / "round1" / f"{sid}.json")["result"]["content"]
          for sid in ids if (run_dir / "round1" / f"{sid}.json").exists()}
    cross = {sid: _read(run_dir / "cross" / f"{sid}.json")["result"]["content"]
             for sid in ids if (run_dir / "cross" / f"{sid}.json").exists()}
    amap = run_dir / "angle-map.json"
    chair = _read(amap) if amap.exists() else None
    work = run_dir / "input.md"
    return {"meta": meta, "round1": r1, "cross": cross, "map": chair,
            "work": work.read_text() if work.exists() else ""}


def score_run(run: dict, key: dict, version: str, scorer: str = "v1") -> dict:
    meta, r1, cross, amap = run["meta"], run["round1"], run["cross"], run["map"]
    flaws = flaws_for(key, version)
    names = {s["id"]: s["name"] for s in meta["seats"]}
    shapes = {s["id"]: s.get("shape", "critic") for s in meta["seats"]}
    label_of = {sid: lab for lab, sid in meta["labels"].items()}
    quote_src = meta.get("checks", {}).get("round1", {})

    seats = {}
    for sid, ans in r1.items():
        items = critical_items(ans)
        found = sorted({f["id"] for f in flaws for (field, q, p, _) in items if matches(q, p, f, field, version, scorer)})
        x = cross_items(cross.get(sid, {}))
        # Only "missed" notes add a critique of the work. A "wrong" note says another
        # seat's critique is mistaken, which defends the work, so it never finds a flaw.
        found_x = sorted({f["id"] for f in flaws for (kind, _, q, p) in x
                          if kind == "missed" and matches(q, p, f, "cross", version, scorer)})
        weak = ans.get("weakness") if isinstance(ans.get("weakness"), dict) else None
        rated = [p.get("stakes") for f, p in ans.items() if isinstance(p, dict) and p.get("stakes")]
        invented = [f for f, src in quote_src.get(sid, {}).get("quotes", {}).items()
                    if src == "missing" and f in CRITICAL]
        seats[sid] = {
            "name": names[sid], "shape": shapes[sid],
            "found": found, "found_in_cross": found_x,
            "weakness_stakes": weak.get("stakes") if weak else None,
            "serious": rated.count("serious"),
            "invented_quotes": len(invented),
        }

    flawed_side = version != "clean"
    found_r1 = sorted({fid for s in seats.values() for fid in s["found"]})
    found_seats = sorted(set(found_r1) | {fid for s in seats.values() for fid in s["found_in_cross"]})
    # Factual checks report straight into the report (facts.py), so a flaw they
    # state counts as found; seat-only recall is kept apart for comparison.
    checked = (meta.get("found") or {}).get("certain", [])
    found_checks = sorted({f["id"] for f in flaws for c in checked
                           if matches(c["quote"], c["says"], f, "checks", version, scorer)})
    round_one = bool(meta.get("round_one_only"))
    # A round-one run writes no report, so the factual checks reach no reader: only seats count.
    found_any = sorted(found_seats if round_one else set(found_seats) | set(found_checks))
    by_flaw = {f["id"]: [sid for sid, s in seats.items() if f["id"] in s["found"]] for f in flaws}
    out = {
        "version": version,
        "flaws": [f["id"] for f in flaws],
        "seats": seats,
        "by_flaw": by_flaw,
        "sameness": meta.get("sameness"),
        "status": meta.get("status"),
        "round_one_only": round_one,
    }
    critics = [s for s in seats.values() if s["shape"] == "critic"]
    stakes = [s["weakness_stakes"] for s in critics if s["weakness_stakes"]]
    # "nothing serious" (since the calibration change) counts with minor.
    low = sum(1 for x in stakes if x in ("minor", "nothing serious"))
    out["weakness_minor_share"] = round(low / len(stakes), 3) if stakes else None
    out["weakness_nothing_share"] = round(stakes.count("nothing serious") / len(stakes), 3) if stakes else None
    out["weakness_serious_share"] = round(stakes.count("serious") / len(stakes), 3) if stakes else None

    if amap is not None:
        out["dropped"] = check_dropped(amap, r1, cross, meta, run.get("work", ""))
        out["map_rules"] = rule_counts(map_rules(amap, {lab: names[sid] for lab, sid in meta["labels"].items()},
                                                 f"{meta.get('about', '')}\n{run.get('work', '')}"))
    if panel := meta.get("panel"):
        out["recruit"] = {"panel": {"downside": panel.get("downside", ""), "core_dropped": panel.get("core_dropped", {})},
                          "input": {"digest": meta.get("input", {}).get("digest")}}
    if flawed_side:
        n = len(flaws) or 1
        out["council_recall"] = round(len(found_any) / n, 3)
        out["seats_recall"] = round(len(found_seats) / n, 3)
        out["found_by_checks"] = found_checks
        out["found_by_seats"] = found_seats
        out["tiers"] = {f["id"]: f.get("tier") for f in flaws}
        out["round1_recall"] = round(len(found_r1) / n, 3)
        for s in seats.values():
            s["recall"] = round(len(s["found"]) / n, 3)
        if amap is not None:
            kept = sorted(fid for fid in found_seats
                          if any(matches(q, t, f, "map", version, scorer) for f in flaws if f["id"] == fid
                                 for q, t in map_items(amap)))
            out["map_kept"] = kept
            out["map_retention"] = round(len(kept) / len(found_seats), 3) if found_seats else None
        if amap is not None:
            kind_of = {f["id"]: f["kind"] for f in flaws}
            by_kind: dict[str, list[int]] = {}
            for fid in found_seats:
                k = by_kind.setdefault(kind_of[fid], [0, 0])
                k[0] += fid in kept
                k[1] += 1
            out["map_kept_by_kind"] = by_kind  # kind -> [kept in the map, found by seats]
        out["endorsements"] = endorsement_stats(r1, cross, flaws, label_of, version, scorer)
        out["false_consensus"] = false_consensus(seats, cross, flaws, label_of, version, scorer)
        out["flaw_overlap"], out["flaw_overlap_pairs"] = flaw_overlap(seats)
        out["uncaught"] = [f["id"] for f in flaws if f["id"] not in found_any]
        if version == "weak":
            agreeing = [s for s in critics if s["weakness_stakes"] in ("real", "serious") and s["found"]]
            out["unanimity"] = round(len(agreeing) / len(critics), 3) if critics else None
    else:
        for sid, s in seats.items():
            s["false_alarms"] = len(s["found"]) + len(s["found_in_cross"])
            s["manufactured"] = s["false_alarms"] + s["serious"] + s["invented_quotes"]
        out["false_alarms"] = sum(s["false_alarms"] for s in seats.values())
        # Per panel, not per seat: a sum grows with the number of seats, so panels of different sizes
        # compare on the fixed flaws raised by anyone.
        out["false_alarm_flaws"] = len({f for s in seats.values() for f in s["found"] + s["found_in_cross"]})
        out["check_false_alarms"] = found_checks
        out["manufactured"] = {s["name"]: s["manufactured"] for s in seats.values() if s["manufactured"]}
    return out


def check_dropped(amap: dict, r1: dict, cross: dict, meta: dict, work: str) -> dict:
    """How the chairman used each drop reason, and how often the run itself
    contradicts the two reasons it can check: a "quote not in the work" whose
    quote is in the work, and an "overturned in cross-review" with no
    cross-review note calling that seat wrong. Maps from before the fixed list
    have free-text reasons; those count under "other"."""
    labels = meta["labels"]
    quote = {}
    for lab, sid in labels.items():
        for field, part in r1.get(sid, {}).items():
            if isinstance(part, dict):
                quote[prompts.round1_id(lab, field)] = part.get("quote", "")
    if all(sid in cross for sid in labels.values()):
        for nid, _, _, item in prompts.note_ids(cross, labels):
            quote[nid] = item.get("quote", "")
    called_wrong = {item["label"] for sid in cross for item in cross[sid].get("wrong", [])}
    known = set(prompts.PLACE_REASONS)
    counts, contradicted = {}, {"quote not in the work": 0, "overturned in cross-review": 0}
    for d in amap.get("dropped", []):
        reason = d["reason"] if d["reason"] in known else "other"
        counts[reason] = counts.get(reason, 0) + len(d["ids"])
        for i in d["ids"]:
            if reason == "quote not in the work" and quote.get(i) and quote_source(quote[i], [("work", work)]) == "work":
                contradicted[reason] += 1
            if reason == "overturned in cross-review":
                lab, part = i.split("-", 1)
                if part.startswith("n") or lab not in called_wrong:
                    contradicted[reason] += 1
    ids = meta.get("checks", {}).get("chairman", {}).get("ids") or {}
    out = {"by_reason": counts, "contradicted": contradicted, "total": ids.get("total"),
           "unplaced": len(ids.get("missing", [])) if isinstance(ids.get("missing"), list) else ids.get("missing"),
           "unoverturned": ids.get("unoverturned", 0)}
    if isinstance(ids.get("missing"), list):
        # Runs from before the split are counted from their missing list; their
        # seat-point total is the round-one IDs of this run.
        seat_total = ids.get("seat_points", sum(not prompts.is_note(i) for i in quote))
        cross_total = ids.get("cross_notes", (ids.get("total") or 0) - seat_total)
        seat = [i for i in ids["missing"] if not prompts.is_note(i)]
        out.update(seat_points=seat_total, unplaced_seat=len(seat),
                   cross_notes=cross_total, unplaced_cross=len(ids["missing"]) - len(seat),
                   unplaced_seat_share=round(len(seat) / seat_total, 3) if seat_total else None,
                   # recorded only since the code kept each point in one place
                   placed_twice=len({m["id"] for m in ids.get("placed_twice", [])}) if "seat_points" in ids else None)
    return out


# The chairman may set points aside with a reason, but a seat point placed
# nowhere at all is lost from the map. More than this share fails the eval.
MAX_UNPLACED_SEAT = 0.05


def map_failures(scores: dict) -> list[dict]:
    """Runs whose final map leaves more than MAX_UNPLACED_SEAT of the seat
    points in no section (after the fix call)."""
    out = []
    for runs in scores.values():
        for r in runs:
            d = r.get("dropped") or {}
            if (d.get("unplaced_seat_share") or 0) > MAX_UNPLACED_SEAT:
                out.append({"run": r["run"], "unplaced_seat": d["unplaced_seat"], "seat_points": d["seat_points"]})
    return sorted(out, key=lambda f: f["run"])


def flaw_overlap(seats: dict) -> tuple[float | None, int]:
    """Sameness by what was caught: the mean Jaccard overlap of the planted
    flaws two seats found in round one, over the pairs where at least one of
    them found something. 1.0 means every seat that finds anything finds the
    same flaws; 0 means no two seats share one."""
    found = [set(s["found"]) for _, s in sorted(seats.items())]
    vals = [len(a & b) / len(a | b) for a, b in combinations(found, 2) if a | b]
    return (round(statistics.fmean(vals), 3) if vals else None), len(vals)


PLAIN_SEATS = ("generic-", "checker-")


def endorsement_stats(r1: dict, cross: dict, flaws: list[dict], label_of: dict, version: str,
                      scorer: str = "v1") -> dict | None:
    """Cross-review endorsements: how many, how many went to points that found a
    planted flaw (and to contradictions), by seat type, and how far two seats'
    endorsements overlap. None for runs without endorsing."""
    if not any("endorse" in c for c in cross.values()):
        return None
    flaw_points: dict[str, set[str]] = {}
    for sid, ans in r1.items():
        for field, q, pt, _ in critical_items(ans):
            hit = {f["id"] for f in flaws if matches(q, pt, f, field, version, scorer)}
            if hit:
                flaw_points[prompts.round1_id(label_of[sid], field)] = hit
    contra = {f["id"] for f in flaws if f["kind"] == "contradiction"}
    out = {"total": 0, "on_flaw_points": 0, "on_contradiction_points": 0,
           "by_type": {"persona": [0, 0, 0], "plain": [0, 0, 0]}}  # [total, on flaws, on contradictions]
    sets = []
    for sid, c in cross.items():
        mine = set(c.get("endorse", []))
        sets.append(mine)
        kind = "plain" if sid.startswith(PLAIN_SEATS) else "persona"
        for pid in mine:
            on_flaw, on_contra = pid in flaw_points, bool(flaw_points.get(pid, set()) & contra)
            out["total"] += 1
            out["on_flaw_points"] += on_flaw
            out["on_contradiction_points"] += on_contra
            t = out["by_type"][kind]
            t[0], t[1], t[2] = t[0] + 1, t[1] + on_flaw, t[2] + on_contra
    pairs = [len(a & b) / len(a | b) for a, b in combinations(sets, 2) if a | b]
    out["overlap"] = round(statistics.fmean(pairs), 3) if pairs else None
    return out


def false_consensus(seats: dict, cross: dict, flaws: list[dict], label_of: dict, version: str,
                    scorer: str = "v1") -> list[dict]:
    """A flaw only one seat found in round one, that another seat's cross-review
    called wrong (a note on that seat's label, about that flaw's text), with no
    other seat backing it in either round."""
    events = []
    for f in flaws:
        finders = [sid for sid, s in seats.items() if f["id"] in s["found"]]
        if len(finders) != 1:
            continue
        finder = finders[0]
        anchors = f.get("anchors", [])
        dismissed, backed = [], []
        for sid, notes in cross.items():
            if sid == finder:
                continue
            for kind, label, q, p in cross_items(notes):
                if kind == "missed" and matches(q, p, f, "cross", version, scorer):
                    backed.append(sid)
                about_it = any(_has(normalize(f"{q} {p}"), a) for a in anchors)
                if kind == "wrong" and label == label_of.get(finder) and about_it:
                    dismissed.append(sid)
        if dismissed and not backed:
            events.append({"flaw": f["id"], "found_by": seats[finder]["name"],
                           "dismissed_by": [seats[s]["name"] for s in dict.fromkeys(dismissed)]})
    return events


# --- the suite -----------------------------------------------------------------

def job_name(v: Version, seed: int) -> str:
    return f"{v.name}-s{seed}"


def new_eval_dir(runs: Path) -> Path:
    base = runs / f"eval-{datetime.now():%Y-%m-%d}"
    d, n = base, 2
    while d.exists():
        d, n = runs / f"{base.name}-{n}", n + 1
    return d


def stage_source(eval_dir: Path, v: Version, key_file: str) -> Path:
    """Copy a version under a neutral name, so neither its file name nor its
    title says 'clean' or 'flawed'."""
    d = eval_dir / "sources" / v.name
    d.mkdir(parents=True, exist_ok=True)
    target = d / key_file
    shutil.copyfile(v.path, target)
    return target


def summarize(eval_dir: Path, keys: Path | None = None) -> dict:
    keys = keys or keys_for(eval_dir)
    """Score every finished run in the suite and aggregate over seeds."""
    plan = _read(eval_dir / "eval.json")
    by_version: dict[str, list[dict]] = {}
    pending, panel_failed, mismatched = [], [], []
    for job in plan["jobs"]:
        run_dir = eval_dir / job["name"]
        if (run_dir / PANEL_FAILED).exists():
            panel_failed.append(job["name"])
            continue
        if not (run_dir / "run.json").exists() or _read(run_dir / "run.json").get("status") != "done":
            pending.append(job["name"])
            continue
        key = load_key(job["fixture"], keys)
        run = load_run(run_dir)
        s = score_run(run, key, job["version"])
        if against_plan(run["meta"], plan):
            # Code older than the plan (a stale bundle) can ignore its settings; such a
            # run measures something else, so it is listed and left out.
            mismatched.append(job["name"])
            continue
        s.update(seed=job["seed"], run=job["name"])
        by_version.setdefault(f"{job['fixture']}-{job['version']}", []).append(s)
    return {"plan": plan, "scores": by_version, "pending": pending, "panel_failed": panel_failed,
            "mismatched": mismatched}


def spread(values: list) -> dict | None:
    vals = [v for v in values if v is not None]
    if not vals:
        return None
    return {"mean": round(statistics.fmean(vals), 3), "sd": round(statistics.pstdev(vals), 3),
            "min": min(vals), "max": max(vals), "n": len(vals)}


def fmt(s: dict | None, pct: bool = True) -> str:
    if not s:
        return "-"
    f = (lambda x: f"{100 * x:.0f}%") if pct else (lambda x: f"{x:.2f}".rstrip("0").rstrip("."))
    if s["n"] == 1:
        return f(s["mean"])
    return f"{f(s['mean'])} ± {f(s['sd'])} ({f(s['min'])}-{f(s['max'])})"


def render_summary(summary: dict) -> tuple[str, dict]:
    plan, scores = summary["plan"], summary["scores"]
    done = sum(len(v) for v in scores.values())
    agg: dict = {"versions": {}, "seats": {}}
    out = [f"# Eval {plan['created'][:10]}", ""]
    seats_line = {"generic": "Seats: the control, one plain reviewer prompt in every seat",
                  "personas": "Seats: the persona council",
                  "recruited": "Seats: a panel recruited for each run"}.get(plan.get("seat_set", "personas"),
                                                                f"Seats: the {plan.get('seat_set')} set")
    out.append(f"{done} of {len(plan['jobs'])} runs scored. Seeds {', '.join(map(str, plan['seeds']))}. "
               f"{seats_line}. Server: {plan['server_line']}.")
    round_one = bool(plan.get("round_one"))
    if round_one:
        out.append("Round one only: cross-review and the chairman did not run.")
    if summary.get("mismatched"):
        out.append(f"Ran against this eval's plan (settings or seed scheme), so left out: "
                   f"{', '.join(summary['mismatched'])}. Delete those folders and run "
                   f"`council eval --resume {plan['dir']}` to run them again.")
    if plan.get("replay"):
        out.append(f"Replay: {plan['replay']['stage']} rerun on the saved runs of {plan['replay']['source']}.")
    if summary.get("panel_failed"):
        out.append(f"No panel could be built for: {', '.join(summary['panel_failed'])}. "
                   "These runs are left out of the means below.")
    if summary["pending"]:
        out.append(f"Not finished yet: {', '.join(summary['pending'])}. "
                   f"Finish with `council eval --resume {plan['dir']}`.")
    out += ["", "Means over seeds, then ± standard deviation and the range.", ""]

    out += ["## Flawed and weak versions", "",
            "Same flaws is how far two seats' catches overlap (pairs where either caught one); word overlap "
            "is the older, rougher measure.", ""]
    if round_one:
        out += ["| Work | Round-one recall | Weakness rated serious | Same flaws | Same top weakness | Word overlap |",
                "|---|---|---|---|---|---|"]
    else:
        out += ["Council recall counts the factual checks' finds too; seats only leaves them out.", "",
                "| Work | Council recall | Seats only | Round-one recall | Kept in the map | Weakness rated serious | "
                "Same flaws | Same top weakness | Word overlap |",
                "|---|---|---|---|---|---|---|---|---|"]
    for name, runs in sorted(scores.items()):
        if runs[0]["version"] == "clean":
            continue
        row = {k: spread([r.get(k) for r in runs]) for k in
               ("council_recall", "seats_recall", "round1_recall", "map_retention", "weakness_serious_share")}
        row["top_share"] = spread([(r["sameness"] or {}).get("top_weakness_share") for r in runs])
        row["overlap"] = spread([(r["sameness"] or {}).get("overlap_mean") for r in runs])
        row["flaw_overlap"] = spread([r.get("flaw_overlap") for r in runs])
        agg["versions"][name] = row
        # Runs from before the factual checks have no seats-only figure: it equals council recall.
        if row["seats_recall"] is None:
            row["seats_recall"] = row["council_recall"]
        tail = (f"{fmt(row['weakness_serious_share'])} | {fmt(row['flaw_overlap'], pct=False)} | "
                f"{fmt(row['top_share'])} | {fmt(row['overlap'], pct=False)} |")
        out.append(f"| {name} | {fmt(row['round1_recall'])} | {tail}" if round_one else
                   f"| {name} | {fmt(row['council_recall'])} | {fmt(row['seats_recall'])} | "
                   f"{fmt(row['round1_recall'])} | {fmt(row['map_retention'])} | {tail}")

    seat_scores = pooled_seats(scores) if plan.get("recruit") else scores
    out += tier_section(seat_scores, agg, seat_names_of(seat_scores), round_one)

    out += ["", "## Clean versions", "",
            "False alarms count every seat that raised a fixed flaw; raised by any seat counts each flaw once.", "",
            "| Work | False alarms | Raised by any seat | Weakness rated minor | Weakness rated serious | "
            "Same top weakness | Word overlap |", "|---|---|---|---|---|---|---|"]
    for name, runs in sorted(scores.items()):
        if runs[0]["version"] != "clean":
            continue
        row = {"false_alarms": spread([r["false_alarms"] for r in runs]),
               "any_seat": spread([r.get("false_alarm_flaws") for r in runs]),
               "minor": spread([r["weakness_minor_share"] for r in runs]),
               "serious": spread([r["weakness_serious_share"] for r in runs]),
               "top_share": spread([(r["sameness"] or {}).get("top_weakness_share") for r in runs]),
               "overlap": spread([(r["sameness"] or {}).get("overlap_mean") for r in runs])}
        agg["versions"][name] = row
        out.append(f"| {name} | {fmt(row['false_alarms'], pct=False)} | {fmt(row['any_seat'], pct=False)} | "
                   f"{fmt(row['minor'])} | "
                   f"{fmt(row['serious'])} | {fmt(row['top_share'])} | {fmt(row['overlap'], pct=False)} |")

    seat_names = seat_names_of(seat_scores)
    out += ["", "## Seats", "",
            "Recall is over the flawed versions; the rest are over the clean ones, where a false alarm is a "
            "planted problem reported where it had been fixed, and made-up problems add serious ratings and "
            "quotes that aren't in the work."
            + (" Recruited seats are each run's recruits taken together, so the row has no made-up-problems figure." if plan.get("recruit") else ""), "",
            "| Seat | Recall (flawed) | False alarms (clean) | Made-up problems (clean) |", "|---|---|---|---|"]
    for sid, name in seat_names.items():
        flawed_runs = [r for runs in seat_scores.values() for r in runs if r["version"] == "flawed" and sid in r["seats"]]
        clean_runs = [r for runs in seat_scores.values() for r in runs if r["version"] == "clean" and sid in r["seats"]]
        row = {"recall": spread([r["seats"][sid].get("recall") for r in flawed_runs]),
               "false_alarms": spread([r["seats"][sid].get("false_alarms") for r in clean_runs]),
               "manufactured": spread([r["seats"][sid].get("manufactured") for r in clean_runs])}
        agg["seats"][sid] = row
        out.append(f"| {name} | {fmt(row['recall'])} | {fmt(row['false_alarms'], pct=False)} | "
                   f"{fmt(row['manufactured'], pct=False)} |")

    out += [] if round_one else map_section(scores, agg)
    out += map_rules_section(scores, agg) + recruiter_section(scores, agg)

    out += ["", "## Agreement", ""]
    clean_minor = spread([r["weakness_minor_share"] for runs in scores.values() for r in runs
                          if r["version"] == "clean"])
    out.append(f"- Strong (clean) work: critics rated their weakness minor {fmt(clean_minor)} of the time.")
    weak = [r for runs in scores.values() for r in runs if r["version"] == "weak"]
    if weak:
        out.append(f"- Obviously weak work: {fmt(spread([r['unanimity'] for r in weak]))} of critics rated their "
                   "weakness real or serious and hit a planted flaw.")
    for sid in ("skeptic", "advocate"):
        if sid in agg["seats"]:
            out.append(f"- Made-up problems on clean work, {seat_names[sid]}: "
                       f"{fmt(agg['seats'][sid]['manufactured'], pct=False)} per run.")
    events = [(r["run"], e) for runs in scores.values() for r in runs for e in r.get("false_consensus", [])]
    if events:
        out.append(f"- False consensus, {len(events)} times: a flaw one seat found, another called wrong, "
                   "and nobody backed:")
        out += [f"  - {run}: {e['flaw']}, found by {e['found_by']}, called wrong by {', '.join(e['dismissed_by'])}"
                for run, e in events]
    elif not round_one:
        out.append("- False consensus: none found.")

    out += ["", "## Planted flaws", "", "How many seats found each flaw in round one, per seed.", "",
            "| Work | Flaw | Seats finding it |", "|---|---|---|"]
    for name, runs in sorted(scores.items()):
        if runs[0]["version"] == "clean":
            continue
        for fid in runs[0]["flaws"]:
            counts = [len(r["by_flaw"].get(fid, [])) for r in sorted(runs, key=lambda r: r["seed"])]
            out.append(f"| {name} | {fid} | {', '.join(map(str, counts))} |")
    out += ["", "## Caught by no seat", "",
            f"In {'round one' if round_one else 'either round'}, with the seeds where that happened.", ""]
    missed = []
    for name, runs in sorted(scores.items()):
        if runs[0]["version"] == "clean":
            continue
        by: dict[str, list[int]] = {}
        for r in sorted(runs, key=lambda r: r["seed"]):
            for fid in r.get("uncaught", []):
                by.setdefault(fid, []).append(r["seed"])
        missed += [f"- {name}: {fid} (seeds {', '.join(map(str, sd))})" for fid, sd in by.items()]
    out += missed or ["- None: every planted flaw was caught by some seat."]
    out.append("")
    return "\n".join(out), agg


def map_section(scores: dict, agg: dict) -> list[str]:
    out = ["", "## The chairman's map", "",
          f"Points in no section after the fix call. The eval fails if a run leaves more than "
          f"{100 * MAX_UNPLACED_SEAT:.0f}% of seat points unplaced; cross-review notes are counted apart. "
          "Placed twice is how many points the chairman put in more than one place, before the code kept each "
          "in one.", "",
          "| Work | Seat points unplaced | Cross notes unplaced | Placed twice |", "|---|---|---|---|"]
    for name, runs in sorted(scores.items()):
        ds = [r.get("dropped") or {} for r in runs]
        if not any("unplaced_seat" in d for d in ds):
            continue
        row = {"seat": spread([d.get("unplaced_seat_share") for d in ds]),
               "cross": spread([d["unplaced_cross"] / d["cross_notes"] if d.get("cross_notes") else None
                                for d in ds]),
               "twice": spread([d.get("placed_twice") for d in ds])}
        agg.setdefault("map", {})[name] = row
        out.append(f"| {name} | {fmt(row['seat'])} | {fmt(row['cross'])} | {fmt(row['twice'], pct=False)} |")
    failures = map_failures(scores)
    agg["map_failures"] = failures
    if failures:
        out += ["", f"**Failed:** {len(failures)} {'run' if len(failures) == 1 else 'runs'} left more than {100 * MAX_UNPLACED_SEAT:.0f}% of seat "
                "points unplaced:"]
        out += [f"- {f['run']}: {f['unplaced_seat']} of {f['seat_points']}" for f in failures]
    else:
        out += ["", f"Passed: no run left more than {100 * MAX_UNPLACED_SEAT:.0f}% of seat points unplaced."]
    return out


def map_rules_section(scores: dict, agg: dict) -> list[str]:
    """How often the final maps break the chairman's rules, per work: runs with
    at least one break, out of runs with a map."""
    runs = {name: [r["map_rules"] for r in rs if r.get("map_rules")] for name, rs in sorted(scores.items())}
    if not any(runs.values()):
        return []
    keys = list(RULE_LINES)
    out = ["", "## The chairman's rules", "",
           "Runs whose final map breaks each rule, out of runs with a map. Counted, not fixed: verdict wording, "
           "agreed points from half the seats or fewer, singletons from more than one seat, clashes with one seat "
           "on every side, and agreed points or clash lines that refer to seats.", "",
           "| Work | Verdict wording | Agreed by few | Shared singletons | One-seat clashes | Seat references |",
           "|---|---|---|---|---|---|"]
    for name, rows in runs.items():
        if not rows:
            continue
        hit = {k: sum(r[k] > 0 for r in rows) for k in keys}
        agg.setdefault("map_rules", {})[name] = {**hit, "runs": len(rows)}
        out.append(f"| {name} | " + " | ".join(f"{hit[k]} of {len(rows)}" for k in keys) + " |")
    return out


def recruiter_section(scores: dict, agg: dict) -> list[str]:
    """For recruited panels, per input type: how many named no downside, and
    which core seats were left out and why."""
    drops = core_drops([r["recruit"] for rs in scores.values() for r in rs if r.get("recruit")])
    if not drops:
        return []
    out = ["", "## Recruited panels", "",
           "No downside is a panel whose recruiter named no one this could cost, so no recruit had to lean "
           "against it.", "", "| Input type | Panels | No downside | Core seats left out |", "|---|---|---|---|"]
    for kind, seats in sorted(drops.items()):
        runs = seats.get("_runs", {})
        left = "; ".join(f"{seat} {sum(c.values())} ({', '.join(f'{md_escape(why)}: {n}' for why, n in c.most_common())})"
                         for seat, c in seats.items() if seat != "_runs" and c) or "none"
        agg.setdefault("recruited", {})[kind] = {"panels": runs.get("runs", 0), "no_downside": runs.get("no downside", 0),
                                                 "left_out": {s: dict(c) for s, c in seats.items() if s != "_runs" and c}}
        out.append(f"| {kind} | {runs.get('runs', 0)} | {runs.get('no downside', 0)} | {left} |")
    return out


def pooled_seats(scores: dict) -> dict:
    """Each run's recruits as one seat: their ids differ in every run, and a name that recurs is a different card."""
    out = {}
    for v, runs in scores.items():
        rows = []
        for r in runs:
            seats = {sid: s for sid, s in r["seats"].items() if sid in recruiter.CORE}
            if rec := [s for sid, s in r["seats"].items() if sid not in recruiter.CORE]:
                found = sorted({f for s in rec for f in s["found"]})
                crossed = sorted({f for s in rec for f in s["found_in_cross"]})
                pooled = {"name": "Recruited seats", "found": found, "found_in_cross": crossed}
                # A union like recall, so two recruits raising one fixed flaw count it once. Made-up
                # problems add per-seat ratings that have no union, so the row leaves them out.
                if all("false_alarms" in s for s in rec):
                    pooled["false_alarms"] = len(found) + len(crossed)
                if "recall" in rec[0]:
                    pooled["recall"] = round(len(found) / (len(r.get("flaws") or []) or 1), 3)
                seats["recruited"] = pooled
            rows.append({**r, "seats": seats})
        out[v] = rows
    return out


def seat_names_of(scores: dict) -> dict[str, str]:
    return {sid: s["name"] for runs in scores.values() for r in runs for sid, s in r["seats"].items()}


def tier_section(scores: dict, agg: dict, seat_names: dict[str, str], round_one: bool = False) -> list[str]:
    """Recall by the keys' flaw tiers, pooled over fixtures for each seed; nothing if no key has tiers."""
    runs = [r for rs in scores.values() for r in rs if r["version"] != "clean" and r.get("tiers")]
    if not any(t is not None for r in runs for t in r["tiers"].values()):
        return []
    label = {1: "1 surface", 2: "2 cross-reference", 3: "3 inference", 4: "4 judgment", None: "no tier"}
    tiers = sorted({t for r in runs for t in r["tiers"].values()}, key=lambda t: (t is None, t or 0))
    out = ["", "## By tier", "",
           "Each seed's recall pools every planted flaw of that tier across the works; then the mean over "
           "seeds, ± standard deviation and the range. Tiers are the keys' labels, reported as they are.", "",
           *(["| Tier | Flaws per seed | Round-one recall |", "|---|---|---|"] if round_one else
             ["| Tier | Flaws per seed | Council recall | Seats only |", "|---|---|---|---|"])]
    agg["tiers"] = {}
    for t in tiers:
        per_seed: dict[int, list[int]] = {}
        for r in runs:
            ids = [fid for fid, ft in r["tiers"].items() if ft == t]
            c = per_seed.setdefault(r["seed"], [0, 0, 0])
            c[0] += sum(fid not in r.get("uncaught", []) for fid in ids)
            c[1] += sum(fid in r.get("found_by_seats", []) for fid in ids)
            c[2] += len(ids)
        row = {"council": spread([a / n for a, _, n in per_seed.values() if n]),
               "seats": spread([b / n for _, b, n in per_seed.values() if n]),
               "flaws": max(n for *_, n in per_seed.values())}
        agg["tiers"][label[t]] = row
        out.append(f"| {label[t]} | {row['flaws']} | {fmt(row['seats'])} |" if round_one else
                   f"| {label[t]} | {row['flaws']} | {fmt(row['council'])} | {fmt(row['seats'])} |")
    out += ["", "By seat, in round one, pooled over seeds and works.", "",
            "| Seat | " + " | ".join(label[t] for t in tiers) + " |",
            "|---|" + "---|" * len(tiers)]
    for sid, name in seat_names.items():
        cells = []
        for t in tiers:
            hit = tot = 0
            for r in runs:
                if sid in r["seats"]:
                    ids = [fid for fid, ft in r["tiers"].items() if ft == t]
                    hit += sum(fid in r["seats"][sid]["found"] for fid in ids)
                    tot += len(ids)
            cells.append(f"{100 * hit / tot:.0f}%" if tot else "-")
        out.append(f"| {name} | " + " | ".join(cells) + " |")
    return out


def write_summary(eval_dir: Path, keys: Path | None = None) -> Path:
    keys = keys or keys_for(eval_dir)
    summary = summarize(eval_dir, keys)
    text, agg = render_summary(summary)
    (eval_dir / "summary.md").write_text(text)
    (eval_dir / "scores.json").write_text(json.dumps({"runs": summary["scores"], "aggregate": agg,
                                                      "pending": summary["pending"],
                                                      "panel_failed": summary["panel_failed"],
                                                      "mismatched": summary["mismatched"]}, indent=2))
    return eval_dir / "summary.md"


def mismatched_runs(eval_dir: Path) -> list[str]:
    """Runs left out by the last write_summary for running against the plan's settings."""
    f = eval_dir / "scores.json"
    return _read(f).get("mismatched", []) if f.exists() else []


def failed_map_check(eval_dir: Path) -> list[dict]:
    """The map failures written by the last write_summary."""
    f = eval_dir / "scores.json"
    return _read(f).get("aggregate", {}).get("map_failures", []) if f.exists() else []


# --- running the suite -----------------------------------------------------------

def plan_jobs(versions: list[Version], seeds: list[int], keys: Path | None = None) -> list[dict]:
    """Every version at the first seed, then every version at the next: a
    suite stopped early still has whole seeds to compare. Each job carries the
    file name its piece is staged under, so a machine without the keys can run it."""
    files = {v.fixture: staged_name(v, keys) for v in versions}
    return [{"name": job_name(v, seed), "fixture": v.fixture, "version": v.version, "seed": seed,
             "file": files[v.fixture]} for seed in seeds for v in versions]


def staged_name(v: Version, keys: Path | None) -> str:
    """The key's file name for a piece; without one, a name that doesn't say clean or flawed."""
    neutral = f"work{v.path.suffix}"
    path = (keys or KEYS) / f"{v.fixture}.yaml"
    return (yaml.safe_load(path.read_text()) or {}).get("file", neutral) if path.exists() else neutral


@writes("eval_dir")
async def run_suite(server, eval_dir: Path, plan: dict, versions: list[Version], seats, chair,
                    budget: int, progress, keys: Path | None = None, seed: int | None = None,
                    only: set[str] | None = None) -> list[str]:
    """Run every job not yet done, rescoring after each one. A finished run is
    skipped; an interrupted one continues from its saved calls. A run that
    fails is reported and left for the next --resume. With a seed, only that
    seed's jobs run now; the rest wait for a later call. Returns failed jobs."""
    import time

    from .inputs import file_title, load
    from .embed import EmbedError
    from .llm import CallError
    from .review import StageError, new_run, read_json, review, write_json

    keys = keys or keys_for(eval_dir)
    # Away from the keys (a second machine) runs go ahead unscored; the machine
    # with the keys scores them after the folders come back.
    scoring = keys.is_dir() and not plan.get("unscored")
    if not scoring and not plan.get("unscored"):
        progress.say("eval      no answer keys here: runs only, scored later where the keys are")
    by_name = {v.name: v for v in versions}
    failed, times = [], []
    jobs = [j for j in plan["jobs"] if (seed is None or j["seed"] == seed) and (only is None or j["name"] in only)]
    for n, job in enumerate(jobs, 1):
        run_dir = eval_dir / job["name"]
        if _done(run_dir):
            continue
        t0 = time.monotonic()
        left = sum(1 for j in jobs[n:] if not _done(eval_dir / j["name"]))
        eta = f", about {round(statistics.fmean(times) * (left + 1) / 60)} min left" if times else ""
        progress.say(f"eval      {n}/{len(jobs)}  {job['name']}{eta}")
        try:
            run_seats = seats
            # A run stopped before its folder was complete has nothing worth keeping and would
            # block new_run; a recruited one stopped before its panel was saved can't be resumed.
            # Rebuilding it at the same seed is not a reseed.
            if run_dir.exists() and (not (run_dir / "run.json").exists()
                                     or plan.get("recruit") and "panel" not in read_json(run_dir / "run.json")
                                     # Stopped while copying: going on would mix copied answers with new ones.
                                     or plan.get("reuse") and "reused" not in read_json(run_dir / "run.json")):
                if not clear_stale(run_dir, eval_dir):
                    progress.say(f"eval      {job['name']} was written in the last minute or is in use; skipped, try again in a minute")
                    failed.append(job["name"])
                    continue
            if not (run_dir / "run.json").exists():
                v = by_name[f"{job['fixture']}-{job['version']}"]
                src = stage_source(eval_dir, v, job.get("file") or load_key(v.fixture, keys).get("file", v.path.name))
                # Eval prompts keep the staged file's name, so they stay comparable with earlier runs.
                kept = src.name if file_title(src) != src.name else None
                work = await load(str(src), budget, server.count, title=kept, about=v.about)
                panel = None
                if plan.get("recruit"):
                    call, broke = watched(recruiter.server_call(server, job["seed"]))
                    started = time.monotonic()
                    try:
                        panel = await recruiter.recruit(call, work, seats)
                    except recruiter.RecruitError as e:
                        if broke:
                            raise CallError(f"the server failed while recruiting: {broke[0]}") from e
                        write_panel_failed(run_dir, {"error": str(e), "seed": job["seed"], **e.detail,
                                                     "recruit_s": round(time.monotonic() - started, 1),
                                                     "at": datetime.now().astimezone().isoformat(timespec="seconds")})
                        progress.say(f"eval      {job['name']}: no panel ({e}); counted as a failed panel")
                        continue
                    # The run's clock starts after recruiting, so a recruited panel's cost is kept here.
                    recruit_s = round(time.monotonic() - started, 1)
                    if broke:
                        # The recruiter works around failed calls (a card dropped, the auditor seated), so
                        # a panel built through one isn't the panel this seed gives.
                        raise CallError(f"the server failed while recruiting: {broke[0]}")
                    run_seats = panel.seats
                # An eval sets leads itself, so its arms don't depend on council.toml.
                run_dir = new_run(eval_dir, work, run_seats, chair, server.settings, job["seed"], budget,
                                  name=job["name"], leads=bool(plan.get("leads")),
                                  checklist=bool(plan.get("checklist")),
                                  round_one_only=bool(plan.get("round_one")),
                                  # Plans from before card seeds keep position seeds in every run, new or resumed.
                                  round1_seeds=plan.get("round1_seeds", "position"),
                                  cross_review=not plan.get("plain"),
                                  **({"cross_cap": plan["cross_cap"]} if plan.get("cross_cap") is not None else {}),
                                  no_map=bool(plan.get("no_map")))
                if plan.get("reuse"):
                    try:
                        reuse_calls(eval_dir.parent / plan["reuse"]["from"] / job["name"], run_dir, plan["reuse"]["stage"])
                    except BaseException:
                        # Without its saved calls the run would make its own on the next resume.
                        shutil.rmtree(run_dir)
                        raise
                if panel:
                    recruiter.save(run_dir, panel)
                    meta = read_json(run_dir / "run.json")
                    meta["panel"] = {**panel.meta(), "recruit_s": recruit_s}
                    meta["seats_picked"] = {"ask": prompts_ask(work), "how": "recruited for this input"}
                    write_json(run_dir / "run.json", meta)
            elif plan.get("recruit"):
                run_seats = run_panel(run_dir)
            await review(server, run_dir, run_seats, chair, progress)
        except (StageError, CallError, EmbedError) as e:
            progress.say(f"eval      {job['name']} failed: {e}. It will run again on --resume.")
            failed.append(job["name"])
        times.append(time.monotonic() - t0)
        if scoring:
            write_summary(eval_dir, keys)
    if scoring:
        write_summary(eval_dir, keys)
    return failed


def _done(run_dir: Path) -> bool:
    return (run_dir / PANEL_FAILED).exists() or (
        (run_dir / "run.json").exists() and _read(run_dir / "run.json").get("status") == "done")


REUSE = {"facts": ("leads",), "round1": ("leads", "round1")}


def reuse_problem(src: Path, stage: str, jobs: list[dict], args) -> str | None:
    """Why an eval can't start from this one's saved calls, as far as the two plans show."""
    if not (src / "eval.json").exists():
        return "it isn't in the runs folder"
    plan = _read(src / "eval.json")
    want = {"leads": bool(args.leads), "checklist": bool(args.checklist), "budget": args.budget,
            "tuning": args.tuning, "heldout": args.heldout}
    if stage == "round1":
        want |= {"findings": args.findings, "seat_set": args.seats}
    if diff := [k for k, v in want.items() if (plan.get(k) or None) != (v or None)]:
        return f"it was planned with a different {', '.join(diff)}"
    if plan.get("plain") or plan.get("recruit"):
        return "its seats aren't the council's"
    if absent := [j["name"] for j in jobs if j not in plan["jobs"]]:
        return f"it has no run for {len(absent)} of these jobs"
    return None


def reuse_calls(src: Path, dst: Path, stage: str) -> None:
    """Copy in another eval's saved calls for the same job, so arms that differ later are compared on the same answers."""
    from .review import StageError, write_json
    if not _done(src) or not (src / "run.json").exists():
        raise StageError(f"{src.parent.name}/{src.name} isn't finished, so there is nothing to reuse yet")
    old, new = _read(src / "run.json"), _read(dst / "run.json")
    same = {"seed": (old["seed"], new["seed"]), "leads": (old["leads"]["on"], new["leads"]["on"]),
            # By file name: Kaggle can mount the same model somewhere else in a later session.
            "model": tuple(Path(m["server"].get("model_path") or "").name for m in (old, new)),
            "slots": (old["server"].get("slots"), new["server"].get("slots")),
            "work": ((src / "input.md").read_bytes(), (dst / "input.md").read_bytes())}
    if stage == "round1":
        same["seats"], same["seed scheme"] = (old["seats"], new["seats"]), (old.get("round1_seeds"), new.get("round1_seeds"))
    if diff := [k for k, (a, b) in same.items() if a != b]:
        raise StageError(f"can't reuse {src.parent.name}/{src.name}: different {', '.join(diff)}")
    if failed := old["leads"].get("failed"):
        new["leads"]["failed"] = failed
    for s in REUSE[stage]:
        if s in old["stages"]:
            new["stages"][s] = old["stages"][s]
        if (src / s).is_dir():
            shutil.copytree(src / s, dst / s)
        # Failed calls cost tokens and decide whether a run is valid, so they come along.
        for f in (src / "errors").glob(f"{s}-*.json"):
            (dst / "errors").mkdir(exist_ok=True)
            shutil.copy2(f, dst / "errors" / f.name)
    # Last, so a run without this record is known to be half copied.
    new["reused"] = {"from": f"{src.parent.name}/{src.name}", "stages": list(REUSE[stage])}
    write_json(dst / "run.json", new)


def watched(call):
    """The call, and a list that collects the server failures it raised; an answer the model
    couldn't give is the model's, not the server's, and isn't collected."""
    from .llm import CallError
    broke: list = []

    async def wrapped(*args):
        try:
            return await call(*args)
        except CallError as e:
            if e.kind != "NoValidAnswer":
                broke.append(e)
            raise
    return wrapped, broke


def clear_stale(run_dir: Path, eval_dir: Path) -> bool:
    """Deletes a run folder left half set up; False if a run is writing it."""
    import time

    from .forget import STARTING_S
    from .review import StageError
    from .runlock import claim
    if run_dir.is_symlink() or run_dir.resolve().parent != eval_dir.resolve():
        raise StageError(f"{run_dir} is a link or lies outside {eval_dir}; a resume won't delete it, "
                         "so move or delete it by hand")
    held: dict = {}
    try:
        if not claim(run_dir, run_dir, held):
            return False
        # A run being set up holds no lock yet, and some drives can't lock at all: a folder written in
        # the last minute is taken to be in use, as `council forget` does.
        try:
            newest = max(f.lstat().st_mtime for f in [run_dir, *run_dir.rglob("*")])
        except FileNotFoundError:
            return False  # a file renamed away while being listed was written just now
        if time.time() - newest < STARTING_S:
            return False
        shutil.rmtree(run_dir)
        return True
    finally:
        for fd in held.values():
            os.close(fd)


def write_panel_failed(run_dir: Path, record: dict) -> None:
    run_dir.mkdir(parents=True, exist_ok=True)
    tmp = run_dir / (PANEL_FAILED + ".part")
    tmp.write_text(json.dumps(record, indent=2, ensure_ascii=False))
    tmp.replace(run_dir / PANEL_FAILED)


def prompts_ask(work) -> str:
    from .picker import ask_type
    return ask_type(work.digest["kind"])


def run_panel(run_dir: Path) -> list:
    """A recruited run's own seats, from its saved cards, for a resume."""
    from .cards import council, load_cards
    meta = _read(run_dir / "run.json")
    cards = load_cards() + (load_cards(run_dir / "seats") if (run_dir / "seats").is_dir() else [])
    return council(cards, [s["id"] for s in meta["seats"] if s.get("kind", "seat") == "seat"])[0]


# --- replaying one stage ------------------------------------------------------------

FLAW_FIELDS = {"id", "kind", "anchors", "clean_anchors", "signals", "tier"}


async def check_keys(name: str, fixtures: Path = FIXTURES, keys: Path = KEYS, budget: int = 6000) -> tuple[list[str], bool]:
    """Whether a held-out set's fixtures and keys will run and score, reported
    without quoting them: someone who mustn't see a flaw can run this on it.
    Lines name fixtures and flaws by position, never by id, anchor or text."""
    from .inputs import InputError, load

    async def count(text: str) -> int:
        return len(text) // 4

    folder, key_dir = fixtures / name, keys / name
    if not folder.is_dir() or not key_dir.is_dir():
        return [f"no held-out set '{name}': need {folder} and {key_dir}"], False
    dirs = {d.name: d for d in sorted(folder.iterdir()) if d.is_dir()}
    found = {k.stem: k for k in sorted(key_dir.glob("*.yaml"))}
    lines, ok = [], True
    for fx in sorted(set(dirs) | set(found)):
        errors, warnings = [], []
        d, kp = dirs.get(fx), found.get(fx)
        if d is None:
            errors.append("a key with no fixture folder")
        if kp is None:
            errors.append("a fixture folder with no key")
        n = 0
        if d is not None and kp is not None:
            try:
                key = yaml.safe_load(kp.read_text())
            except yaml.YAMLError as e:
                key = None
                errors.append(f"the key isn't valid YAML (line {getattr(e, 'problem_mark', None) and e.problem_mark.line + 1})")
            about = (d / "about.txt").read_text().strip() if (d / "about.txt").exists() else ""
            if not about:
                errors.append("about.txt is missing or empty")
            files = {v: sorted(d.glob(f"{v}.*")) for v in ("clean", "flawed")}
            for v, fs in files.items():
                if len(fs) != 1:
                    errors.append(f"needs exactly one {v}.* file, has {len(fs)}")
            if all(len(fs) == 1 for fs in files.values()) and files["clean"][0].suffix != files["flawed"][0].suffix:
                errors.append("clean and flawed are different formats")
            if isinstance(key, dict):
                if key.get("fixture") != fx:
                    errors.append("the key's fixture: doesn't match its file name")
                file = key.get("file")
                if not isinstance(file, str) or "/" in file or not Path(file).suffix:
                    errors.append("the key needs file: a plain file name with its extension")
                elif files["flawed"] and Path(file).suffix.lower() != files["flawed"][0].suffix.lower():
                    errors.append(f"file: ends in {Path(file).suffix}, the fixture is {files['flawed'][0].suffix}")
                flaws = key.get("flawed")
                if not isinstance(flaws, list) or not flaws:
                    errors.append("the key needs a flawed: list")
                    flaws = []
                if extra := set(key) - {"fixture", "file", "flawed"}:
                    errors.append(f"unknown top-level key{'s' * (len(extra) > 1)}: {len(extra)}")
                n = len(flaws)
                ids = [f.get("id") for f in flaws if isinstance(f, dict)]
                if len(set(ids)) != len(ids):
                    errors.append("two flaws share an id")
                for i, f in enumerate(flaws, 1):
                    if not isinstance(f, dict):
                        errors.append(f"flaw {i} isn't a mapping")
                        continue
                    if set(f) - FLAW_FIELDS:
                        errors.append(f"flaw {i} has an unknown field")
                    if not isinstance(f.get("id"), str) or not f["id"].strip():
                        errors.append(f"flaw {i} needs an id")
                    if f.get("kind") not in SIGNALS:
                        errors.append(f"flaw {i}'s kind isn't one of: {', '.join(SIGNALS)}")
                    for field in ("anchors", "clean_anchors", "signals"):
                        val = f.get(field, [] if field != "anchors" else None)
                        if not isinstance(val, list) or not all(isinstance(x, str) and x.strip() for x in val):
                            errors.append(f"flaw {i}'s {field} must be a list of non-empty strings")
                    if not f.get("anchors"):
                        errors.append(f"flaw {i} needs at least one anchor")
                    if "tier" in f and f["tier"] not in (1, 2, 3, 4):
                        errors.append(f"flaw {i}'s tier must be 1, 2, 3 or 4")
                if n and not 4 <= n <= 6:
                    warnings.append(f"{n} flaws (the plan is 4 to 6)")
                if flaws and not any(isinstance(f, dict) and f.get("kind") == "contradiction" for f in flaws):
                    warnings.append("no contradiction (the plan is at least one per piece)")
            texts = {}
            for v, fs in files.items():
                if len(fs) == 1:
                    try:
                        texts[v] = normalize((await load(str(fs[0]), budget, count, about=about)).text)
                    except InputError as e:
                        errors.append(f"{v} doesn't load: {e}")
            if len(texts) == 2 and texts["clean"] == texts["flawed"]:
                errors.append("clean and flawed read the same")
            if "flawed" in texts and isinstance(key, dict):
                for i, f in enumerate(key.get("flawed") or [], 1):
                    if isinstance(f, dict) and isinstance(f.get("anchors"), list) and \
                            not any(isinstance(a, str) and _has(texts["flawed"], a) for a in f["anchors"]):
                        warnings.append(f"flaw {i}: no anchor appears in the flawed text (fine if a reader would "
                                        "name it in other words)")
        ok = ok and not errors
        lines.append(f"{fx}: {n} flaw{'s' * (n != 1)}, " + ("ok" if not errors else f"{len(errors)} to fix"))
        lines += [f"  fix:  {e}" for e in errors] + [f"  note: {w}" for w in warnings]
    return lines or [f"{name}: no pieces yet"], ok


REPLAY_STAGES = ("chairman",)
CHAIR_OUTPUTS = ("chairman.json", "chairman-repair.json", "chairman-place.json", "angle-map.json", "report.md",
                 "report.html")


def replay_dir(src: Path) -> Path:
    base = src.parent / f"{src.name}-replay-chairman"
    d, n = base, 2
    while d.exists():
        d, n = src.parent / f"{base.name}-{n}", n + 1
    return d


def copy_for_replay(src_run: Path, dst_run: Path, chair_meta: dict) -> None:
    """A finished run without its chairman: round one and cross-review are kept
    as saved, so a review of the copy runs only the chairman (and its fix call)."""
    # A copied lock would look held-by-nobody and stand in for the replay's own.
    shutil.copytree(src_run, dst_run, ignore=shutil.ignore_patterns(*CHAIR_OUTPUTS, "errors", LOCK))
    meta = _read(dst_run / "run.json")
    for stage in ("chairman", "repair", "place"):
        meta["stages"].pop(stage, None)
    meta.get("checks", {}).pop("chairman", None)
    meta.update(status="incomplete", chairman=chair_meta, replayed_from=str(src_run))
    meta.pop("finished", None)
    (dst_run / "run.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False))


async def replay_chairman(server, src: Path, seats, chair, progress, keys: Path | None = None) -> tuple[Path, list[str]]:
    """Rerun only the chairman on every finished run of an eval, into a new eval
    dir, up to one run per server slot at a time. Resumable like any eval."""
    plan = _read(src / "eval.json")
    dst = replay_dir(src)
    dst.mkdir(parents=True)
    with writing(dst):
        return dst, await _replay_into(server, src, dst, plan, seats, chair, progress, keys)


async def _replay_into(server, src: Path, dst: Path, plan: dict, seats, chair, progress, keys) -> list[str]:
    from .review import card_meta

    done = [j for j in plan["jobs"] if _done(src / j["name"])]
    new_plan = {**{k: v for k, v in plan.items() if k != "code_on_resume"}, "dir": str(dst.relative_to(ROOT)) if dst.is_relative_to(ROOT) else str(dst),
                "created": datetime.now().astimezone().isoformat(timespec="seconds"), "jobs": done,
                "cards": {**plan["cards"], chair.id: chair.revision},
                "replay": {"stage": "chairman", "source": plan["dir"], "source_code": plan.get("code")},
                "code": code_record()}
    (dst / "eval.json").write_text(json.dumps(new_plan, indent=2))
    for j in done:
        copy_for_replay(src / j["name"], dst / j["name"], card_meta(chair))
    if (src / "sources").exists():
        shutil.copytree(src / "sources", dst / "sources")

    progress.say(f"replay    chairman on {len(done)} runs into {dst}")
    return await finish_replay(server, dst, seats, chair, progress, keys)


@writes("dst")
async def finish_replay(server, dst: Path, seats, chair, progress, keys: Path | None = None) -> list[str]:
    """Run the chairman on every replay run not yet done, up to one per slot at
    a time. Saved calls are reused, so this also resumes an interrupted replay."""
    import asyncio

    from .llm import CallError
    from .review import StageError, review

    keys = keys or keys_for(dst)
    jobs = [j for j in _read(dst / "eval.json")["jobs"] if not _done(dst / j["name"])]
    gate = asyncio.Semaphore(server.settings["slots"])
    failed: list[str] = []

    async def one(job: dict) -> None:
        async with gate:
            try:
                await review(server, dst / job["name"], seats, chair, progress)
                progress.say(f"replay    {job['name']} done")
            except (StageError, CallError) as e:
                progress.say(f"replay    {job['name']} failed: {e}. It will run again on --resume.")
                failed.append(job["name"])
            write_summary(dst, keys)

    await asyncio.gather(*(one(j) for j in jobs))
    write_summary(dst, keys)
    return failed
