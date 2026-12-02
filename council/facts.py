"""Factual checks: what plain text matching can establish about the work
without a model, and without judging it.

Each finding states a fact about the text ("'Enrol' links to '#'", "the rows
add up to 4,500; the total row says 4,800"), never whether it matters. A
finding is `certain` only when the text leaves no doubt about it; anything
the code can't pin down is `possible`, shown to the seats to judge and kept
out of the report's "Found by checks" section.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import cached_property

NUMBER_WORDS = {w: n for n, w in enumerate(
    "zero one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen "
    "seventeen eighteen nineteen twenty".split())}
TENS = {"twenty": 20, "thirty": 30, "forty": 40, "fifty": 50, "sixty": 60, "seventy": 70, "eighty": 80,
        "ninety": 90}
WORD_NUMBER = re.compile(r"\b(?:(?:" + "|".join(TENS) + r")(?:-(?:one|two|three|four|five|six|seven|eight|nine))?"
                         r"|" + "|".join(NUMBER_WORDS) + r")\b", re.I)

# Text standing where a link or content should be. Upper-case only for the
# acronyms, so "a todo app" or "tbd" inside a word isn't one.
PLACEHOLDER = re.compile(
    r"\((?:links?|url|details?|docs?)\s+(?:to follow|coming(?: soon)?|tbc|tbd)\)"
    r"|\blinks?\s+to\s+follow\b|\blinks?\s+coming\s+soon\b|\[link\](?!\()|[\[(]link\s+here[\])]"
    r"|(?<![\w-])(?:TBD|TBC|TODO)(?![\w-])", re.I)
ACRONYM = re.compile(r"\b(?:tbd|tbc|todo)\b", re.I)

# Words after a number that aren't what it counts ("three of us", "two to six").
NOT_COUNTED = set("""a an the of to in on at by for from with and or but than then before after more less over
under about around up down out off per as is are was were be been it its this that these those we you they he
she i our your their his her my me us them so if when while into onto also only just still each every times
percent am pm st nd rd th january february march april may june july august september october november
december jan feb mar apr jun jul aug sep sept oct nov dec""".split())
UNITS = set("""second seconds minute minutes min mins hour hours hr hrs day days week weeks month months year years
decade decades ms s sec secs kb mb gb tb kib mib gib fps px pt em rem km m cm mm metre metres meter meters mile miles
kg g lb lbs au""".split())
DEAD_TARGETS = r"localhost|127\.0\.0\.1|\btodo\b|\btbd\b|example\.(?:com|org)/?$"


@dataclass(frozen=True)
class Rules:
    """What the checks take as a dead link target, placeholder text, a total
    row, a unit and money. A work profile can change them (profiles.py); the
    defaults are the built-in rules."""
    dead_targets: str = DEAD_TARGETS
    placeholders: tuple[tuple[str, bool], ...] = ()  # (pattern, certain), added to PLACEHOLDER
    total_labels: tuple[str, ...] = ("total",)
    units: tuple[str, ...] = ()  # added to UNITS
    currencies: str = "£$€"

    @cached_property
    def dead(self) -> re.Pattern:
        return re.compile(self.dead_targets, re.I)

    @cached_property
    def extra_placeholders(self) -> list[tuple[re.Pattern, bool]]:
        return [(re.compile(p, re.I), certain) for p, certain in self.placeholders]

    @cached_property
    def total(self) -> re.Pattern:
        return re.compile(r"(?:" + "|".join(map(re.escape, self.total_labels)) + r")\b")

    @cached_property
    def all_units(self) -> set[str]:
        return UNITS | set(self.units)

    @cached_property
    def money(self) -> str:
        return "[" + re.escape(self.currencies) + "]"


DEFAULT = Rules()
MD_TARGET = re.compile(r"\]\([^)]*\)")


def number(token: str, rules: Rules = DEFAULT) -> float | None:
    """A number written in digits (with a currency sign, commas) or in words; None if neither."""
    t = token.strip().lower()
    if m := re.fullmatch(rules.money + r"?(\d{1,3}(?:,\d{3})+|\d+)(\.\d+)?k?", t):
        v = float(m.group(1).replace(",", "") + (m.group(2) or ""))
        return v * 1000 if t.endswith("k") else v
    if t in NUMBER_WORDS:
        return float(NUMBER_WORDS[t])
    if m := re.fullmatch(r"(" + "|".join(TENS) + r")(?:-(\w+))?", t):
        return float(TENS[m.group(1)] + (NUMBER_WORDS.get(m.group(2), 0) if m.group(2) else 0))
    return None


def fmt(v: float) -> str:
    return f"{v:,.0f}" if v == int(v) else f"{v:,.2f}"


HTML_TAG = re.compile(r"<[^>]+>")
CODE_SPAN = re.compile(r"`[^`]*`")


def prose_lines(text: str) -> list[tuple[int, str]]:
    """(line number, line) outside code blocks, with Markdown link targets,
    inline HTML tags and code spans removed: attributes like width="30%" and
    code aren't claims the work makes."""
    out, in_code = [], False
    for n, line in enumerate(text.splitlines()):
        if line.lstrip().startswith("```"):
            in_code = not in_code
            continue
        if not in_code:
            out.append((n, CODE_SPAN.sub(" ", HTML_TAG.sub(" ", MD_TARGET.sub("]", line)))))
    return out


