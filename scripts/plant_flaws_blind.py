"""Plant flaws in a held-out set's pieces (set 3 by default, --set for another) without anyone reading them: a generator model proposes find/replace edits by tier, code
checks each one, a judge model accepts or rejects it, and rejected ones are
regenerated. Only counts are printed; the edits go straight to a file for
plant_heldout3_mine.py.

The two models never share memory: each loads in full from its file, does
its turn for every piece, and stops before the other starts.
A set with committed rules (set 4) has each piece's kinds fixed by its rules
file; planting refuses to start unless that file is committed, unchanged and
matches the hash its plan records.
--generator claude-opus-5-5 plants through Anthropic's API instead (the planting group's SDK), with a
spend cap checked before every call; every call's usage, never its text, goes to a log beside --out.
Usage: uv run python scripts/plant_flaws_blind.py --out PATH [--set heldout4] [--pieces a,b] [--sources DIR]
"""

import argparse
import hashlib
import json
import posixpath
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
import zipfile
from collections import Counter
from concurrent.futures import FIRST_EXCEPTION, ThreadPoolExecutor, wait
from contextlib import nullcontext
from dataclasses import dataclass, field
from pathlib import Path

import yaml
from lxml import etree

sys.path.insert(0, str(Path(__file__).resolve().parent))
import plant_heldout3_mine as mine  # noqa: E402
from plant_heldout3_mine import pick, source  # noqa: E402

from council.checks import normalize  # noqa: E402
from council.eval import SIGNALS  # noqa: E402
from council.llm import auth_headers  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
T9 = Path("/Volumes/T9/AI Lab/models/runs on mac")
GENERATOR = T9 / "gemma4-26b/google_gemma-4-26B-A4B-it-Q4_K_S.gguf"
JUDGE = T9 / "gpt-oss-20b/gpt-oss-20b-Q8_0.gguf"
# Direct reads load the whole model into memory without the file cache keeping
# a second copy while it loads, and the T9 is read only at startup.
LOAD_MODE = "dio"
# Percent of memory free below which the run stops with its progress saved. The judge
# needs about 60 points of free memory, so it runs down to 5%; the generator keeps 15%.
FREE_FLOOR = 5
GEN_FLOOR = 15
GEN_BUDGET = 3000
PORT = 8090
FLAWS_PER_PIECE = 5
MAX_ROUNDS = 5
deadline: float | None = None
TRIES = 4
FIND_LIMIT = 200
FAR_SHARE = 0.3

TIERS = """\
Tier 1, surface: visible at the flawed spot alone, with nothing else read: a
template slot left in ("[Name]", "£X"), a placeholder or mistyped link, a sum
in one sentence that doesn't add up, a time range that ends before it starts.
Tier 2, cross-reference: visible only by reading two places together: a
date, number, name, place or rule in one place that disagrees with another
place in the same work.
Tier 3, inference: needs a step of reasoning or ordinary outside knowledge
beyond what is written: a weekday that doesn't match its date, a reply-by
date after the event it's for, a plan that needs something the work rules
out elsewhere, a figure that can't be right given the others, an essential
the reader only misses when they think through what they must do.
Tier 4, judgment: needs a careful expert's sense of this reader and purpose,
yet any such expert would agree: a claim stated as fact with nothing behind
it, a section that doesn't belong for this reader, an audience left unclear,
a request with no way to act on it."""

KINDS = """\
contradiction         two parts of the work disagree (numbers, dates, names, facts, rules)
unverifiable_number   a figure given with no source or way to check it
unbacked_claim        a claim with nothing to support it
unnecessary_section   a part that doesn't belong for this reader
unclear_audience      it isn't clear who it's for, or it addresses too many at once
broken_link           a link that goes nowhere or to the wrong place, or a placeholder for one
missing_essentials    something this reader needs is absent (a date, a price, how to reply)"""

RULES = """\
- find: copied exactly from one paragraph of the text (same characters,
  quotes, dashes and spaces), at most 200 characters, appearing exactly once
  in the whole text. Use the smallest span that makes the change, plus just
  enough words around it to be unique. Never include a line break or the
  [slide ...] labels.
- replace: what goes there instead, inside the same paragraph, no line
  breaks. An empty replace deletes the find. It must read as if the author
  wrote it: an honest mistake or a weak spot a real author leaves, never a
  marker, a comment or garbled grammar.
- Edits are independent: no two finds overlap, and no edit touches the
  other half of a contradiction.
- Each flaw is real and unambiguous: a careful expert reviewing the flawed
  version for this reader would agree it is a problem of that kind, and the
  clean version has no such problem.
- anchors: 2 to 5 words or short phrases a reviewer would use when pointing
  at the flaw, each appearing in the flawed version. For a contradiction,
  include words from both halves.
- other_side (tier 2 contradictions only): an exact copy of the untouched
  passage the edited text now disagrees with, appearing exactly once. The
  two halves must be far apart: different sections, at least a third of the
  text apart; in slides, at least two slides apart, or one half in a
  different slide's speaker notes."""

SHAPE = """\
{"tier": 2, "kind": "contradiction", "find": "...", "replace": "...",
 "other_side": "...", "anchors": ["...", "..."],
 "why": "one sentence: what is now wrong and why a careful reader would object"}"""

NEEDS = {
    "contradiction": "a tier 2 contradiction whose two halves are far apart",
    "tier3": "a tier 3 flaw (any kind)",
    "tier4": "a tier 4 flaw (any kind)",
    "any": "a flaw of any tier and kind, preferably a kind not used yet",
}