def sentence_at(line: str, start: int, end: int, limit: int = 140) -> str:
    """The sentence around a match, cut to a readable length."""
    a = max(line.rfind(". ", 0, start) + 2, 0) if line.rfind(". ", 0, start) >= 0 else 0
    b = line.find(". ", end)
    s = line[a:b + 1 if b >= 0 else len(line)].strip(" #*-|")
    return s if len(s) <= limit else s[:limit - 1].rstrip() + "…"


# --- checks ------------------------------------------------------------------

EMPTY_TARGETS = ("", "#", "(no target)")


def dead_link_findings(dead: list[tuple[str, str]]) -> tuple[list[dict], list[dict]]:
    """Links to "#" or to nothing are certain. Other targets that look dead
    (javascript:, localhost, TODO) may be deliberate or local, so the seats judge them."""
    certain = [{"kind": "link", "quote": label, "says": f"goes nowhere: it links to '{href}'"}
               for label, href in dead if href.strip() in EMPTY_TARGETS]
    possible = [{"kind": "link", "quote": label, "says": f"may go nowhere: it links to '{href}'"}
                for label, href in dead if href.strip() not in EMPTY_TARGETS]
    return certain, possible


def placeholder_findings(text: str, rules: Rules = DEFAULT) -> tuple[list[dict], list[dict]]:
    """Placeholder link text ("(link to follow)", "[link]") is certain. A bare
    TBD or TODO may mark a decision still open on purpose, so the seats judge it."""
    certain, possible = [], []
    for _, line in prose_lines(text):
        for m in PLACEHOLDER.finditer(line):
            bare = ACRONYM.fullmatch(m.group(0))
            if bare and m.group(0) != m.group(0).upper():
                continue
            (possible if bare else certain).append(
                {"kind": "placeholder", "quote": sentence_at(line, m.start(), m.end()),
                 "says": f"placeholder text ('{m.group(0)}'): the link or content it stands for is missing"})
        for pattern, is_certain in rules.extra_placeholders:
            for m in pattern.finditer(line):
                (certain if is_certain else possible).append(
                    {"kind": "placeholder", "quote": sentence_at(line, m.start(), m.end()),
                     "says": f"placeholder text ('{m.group(0)}'): the content it stands for is missing"})
    return certain, possible


def table_rows(text: str) -> list[list[list[str]]]:
    """Markdown tables as lists of rows of cells, without the separator row."""
    tables, cur = [], []
    for _, line in prose_lines(text) + [(-1, "")]:
        s = line.strip()
        if s.startswith("|") and s.endswith("|"):
            cells = [c.strip() for c in s.strip("|").split("|")]
            if not all(re.fullmatch(r":?-{2,}:?", c) or not c for c in cells):
                cur.append(cells)
        elif cur:
            tables.append(cur)
            cur = []
    return tables


def plain(cell: str) -> str:
    return re.sub(r"[*_`]", "", cell).strip()