class Stop(Exception):
    pass


def free_memory() -> int:
    """The share of memory the system counts as free, in percent (what memory_pressure prints)."""
    return int(subprocess.run(["sysctl", "-n", "kern.memorystatus_level"], capture_output=True, text=True).stdout)


def guard(floor: int = FREE_FLOOR):
    if (free := free_memory()) < floor:
        raise Stop(f"paused: free memory is {free}%, below {floor}%. Progress is saved; "
                   "run the same command again to carry on")


@dataclass
class Work:
    name: str
    app: str
    about: str
    units: list[tuple[str, str]]  # (label, text) in reading order
    full: str  # the text finds are counted in (Word: the whole body; text: the file)
    ext: str = ""
    quota: list[str] | None = None  # the kinds this piece must hold, when its set's rules fix them
    flaws: list[dict] = field(default_factory=list)  # accepted or awaiting the judge
    hints: list[str] = field(default_factory=list)  # judge reasons for the next generator turn

    def shown(self, edits: list[dict] | None = None) -> str:
        units = self.after(edits or [])
        if self.app == "powerpoint":
            return "\n\n".join(f"[{label}]\n{t.replace(chr(13), chr(10))}" for label, t in units if t.strip())
        return "\n\n".join(t for _, t in units if t.strip())

    def after(self, edits: list[dict]) -> list[tuple[str, str]]:
        units = list(self.units)
        for e in edits:
            for i, (label, t) in enumerate(units):
                if e["find"] in t:
                    units[i] = (label, t.replace(e["find"], e["replace"], 1))
                    break
        return units

    def count(self, s: str, edits: list[dict] | None = None) -> int:
        if self.app == "powerpoint":
            return sum(t.count(s) for _, t in self.after(edits or []))
        text = self.full
        for e in edits or []:
            text = text.replace(e["find"], e["replace"], 1)
        return text.count(s)

    def where(self, s: str) -> tuple[int, int, bool]:
        """(unit index, offset in the whole text, in notes) of s's one occurrence."""
        offset = 0
        for i, (label, t) in enumerate(self.units):
            if s in t:
                return i, offset + t.index(s), label.endswith("notes")
            offset += len(t) + 2
        raise ValueError


def slide_of(label: str) -> int:
    return int(re.search(r"\d+", label).group())


W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
P = "{http://schemas.openxmlformats.org/presentationml/2006/main}"
R = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}"
PR = "{http://schemas.openxmlformats.org/package/2006/relationships}"


def docx_paragraphs(path: Path) -> list[str]:
    """Body paragraphs as Word's text object gives them: tabs as tabs, line breaks as vertical tabs."""
    with zipfile.ZipFile(path) as z:
        body = etree.fromstring(z.read("word/document.xml")).find(f"{W}body")
    paras = []
    for para in body.iter(f"{W}p"):
        out = []
        for el in para.iter(f"{W}t", f"{W}tab", f"{W}br", f"{W}noBreakHyphen"):
            if el.tag == f"{W}t":
                out.append(el.text or "")
            elif el.tag == f"{W}tab" and el.getparent().tag == f"{W}r":
                out.append("\t")
            elif el.tag == f"{W}br":
                out.append("\x0c" if el.get(f"{W}type") == "page" else "\x0b")
            elif el.tag == f"{W}noBreakHyphen":
                out.append("\u2011")
        paras.append("".join(out))
    return paras


def pptx_paragraphs(path: Path) -> list[tuple[str, str]]:
    """(label, paragraph) for every slide text box, table cell and speaker-notes body, in slide order."""
    def rels(z, part):
        folder, name = part.rsplit("/", 1)
        f = f"{folder}/_rels/{name}.rels"
        if f not in z.namelist():
            return {}
        return {r.get("Id"): (r.get("Type").rsplit("/", 1)[-1], posixpath.normpath(f"{folder}/{r.get('Target')}"))
                for r in etree.fromstring(z.read(f)).iter(f"{PR}Relationship")}

    def paras(el):
        for para in el.iter(f"{A}p"):
            yield "".join((t.text or "") if t.tag == f"{A}t" else "\x0b" for t in para.iter(f"{A}t", f"{A}br"))

    out = []
    with zipfile.ZipFile(path) as z:
        pres_rels = rels(z, "ppt/presentation.xml")
        ids = etree.fromstring(z.read("ppt/presentation.xml")).find(f"{P}sldIdLst")
        for n, sid in enumerate(ids if ids is not None else [], 1):
            slide = pres_rels[sid.get(f"{R}id")][1]
            tree = etree.fromstring(z.read(slide))
            for sp in tree.iter(f"{P}sp"):
                out += [(f"slide {n}", t) for t in paras(sp)]
            for tc in tree.iter(f"{A}tc"):
                out += [(f"slide {n} table", t) for t in paras(tc)]
            notes = [t for kind, t in rels(z, slide).values() if kind == "notesSlide"]
            if notes:
                for sp in etree.fromstring(z.read(notes[0])).iter(f"{P}sp"):
                    ph = sp.find(f".//{P}ph")
                    if ph is not None and ph.get("type") == "body":
                        out += [(f"slide {n} notes", t) for t in paras(sp)]
    return out


def read_pieces(fixtures: Path, sources: Path, pieces: dict) -> list[Work]:
    works = []
    for name, piece in pieces.items():
        src, _ = source(name, piece, fixtures, sources)
        if not src.exists():
            raise Stop(f"{name}: no source at {src}")
        if piece.app == "text":
            full = src.read_text(encoding="utf-8")
            works.append(Work(name, "text", piece.about, [("text", full)], full, src.suffix))
        elif piece.app == "word":
            paras = docx_paragraphs(src)
            works.append(Work(name, "word", piece.about, [("p", t.replace("\x0b", "\n")) for t in paras], "\r".join(paras)))
        else:
            works.append(Work(name, "powerpoint", piece.about, pptx_paragraphs(src), ""))
    return works


def has_words(text: str, phrase: str) -> bool:
    return f" {normalize(phrase)} " in f" {normalize(text)} "


def check(work: Work, f: dict, others: list[dict]) -> str | None:
    """Why this proposed flaw can't be used, as a category; None if it can."""
    if not isinstance(f, dict):
        return "not an object"
    if isinstance(f.get("tier"), str) and f["tier"].strip().isdigit():
        f["tier"] = int(f["tier"])
    if f.get("kind") not in SIGNALS:
        return "unknown kind"
    if work.quota is not None and sum(o["kind"] == f["kind"] for o in others) >= work.quota.count(f["kind"]):
        return "kind outside the piece's mix"
    if f.get("tier") not in (1, 2, 3, 4):
        return "no tier"
    find, repl = f.get("find"), f.get("replace")
    if not isinstance(find, str) or not find or not isinstance(repl, str) or find == repl:
        return "find or replace missing"
    if len(find) > FIND_LIMIT or len(repl) > 600:
        return "too long"
    if any(c in find + repl for c in "\r\n\v\x07") and work.app != "text":
        return "line break"
    if work.count(find) != 1:
        return "find not exactly once"
    if not any(find in t for _, t in work.units):
        return "find spans paragraphs"
    span = (work.where(find)[1], work.where(find)[1] + len(find))
    for o in others:
        for s in [o["find"], o.get("other_side")]:
            if s and work.count(s) == 1 and any(s in t for _, t in work.units):
                a = work.where(s)[1]
                if a < span[1] and span[0] < a + len(s):
                    return "overlaps another edit"
    edits = [*others, f]
    for i, e in enumerate(edits):
        if work.count(e["find"], edits[:i]) != 1:
            return "find not exactly once after the other edits"
    flawed = work.shown(edits)
    anchors = f.get("anchors")
    if not (isinstance(anchors, list) and 2 <= len(anchors) <= 5 and all(isinstance(a, str) and a.strip() for a in anchors)):
        return "anchors missing"
    if not all(has_words(flawed, a) for a in anchors):
        return "anchor not in the flawed text"
    f["far"] = False
    if f["kind"] == "contradiction" and f["tier"] == 2:
        other = f.get("other_side")
        if not isinstance(other, str) or work.count(other) != 1 or not any(other in t for _, t in work.units):
            return "other side not found once"
        if work.count(other, edits) != 1:
            return "other side changed by an edit"
        if not any(has_words(other, a) for a in anchors) or not any(has_words(repl, a) for a in anchors):
            return "anchors miss a half"
        (i, a, a_notes), (j, b, b_notes) = work.where(find), work.where(other)
        if work.app == "powerpoint":
            gap = abs(slide_of(work.units[i][0]) - slide_of(work.units[j][0]))
            f["far"] = gap >= 2 or (gap >= 1 and a_notes != b_notes)
        else:
            f["far"] = (i != j or work.app == "text") and abs(a - b) >= FAR_SHARE * len(work.full)
    return None


def trim(flaws: list[dict], quota: list[str] | None = None):
    """Drop flaws no requirement depends on until the open requirements fit in the piece."""
    def required(fs):
        g = gaps(fs, quota)
        return None if g is None else [x for x in g if x != "any"]
    while (r := required(flaws)) is None or len(flaws) + len(r) > FLAWS_PER_PIECE:
        spare = sorted((f for f in reversed(flaws)
                        if (q := required([o for o in flaws if o is not f])) is not None and (r is None or q == r)),
                       key=lambda f: f.get("judged", False))
        if not spare:
            # Nothing frees the mix alone: drop a flaw that meets no requirement, unjudged first.
            def sole(f):
                far = [o for o in flaws if o["kind"] == "contradiction" and o["tier"] == 2 and o.get("far")]
                return (f in far and len(far) == 1) or (f["tier"] in (3, 4) and
                                                        sum(o["tier"] == f["tier"] for o in flaws) == 1)
            spare = sorted((f for f in reversed(flaws) if not sole(f)), key=lambda f: f.get("judged", False))
        flaws.remove(spare[0] if spare else flaws[-1])


def gaps(flaws: list[dict], quota: list[str] | None = None) -> list[str] | None:
    """The open slots. With a kind mix, each is "kind:far", "kind:tier3", "kind:tier4" or "kind:";
    None when the flaws held can't be completed to the mix."""
    if quota is not None:
        return quota_gaps(flaws, quota)
    need = []
    if not any(f["kind"] == "contradiction" and f["tier"] == 2 and f.get("far") for f in flaws):
        need.append("contradiction")
    for t in (3, 4):
        if not any(f["tier"] == t for f in flaws):
            need.append(f"tier{t}")
    return need + ["any"] * (FLAWS_PER_PIECE - len(flaws) - len(need))