def total_findings(text: str, rules: Rules = DEFAULT) -> list[dict]:
    """A table's total row against the sum of the rows above it."""
    out = []
    for rows in table_rows(text):
        for r, row in enumerate(rows):
            if not rules.total.match(plain(row[0]).lower()) or r < 2:
                continue
            parts = rows[1:r] if number(plain(rows[0][-1]), rules) is None else rows[:r]  # skip a header row
            for c in range(1, len(row)):
                total = number(plain(row[c]), rules)
                vals = [number(plain(p[c]), rules) if c < len(p) else None for p in parts]
                if total is None or not vals or any(v is None for v in vals):
                    continue
                s = sum(vals)
                if abs(s - total) > 0.005:
                    out.append({"kind": "total", "quote": " | ".join(plain(x) for x in row),
                                "says": f"doesn't add up: the rows above come to {fmt(s)}, the total says "
                                        f"{fmt(total)}"})
    return out


def counted(text: str, units: bool = False, rules: Rules = DEFAULT) -> list[tuple[float, str, str]]:
    """(value, what it counts, sentence) for numbers followed by what they count:
    "120 paying restaurants", "Thirty-one households", and two-column table
    rows ("Paying restaurants | 45"). Units, money, years and ranges are left out."""
    out = []
    num = r"(\d{1,3}(?:,\d{3})+|\d+|" + WORD_NUMBER.pattern + r")"
    pat = re.compile(r"(?<![\w.])" + num + r"\+?\s+((?:[a-z][a-z'-]*\s+){0,1}[a-z][a-z'-]*)", re.I)
    for _, line in prose_lines(text):
        if line.strip().startswith("|"):
            cells = [plain(c) for c in line.strip().strip("|").split("|")]
            if len(cells) == 2 and (v := number(cells[1], rules)) is not None \
                    and re.fullmatch(r"[A-Za-z][A-Za-z ,'-]+", cells[0]) and not re.match(rules.money, cells[1]):
                out.append((v, cells[0].lower(), " | ".join(cells)))
            continue
        for m in pat.finditer(line):
            before = line[:m.start()]
            if re.search(r"(?:" + rules.money + r"|[/:]|\d[.,/:-]|\d\s*[-–]\s*)$", before) or \
                    re.search(r"\b(?:to|or|and|from|between)\s*$", before, re.I):
                continue  # money, decimals, dates, ranges ("three to six")
            words = m.group(2).lower().split()
            if words[0] in NOT_COUNTED or (words[0] in rules.all_units and not units):
                continue
            if len(words) == 2 and (words[1] in NOT_COUNTED or words[1] in rules.all_units):
                words = words[:1]
            v = number(m.group(1), rules)
            if v is None or (1900 <= v <= 2100 and re.fullmatch(r"\d{4}", m.group(1))):
                continue
            out.append((v, " ".join(words), sentence_at(line, m.start(), m.end())))
    return out


def head(phrase: str) -> str:
    """The noun a count counts: the first plural-looking word ("volunteers run"
    -> volunteers), else the last word ("paying restaurant" -> restaurant)."""
    words = phrase.split()
    return next((w for w in words if w.endswith("s") and len(w) > 3), words[-1])


def same_quantity_findings(text: str, rules: Rules = DEFAULT) -> tuple[list[dict], list[dict]]:
    """The same thing counted twice with different values: (whole phrase
    matches, as "paying restaurants"; only the counted noun matches). Both are
    possible, never certain: two values may be two different moments or groups."""
    items = counted(text, rules=rules)
    certain, possible = [], []
    seen: set[tuple] = set()
    for i, (v1, k1, s1) in enumerate(items):
        for v2, k2, s2 in items[i + 1:]:
            if v1 == v2 or s1 == s2:
                continue  # two values in one sentence are a comparison ("412 of 431"), not a repeat
            w1, w2 = k1.split(), k2.split()
            short, long_ = sorted((w1, w2), key=len)
            if len(short) >= 2 and long_[:len(short)] == short:
                bucket = certain  # the same phrase ("volunteers signed" and "Volunteers signed up")
            else:
                # Only a shared noun ("9 videos", "20 videos") is usually two subsets or two
                # moments: on 12 real documents every such pair was a false alarm.
                continue
            key = (head(k1) if bucket is possible else k1, v1, v2)
            if key in seen:
                continue
            seen.add(key)
            bucket.append({"kind": "two values", "quote": f"{s1} / {s2}",
                           "says": f"two different values for '{k1 if bucket is certain else head(k1)}': "
                                   f"{fmt(v1)} and {fmt(v2)}"})
    return certain, possible