def quota_gaps(flaws: list[dict], quota: list[str]) -> list[str] | None:
    """Slots: the far contradiction if missing, then tier 3 and 4 if missing, then the rest; tier and plain
    slots take any kind the mix still has room for, and each refill is checked to keep the mix completable."""
    left = Counter(quota)
    left.subtract(f["kind"] for f in flaws)
    if any(n < 0 for n in left.values()):
        return None
    need = []
    if not any(f["kind"] == "contradiction" and f["tier"] == 2 and f.get("far") for f in flaws):
        if left["contradiction"] < 1:
            return None
        left["contradiction"] -= 1
        need.append("contradiction:far")
    room = sum(left.values())
    tiers = [f"*:tier{t}" for t in (3, 4) if not any(f["tier"] == t for f in flaws)]
    if len(tiers) > room:
        return None
    return need + tiers + ["*:"] * (room - len(tiers))


def open_kinds(work: "Work", tier: int | None) -> list[str]:
    """Kinds a new flaw (of this tier, if given) could have without making the piece's mix uncompletable."""
    return [k for k in dict.fromkeys(work.quota or [])
            if quota_gaps(work.flaws + [{"kind": k, "tier": tier or 1, "far": False}], work.quota) is not None]


def slot_of(need: str) -> tuple[str | None, str]:
    """(kind or None, slot) for both kinds of need: set 3's ("contradiction", "tier3", "any") and kind:slot."""
    if ":" in need:
        kind, _, slot = need.partition(":")
        return (None if kind == "*" else kind), slot
    return ("contradiction", "far") if need == "contradiction" else (None, "" if need == "any" else need)


def need_text(need: str, work: "Work") -> str:
    if need in NEEDS:
        return NEEDS[need]
    kind, slot = slot_of(need)
    if slot == "far":
        return "a tier 2 contradiction whose two halves are far apart"
    tier = int(slot[-1]) if slot else None
    kinds = ", ".join(open_kinds(work, tier))
    return (f"a tier {tier} flaw" if tier else "a flaw of any tier") + f", of one of these kinds: {kinds}"


# Named apart from RULES, the find/replace rules in the generator's prompt: sharing the name put this
# dict in that prompt instead of the rules.
SET_RULES = {"heldout4": ("evals/heldout-4-rules.md", "private/phases/heldout-4-plan.md")}


def kind_mix(set_name: str) -> dict[str, list[str]] | None:
    """Each piece's kinds from the set's committed rules, after checking the rules are the ones its plan hashed."""
    if set_name not in SET_RULES:
        return None
    rel, plan = SET_RULES[set_name]
    rules = ROOT / rel
    tracked = subprocess.run(["git", "ls-files", "--error-unmatch", rel], cwd=ROOT, capture_output=True).returncode == 0
    if not tracked or subprocess.run(["git", "diff", "--quiet", "HEAD", "--", rel], cwd=ROOT).returncode:
        raise Stop(f"{rel} must be committed and unchanged before planting")
    want = re.search(r"sha256\s+([0-9a-f]{64})", (ROOT / plan).read_text())
    if not want or hashlib.sha256(rules.read_bytes()).hexdigest() != want[1]:
        raise Stop(f"{rel} doesn't match the hash in {plan}")
    return parse_kinds(rules.read_text())


def parse_kinds(rules: str) -> dict[str, list[str]]:
    block = re.search(r"```kinds\n(.*?)```", rules, re.S)
    if not block:
        raise Stop("the rules have no kinds block")
    mix = {}
    for line in block[1].splitlines():
        if line.strip():
            name, *kinds = line.split()
            if len(kinds) != FLAWS_PER_PIECE or "contradiction" not in kinds or any(k not in SIGNALS for k in kinds):
                raise Stop(f"{name}'s kinds must be {FLAWS_PER_PIECE} known kinds with a contradiction")
            mix[name] = kinds
    return mix


class Server:
    def __init__(self, model: Path, alias: str, log: Path, reasoning: str, max_tokens: int = 12000,
                 budget: int | None = None, floor: int = FREE_FLOOR):
        self.model, self.alias, self.log, self.reasoning = model, alias, log, reasoning
        self.max_tokens, self.budget, self.floor = max_tokens, budget, floor
        self.proc: subprocess.Popen | None = None
        self.low: int | None = None

    def watchdog(self):
        # A request can run for minutes; memory is checked during it too, and the
        # server stopped if it runs short, which ends that request.
        while self.proc and self.proc.poll() is None:
            if (free := free_memory()) < self.floor:
                self.low = free
                # SIGTERM only stops llama-server listening: it keeps its memory and the
                # open request until that finishes, so it is killed outright.
                for pid in subprocess.run(["lsof", "-t", f"-iTCP:{PORT}", "-sTCP:LISTEN"],
                                          capture_output=True, text=True).stdout.split():
                    subprocess.run(["kill", "-9", pid])
                self.proc.kill()
                return
            time.sleep(10)

    def __enter__(self):
        if not self.model.exists():
            raise Stop(f"model not found: {self.model} (is the T9 plugged in?)")
        stop_port(PORT)
        guard(self.floor)
        cmd = [str(ROOT / "scripts/serve.sh"), "--model", str(self.model), "--alias", self.alias,
               "--port", str(PORT), "--slots", "1", "--ctx-per-slot", str(max(16384, self.max_tokens + 4096)),
               "--reasoning", self.reasoning, "--", "--load-mode", LOAD_MODE]
        if self.budget:
            # Past the budget the model is told to stop deliberating and answer, so a
            # long think ends in a flaw rather than in a cut-off answer.
            cmd += ["--reasoning-budget", str(self.budget),
                    "--reasoning-budget-message", "Time is up. Write the JSON answer now."]
        self.proc = subprocess.Popen(cmd, stdout=self.log.open("ab"), stderr=subprocess.STDOUT)
        t0 = time.time()
        while time.time() - t0 < 1200:
            if self.proc.poll() is not None:
                raise Stop(f"{self.alias} exited while loading (log: {self.log})")
            guard(self.floor)
            try:
                with urllib.request.urlopen(f"http://127.0.0.1:{PORT}/health", timeout=5) as r:
                    if r.status == 200:
                        print(f"  {self.alias} loaded in {time.time() - t0:.0f}s ({free_memory()}% memory free)", flush=True)
                        self.watch = threading.Thread(target=self.watchdog, daemon=True)
                        self.watch.start()
                        return self
            except OSError:
                pass
            time.sleep(3)
        raise Stop(f"{self.alias} didn't load in 20 minutes")

    def __exit__(self, *exc):
        if self.proc and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(60)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()

    def ask(self, system: str, user: str, temperature: float, extra: dict | None = None,
            schema: dict | None = None) -> dict | None:
        guard(self.floor)
        body = {"model": self.alias, "temperature": temperature, "max_tokens": self.max_tokens, **({"json_schema": schema} if schema else {}),
                "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}], **(extra or {})}
        req = urllib.request.Request(f"http://127.0.0.1:{PORT}/v1/chat/completions",
                                     data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", **auth_headers(f"http://127.0.0.1:{PORT}")})
        try:
            with urllib.request.urlopen(req, timeout=1800) as r:
                content = json.load(r)["choices"][0]["message"].get("content") or ""
        except OSError:
            if self.low is not None:
                raise Stop(f"paused: free memory fell to {self.low}%, below {self.floor}%, so {self.alias} was "
                           "stopped. Progress is saved; run the same command again to carry on") from None
            return None
        return parse_json(content)


HOSTED = "claude-opus-5-5"
HOSTED_EFFORT = "medium"
PRICE_IN, PRICE_OUT = 4.0 / 1e6, 20.0 / 1e6
API_KEY_FILE = Path.home() / ".config/anthropic/api_key"
UNSUPPORTED = {"minLength", "maxLength", "minItems", "maxItems"}


def api_schema(schema):
    """The schema without the keywords structured outputs reject; check() enforces what they said."""
    if isinstance(schema, dict):
        return {k: api_schema(v) for k, v in schema.items() if k not in UNSUPPORTED}
    if isinstance(schema, list):
        return [api_schema(v) for v in schema]
    return schema


class Hosted:
    """Claude through Anthropic's API in Server's place: adaptive thinking, structured output, no temperature
    (the model refuses one). Spend is capped: each call's worst case is logged before it starts and checked,
    under one lock, against the cap, so parallel calls can't pass it together."""

    def __init__(self, model: str, log: Path, cap: float, max_tokens: int):
        import anthropic
        self.anthropic, self.model, self.log, self.cap, self.max_tokens = anthropic, model, log, cap, max_tokens
        self.client = anthropic.Anthropic(api_key=API_KEY_FILE.read_text().strip(), max_retries=2)
        self.lock = threading.Lock()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def spent(self) -> float:
        """Real cost of finished calls plus the worst case of any started call with no end row."""
        rows = [json.loads(line) for line in self.log.read_text().splitlines()] if self.log.exists() else []
        ended = {r["id"]: r["usd"] for r in rows if r["event"] == "end"}
        return sum(ended.values()) + sum(r["worst_usd"] for r in rows if r["event"] == "start" and r["id"] not in ended)

    def note(self, row: dict):
        with self.log.open("a") as f:
            f.write(json.dumps(row | {"at": time.strftime("%Y-%m-%dT%H:%M:%S")}) + "\n")

    def ask(self, system: str, user: str, temperature: float, extra: dict | None = None,
            schema: dict | None = None) -> dict | None:
        cid, worst = uuid.uuid4().hex, (len(system) + len(user)) / 3 * PRICE_IN + self.max_tokens * PRICE_OUT
        with self.lock:
            if (now := self.spent()) + worst > self.cap:
                raise Stop(f"spend cap: ${now:.2f} spent of ${self.cap:.2f} and the next call could cost "
                           f"${worst:.2f}. Progress is saved; the owner decides whether to go on")
            self.note({"event": "start", "id": cid, "worst_usd": round(worst, 4)})
        config = {"effort": HOSTED_EFFORT}
        if schema:
            config["format"] = {"type": "json_schema", "schema": api_schema(schema)}
        usage, outcome, text = {}, "error", ""
        try:
            with self.client.messages.stream(model=self.model, max_tokens=self.max_tokens, system=system,
                                             messages=[{"role": "user", "content": user}],
                                             thinking={"type": "adaptive"}, output_config=config) as s:
                msg = s.get_final_message()
            usage = msg.usage.model_dump() if msg.usage else {}
            outcome = msg.stop_reason if msg.model == self.model else "wrong model"
            if outcome == "end_turn":
                text = next((b.text for b in msg.content if b.type == "text"), "")
        except self.anthropic.APIError as e:
            outcome = f"error {type(e).__name__}"
        finally:
            # A call cut off before its usage arrived may still be billed, so it keeps its worst case.
            usd = (usage.get("input_tokens", 0) * PRICE_IN + usage.get("output_tokens", 0) * PRICE_OUT
                   + (usage.get("cache_creation_input_tokens") or 0) * 1.25 * PRICE_IN
                   + (usage.get("cache_read_input_tokens") or 0) * 0.1 * PRICE_IN) if usage else worst
            with self.lock:
                self.note({"event": "end", "id": cid, "outcome": outcome, "usd": round(usd, 5),
                           "input_tokens": usage.get("input_tokens", 0), "output_tokens": usage.get("output_tokens", 0)})
        return parse_json(text) if text else None


def parse_json(text: str):
    text = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.M)
    for opener, closer in (("{", "}"), ("[", "]")):
        a, b = text.find(opener), text.rfind(closer)
        if a != -1 and b > a:
            try:
                return json.loads(text[a:b + 1])
            except json.JSONDecodeError:
                continue
    return None


def stop_port(port: int):
    pids = subprocess.run(["lsof", "-t", f"-iTCP:{port}", "-sTCP:LISTEN"], capture_output=True, text=True).stdout.split()
    for pid in pids:
        subprocess.run(["kill", pid])
    for _ in range(60):
        if not subprocess.run(["lsof", "-t", f"-iTCP:{port}", "-sTCP:LISTEN"], capture_output=True).stdout:
            return
        time.sleep(1)
    raise Stop(f"port {port} still in use")


def text_format(work: Work) -> str:
    if work.ext == ".html":
        return "the HTML source of a web page"
    if work.ext == ".md":
        return "a Markdown document"
    return "a plain-text email" if "email" in work.about else "a plain-text document"


def brief(work: Work) -> str:
    fmt = {"word": "a Word document (paragraphs separated by blank lines)",
           "powerpoint": "a slide deck; each [slide N], [slide N notes] or [slide N table] label marks one text box, "
                         "table cell or speaker-notes paragraph block, and is not part of the text",
           "text": text_format(work)}[work.app]
    return f"The work: {work.about}.\nFormat: {fmt}.\n\n<work>\n{work.shown()}\n</work>"


GEN_SYSTEM = ("You plant realistic flaws in documents for a benchmark that tests whether reviewers can find them. "
              "You change only small spans of text by find and replace, and you answer with JSON only.\n\n"
              f"Tiers:\n{TIERS}\n\nKinds:\n{KINDS}\n\nRules:\n{RULES}")


def generate(server: Server, work: Work) -> tuple[int, Counter]:
    """Fill the piece's open slots; returns how many were proposed and why any were refused."""
    refused, proposed = Counter(), 0
    if not work.flaws:
        mix = ("using exactly these kinds, one flaw each: " + ", ".join(work.quota) if work.quota
               else "using at least three different kinds")
        ask = (f"{brief(work)}\n\nPlant exactly {FLAWS_PER_PIECE} flaws: at least one tier 2 contradiction whose "
               f"two halves are far apart, at least one tier 3 and at least one tier 4, {mix}. "
               f'Answer {{"flaws": [...]}} where each item is shaped like:\n{SHAPE}')
        for _ in range(TRIES):
            got = server.ask(GEN_SYSTEM, ask, 0.8, schema=FLAWS_SCHEMA)
            items = got.get("flaws") if isinstance(got, dict) else None
            if not isinstance(items, list):
                refused["unreadable answer"] += 1
                continue
            proposed += len(items)
            def first(f):
                # Flaws that meet a requirement claim their kind's places before the others do; farness
                # doesn't depend on the other flaws, so a trial check on a copy tells it.
                if not isinstance(f, dict):
                    return 9
                trial = dict(f)
                if check(work, trial, []) is None and trial.get("far"):
                    return 0
                return {3: 1, 4: 2}.get(f.get("tier"), 3)
            for f in sorted(items[:FLAWS_PER_PIECE + 2], key=first):
                why = check(work, f, work.flaws)
                if why:
                    refused[why] += 1
                elif len(work.flaws) < FLAWS_PER_PIECE:
                    work.flaws.append(f | {"judged": False})
            break
    trim(work.flaws, work.quota)
    hints = list(work.hints)
    work.hints.clear()
    for need in gaps(work.flaws, work.quota):
        avoid = "\n".join(f"- find: {f['find']!r}" + (f"; other side: {f['other_side']!r}" if f.get("other_side") else "")
                          for f in work.flaws)
        why_not = ("\n\nEarlier flaws here were rejected by a reviewer for these reasons; avoid the same problems:\n"
                   + "\n".join(f"- {h}" for h in hints)) if hints else ""
        ask = (f"{brief(work)}\n\nThese spans are already used by other flaws; don't touch them:\n{avoid or '- none'}"
               f"{why_not}\n\nPlant one more flaw: {need_text(need, work)}. Answer one JSON object shaped like:\n{SHAPE}")
        for _ in range(TRIES):
            if deadline and time.time() > deadline:
                break
            f = server.ask(GEN_SYSTEM, ask, 0.9, schema=FLAW_SCHEMA)
            if isinstance(f, dict) and isinstance(f.get("flaws"), list) and f["flaws"]:
                f = f["flaws"][0]
            proposed += 1
            why = check(work, f, work.flaws) if isinstance(f, dict) else "unreadable answer"
            kind, slot = slot_of(need)
            if not why and kind and f["kind"] != kind:
                why = "wrong kind for the slot"
            if not why and slot == "far" and not f["far"]:
                why = "contradiction halves too close"
            if not why and slot in ("tier3", "tier4") and f["tier"] != int(slot[-1]):
                why = "wrong tier for the slot"
            if not why and work.quota is not None and quota_gaps(work.flaws + [f], work.quota) is None:
                why = "leaves the piece's mix unfillable"
            if why:
                refused[why] += 1
                continue
            work.flaws.append(f | {"judged": False})
            break
    return proposed, refused


FLAW_SCHEMA = {
    "type": "object",
    "properties": {
        "tier": {"type": "integer", "enum": [1, 2, 3, 4]},
        "kind": {"type": "string", "enum": [line.split()[0] for line in KINDS.splitlines()]},
        "find": {"type": "string", "minLength": 1},
        "replace": {"type": "string"},
        "other_side": {"type": "string"},
        "anchors": {"type": "array", "items": {"type": "string", "minLength": 1}, "minItems": 1, "maxItems": 4},
        "why": {"type": "string"},
    },
    "required": ["tier", "kind", "find", "replace", "other_side", "anchors", "why"],
    "additionalProperties": False,
}
FLAWS_SCHEMA = {"type": "object", "required": ["flaws"], "additionalProperties": False,
                "properties": {"flaws": {"type": "array", "items": FLAW_SCHEMA,
                                         "minItems": FLAWS_PER_PIECE, "maxItems": FLAWS_PER_PIECE}}}


JUDGE_SYSTEM = ("You check flaws planted in documents for a reviewing benchmark. You are strict: a flaw counts only "
                "if a careful expert reviewer of this kind of work, writing for this reader, would agree it is a real "
                "problem and not a matter of taste. Answer with JSON only.\n\n"
                f"Tiers:\n{TIERS}\n\nKinds:\n{KINDS}")


def judge(server: Server, work: Work, f: dict) -> tuple[bool, str]:
    others = [o for o in work.flaws if o is not f]
    clean = work.shown()
    flawed = work.shown(others + [f])
    ask = (f"The work: {work.about}.\n\n<clean>\n{clean}\n</clean>\n\n<flawed>\n{flawed}\n</flawed>\n\n"
           "The flawed version has several planted flaws. Judge only this one:\n"
           f"- changed text: {f['find']!r} became {f['replace']!r}\n"
           f"- claimed kind: {f['kind']}; claimed tier: {f['tier']}\n"
           + (f"- it now disagrees with: {f['other_side']!r}\n" if f.get("other_side") else "")
           + f"- the planter's reason: {f.get('why', '')}\n\n"
           "Answer each:\n"
           "real: in the flawed version, is there a real problem here, of the claimed kind?\n"
           "unambiguous: would careful experts agree, rather than find it debatable?\n"
           "clean_ok: is the clean version free of this problem?\n"
           "natural: does the change read like something a real author wrote (no markers, no garbled grammar), "
           "without adding a second, unrelated problem?\n"
           "tier_ok: does the claimed tier fit the definitions?\n"
           'Answer {"real": true|false, "unambiguous": true|false, "clean_ok": true|false, "natural": true|false, '
           '"tier_ok": true|false, "reason": "one or two sentences"}')
    for _ in range(TRIES):
        v = server.ask(JUDGE_SYSTEM, ask, 0.2,
                       {"chat_template_kwargs": {"reasoning_effort": "high"}} if "gpt-oss" in server.alias else None)
        keys = ("real", "unambiguous", "clean_ok", "natural", "tier_ok")
        if isinstance(v, dict) and all(isinstance(v.get(k), bool) for k in keys):
            return all(v[k] for k in keys), str(v.get("reason") or "")
    return False, "the judge's answer couldn't be read"


def state_path(out: Path) -> Path:
    return out.with_name(f"{out.stem}.state.json")


def save_state(works: list[Work], out: Path):
    """Progress so far, beside the edits file and as private as it, so a stopped run picks up where it was."""
    tmp = state_path(out).with_suffix(".tmp")
    tmp.write_text(json.dumps({w.name: {"flaws": w.flaws, "hints": w.hints} for w in works}))
    tmp.replace(state_path(out))


def load_state(works: list[Work], out: Path):
    path = state_path(out)
    if not path.exists():
        return
    saved = json.loads(path.read_text())
    for w in works:
        if w.name in saved:
            w.flaws, w.hints = saved[w.name]["flaws"], saved[w.name]["hints"]
    done = sum(f["judged"] for w in works for f in w.flaws)
    waiting = sum(not f["judged"] for w in works for f in w.flaws)
    print(f"resumed: {done} accepted, {waiting} awaiting the judge", flush=True)


def write(works: list[Work], out: Path, template: str | None, generator: Path, judge: Path):
    if out.exists() and (template is None or out.read_bytes() != template.encode()):
        # Whatever is there may be someone's own edits; keep it without reading it.
        out.rename(out.with_name(f"{out.stem}.before-blind-{time.strftime('%Y%m%d-%H%M%S')}{out.suffix}"))
    data = {}
    for w in works:
        if not w.flaws:
            print(f"left out: {w.name} has no accepted flaws", flush=True)
            continue
        data[w.name] = [{"kind": f["kind"], "tier": f["tier"], "find": f["find"], "replace": f["replace"],
                         "anchors": f["anchors"]} for f in w.flaws]
    head = (f"# Written by scripts/plant_flaws_blind.py: generated by {generator.stem}, judged by {judge.stem}.\n"
            "# Nobody has read these edits. Apply with plant_heldout3_mine.py --set SET --edits.\n")
    out.write_text(head + yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=1000))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--set", default="heldout3", choices=mine.SETS, help="the held-out set to plant")
    ap.add_argument("--pieces", help="comma-separated piece names (default: the set's)")
    ap.add_argument("--generator", type=Path, default=GENERATOR,
                    help=f"the generator model file, or {HOSTED} (default {GENERATOR.name})")
    ap.add_argument("--spend-cap", type=float, default=30.0, help="the hosted generator's spend cap in dollars")
    ap.add_argument("--parallel", type=int, default=4, help="pieces planted at once by the hosted generator")
    ap.add_argument("--rounds", type=int, default=MAX_ROUNDS)
    ap.add_argument("--minutes", type=float, help="stop asking the generator for new flaws after this long")
    ap.add_argument("--gen-max-tokens", type=int, default=12000)
    ap.add_argument("--reasoning-budget", type=int, default=GEN_BUDGET, help="the generator's thinking budget in tokens")
    ap.add_argument("--accept-short", action="store_true",
                    help="write the edits even if some pieces end short of flaws, and say which")
    ap.add_argument("--judge", type=Path, default=JUDGE, help=f"the judge model (default {JUDGE.name})")
    ap.add_argument("--sources", type=Path, help="the set's sources folder (default: the set's)")
    ap.add_argument("--template", type=Path, help="an empty edits template; --out is replaced only if it matches")
    ap.add_argument("--log", type=Path, default=Path.home() / ".local/state/personalities/plant-flaws-blind-server.log")
    args = ap.parse_args()
    mine.use_set(args.set)
    template = args.template.read_text() if args.template else None
    works: list[Work] = []
    try:
        mix = kind_mix(args.set)
        works = read_pieces(mine.FIXTURES, args.sources or mine.SOURCES, pick(args.pieces or mine.YOURS))
        for w in works:
            if mix is not None:
                if w.name not in mix:
                    raise Stop(f"{w.name} has no kinds in the rules")
                w.quota = mix[w.name]
        print("read " + ", ".join(f"{w.name} ({len([u for u in w.units if u[1].strip()])} paragraphs)" for w in works), flush=True)
        load_state(works, args.out)
        for w in works:
            if w.quota is not None:
                trim(w.flaws, w.quota)
        global deadline
        if args.minutes:
            deadline = time.time() + args.minutes * 60
        for rnd in range(1, args.rounds + 1):
            todo = [w for w in works if gaps(w.flaws, w.quota) != [] or any(not f["judged"] for f in w.flaws)]
            if not todo:
                break
            print(f"round {rnd}", flush=True)
            need = [w for w in todo if gaps(w.flaws, w.quota) != []]
            hosted = str(args.generator) == HOSTED
            if not need:
                maker = nullcontext()
            elif hosted:
                # One log per set, whatever --out is, so a rerun can't start the cap again from nothing.
                maker = Hosted(HOSTED, args.log.with_name(f"{args.set}-hosted-calls.jsonl"), args.spend_cap, 16000)
            else:
                maker = Server(args.generator, args.generator.stem.lower(), args.log, "auto", args.gen_max_tokens,
                               args.reasoning_budget, GEN_FLOOR)
            with maker as g:
                saving = threading.Lock()

                def plant(w: Work):
                    n, refused = generate(g, w)
                    why = "; ".join(f"{k} {v}" for k, v in refused.most_common())
                    with saving:
                        print(f"  {w.name}: {n} proposed, {len(w.flaws)} of {FLAWS_PER_PIECE} pass the checks"
                              + (f" (refused: {why})" if why else ""), flush=True)
                        save_state(works, args.out)
                pool = ThreadPoolExecutor(args.parallel if hosted else 1)
                try:
                    jobs = [pool.submit(plant, w) for w in need]
                    done, _ = wait(jobs, return_when=FIRST_EXCEPTION)
                    for job in done:
                        job.result()
                finally:
                    pool.shutdown(cancel_futures=True)
                if hosted:
                    print(f"  spent so far: ${g.spent():.2f} of ${args.spend_cap:.2f}", flush=True)
            if not any(not f["judged"] for w in todo for f in w.flaws):
                continue
            # gpt-oss judges with its reasoning on; models without a reasoning mode are served with it off.
            with Server(args.judge, args.judge.stem.lower(), args.log, "on" if "gpt-oss" in args.judge.name else "off") as j:
                for w in todo:
                    pending = [f for f in w.flaws if not f["judged"]]
                    rejected = 0
                    for f in pending:
                        ok, reason = judge(j, w, f)
                        if ok:
                            f["judged"] = True
                        else:
                            rejected += 1
                            w.flaws.remove(f)
                            w.hints.append(reason)
                        save_state(works, args.out)
                    tiers = Counter(f["tier"] for f in w.flaws if f["judged"])
                    print(f"  {w.name}: judge accepted {len(pending) - rejected} of {len(pending)}; "
                          f"{sum(tiers.values())} accepted so far (tiers {dict(sorted(tiers.items()))})", flush=True)
        short = [w.name for w in works if gaps(w.flaws, w.quota) != [] or any(not f["judged"] for f in w.flaws)]
        if short and not args.accept_short:
            raise Stop(f"after {args.rounds} rounds these pieces still lack accepted flaws: {', '.join(short)}")
        for w in works:
            if w.name in short:
                w.flaws = [f for f in w.flaws if f["judged"]]
                missing = ", ".join(gaps(w.flaws, w.quota) or ["an unfillable mix"])
                print(f"accepted short: {w.name} has {len(w.flaws)} flaws, missing {missing}", flush=True)
        write(works, args.out, template, args.generator, args.judge)
        state_path(args.out).unlink(missing_ok=True)
        print(f"wrote {sum(len(w.flaws) for w in works)} edits for {sum(bool(w.flaws) for w in works)} pieces "
              f"to {args.out}")
        return 0
    except Stop as e:
        if works:
            save_state(works, args.out)
        print(e if str(e).startswith("paused") else f"stopped: {e}", flush=True)
        return 1
    finally:
        stop_port(PORT)


if __name__ == "__main__":
    sys.exit(main())