def list_count_findings(text: str, rules: Rules = DEFAULT) -> list[dict]:
    """A lead-in line (ending in a colon) that states a count, against the length
    of the list right after it. Without the colon the count is usually about
    something else: on real documents every such pair was a false alarm."""
    out = []
    lines = text.splitlines()
    for n, line in enumerate(lines):
        if not line.rstrip().endswith(":") or line.lstrip().startswith(("-", "*", "|", "#")) \
                or re.match(r"\s*\d+[.)]\s", line):
            continue
        j = n + 1
        while j < len(lines) and not lines[j].strip():
            j += 1
        items = 0
        while j < len(lines) and re.match(r"\s*(?:[-*]|\d+[.)])\s+\S", lines[j]):
            items, j = items + 1, j + 1
        if items < 2:
            continue
        # Only the sentence that leads into the list: an earlier one on the same line is about something else.
        lead_in = re.split(r"(?<=[.!?])\s+", line.strip())[-1]
        for v, what, sentence in counted(lead_in, units=True, rules=rules):
            if v != items and v >= 2:
                out.append({"kind": "count", "quote": sentence,
                            "says": f"says {fmt(v)} {what}; the list right after it has {items} items"})
    return out


REQUIRES = re.compile(r"\b(?:requires?|required|needs?|minimum|at least|or newer|or later|and up|and above)\b|>=")


def version_findings(text: str) -> list[dict]:
    """The same named thing given two different versions ("Python 3.8" and "Python 3.10")."""
    found: dict[str, dict[str, str]] = {}
    for _, line in prose_lines(text):
        for m in re.finditer(r"\b([A-Z][A-Za-z+#]{1,20}) (\d+\.\d+(?:\.\d+)?)(\+?)", line):
            # Only a stated requirement ("requires Python 3.12", "3.8+", "or newer"): a page
            # that lists the versions it supports or used isn't stating one twice.
            near = line[max(0, m.start() - 40):m.end() + 25].lower()
            if not (m.group(3) or REQUIRES.search(near)):
                continue
            found.setdefault(m.group(1), {}).setdefault(m.group(2), sentence_at(line, m.start(), m.end()))
    return [{"kind": "two values", "quote": " / ".join(v.values()),
             "says": f"two different versions of {name}: {' and '.join(v)}"}
            for name, v in found.items() if len(v) >= 2]


def find(text: str, dead_links: list[tuple[str, str]] | None = None, rules: Rules = DEFAULT) -> dict:
    """Every factual check on a piece of work: {"certain": [...], "possible": [...]}.

    Certain is limited to what the text settles on its own: links to "#" or to
    nothing, placeholder text where a link or content should be, and a total
    row that doesn't equal the rows it totals. The same quantity stated twice
    and a count against a list depend on reading what the numbers refer to, so
    they only ever reach the seats as possible."""
    links_certain, links_possible = dead_link_findings(dead_links or [])
    held_certain, held_possible = placeholder_findings(text, rules)
    two_a, two_b = same_quantity_findings(text, rules)
    certain = links_certain + held_certain + total_findings(text, rules)
    possible = (links_possible + held_possible + two_a + two_b + list_count_findings(text, rules)
                + version_findings(text))
    return {"certain": certain, "possible": possible}


def digest_lines(found: dict) -> list[str]:
    """How the findings appear to the seats, above the work. Dead links are
    already listed in the digest's link line, so they aren't repeated."""
    lines = []
    certain = [f for f in found.get("certain", []) if f["kind"] != "link"]
    possible = [f for f in found.get("possible", []) if f["kind"] != "link"]
    if certain:
        lines.append("Found by checks (code, not a reader; these are facts about the text, not judgements):")
        lines += [f"- {f['quote']}: {f['says']}" for f in certain]
    if possible:
        lines.append("Possible inconsistencies (for you to judge):")
        lines += [f"- {f['quote']}: {f['says']}" for f in possible]
    return lines
