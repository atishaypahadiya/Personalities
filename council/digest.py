"""Digests for inputs that aren't plain text: a web page or a project folder.

A digest is what the seats see instead of the original. It always says what it
left out, so seats don't critique things they were never shown.
"""

from __future__ import annotations

import os
import re
import subprocess
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Awaitable, Callable
from urllib.parse import urljoin, urlparse

import httpx
import tinycss2

from . import facts
from .injection import addressed, invisible_count, marked, tag_text, visible

Count = Callable[[str], Awaitable[int]]

USER_AGENT = "council/0.1 (local review tool)"
FETCH_TIMEOUT_S = 20
MAX_PAGE_BYTES = 5_000_000


class DigestError(ValueError):
    pass


# Bumped when a digest's contents change meaning, so runs can be compared
# only with runs that saw the same kind of digest. Page 2: furniture stripped,
# counts taken inside <main>, links that go nowhere listed. Page 3 and text 2:
# a list of every number, date and time claim; text 2 also lists Markdown
# links that go nowhere.
# Page 6 and text 4: factual checks (facts.py) listed above the work.
DIGEST_VERSION = {"page": 6, "folder": 1, "text": 4, "document": 3, "question": 1, "decision": 1, "image": 1}


# --- evidence lists shared by page and text digests --------------------------

def goes_nowhere(href: str | None, rules: facts.Rules = facts.DEFAULT) -> bool:
    """A link target that can't lead anywhere a reader could follow."""
    if href is None:
        return True
    h = href.strip()
    return h in ("", "#") or h.lower().startswith("javascript:") or bool(rules.dead.search(h))


NUMBER_WORDS = ("two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen "
                "sixteen seventeen eighteen nineteen twenty thirty forty fifty sixty seventy eighty ninety "
                "hundred thousand million billion dozen").split()
UNITS = ("seconds? minutes? mins? hours? hrs? days? weeks? months? years? decades? percent am pm "
         "o'clock").split()
DAYS = "monday tuesday wednesday thursday friday saturday sunday".split()
MONTHS = "january february march april june july august september october november december".split()
@lru_cache
def claim_pattern(money: str) -> re.Pattern:
    return re.compile(
        r"(?:" + money + r"?\d(?:[\d,.:/]*\d)?%?|\b(?:" + "|".join(NUMBER_WORDS) + r")\b)"
        r"(?:[\s-]*(?:" + "|".join(UNITS) + r")\b)?"
        r"|\b(?:" + "|".join(DAYS + [d + "s" for d in DAYS] + MONTHS) + r")\b"
        r"|\bMay(?=\s+\d)|\b(?:every|each)\s+(?:day|week|month|year|morning|evening|night)\b"
        r"|\b(?:daily|weekly|monthly|yearly|annually|weekdays|weekends|24/7|year-round|all year)\b",
        re.I)
JOIN = re.compile(r"^\s*(?:to|-|–|and|or|through|until|till)?\s*$", re.I)
MAX_CLAIMS = 40
CONTEXT_WORDS = 4


def claims(text: str, rules: facts.Rules = facts.DEFAULT) -> list[tuple[str, str]]:
    """Every number, duration, date, time and day claim in prose, in order, as
    (claim, a few words around it). Code blocks are skipped. Neighbours like
    "Wednesday to Sunday" are one claim."""
    out = []
    in_code = False
    for line in text.splitlines():
        if line.lstrip().startswith("```"):
            in_code = not in_code
            continue
        if in_code:
            continue
        line = re.sub(r"\]\([^)]*\)", "]", line)  # a link's target isn't a claim
        # A list marker ("1.", "-") isn't a claim; blank it out, keeping positions.
        line = re.sub(r"^\s*(?:[-*+]|\d+[.)])\s+", lambda m: " " * len(m.group(0)), line)
        # Nor is a deck's slide number in its heading ("## Slide 3: Costs", documents.py).
        line = re.sub(r"^#+ Slide \d+:?", lambda m: " " * len(m.group(0)), line)
        spans = [[m.start(), m.end()] for m in claim_pattern(rules.money).finditer(line)]
        merged: list[list[int]] = []
        for s in spans:
            if merged and JOIN.match(line[merged[-1][1]:s[0]]):
                merged[-1][1] = s[1]
            else:
                merged.append(s)
        words = [(m.start(), m.end()) for m in re.finditer(r"\S+", line)]
        for a, b in merged:
            claim = line[a:b].strip().rstrip(".,:;")
            if not re.search(r"\w", claim):
                continue
            # A few whole words either side, cut from the line as written.
            left = [w for w in words if w[0] < a][-CONTEXT_WORDS:]   # includes a word the claim starts inside
            right = [w for w in words if w[1] > b][:CONTEXT_WORDS]   # and one it ends inside ("weeks.")
            start = left[0][0] if left else a
            end = right[-1][1] if right else b
            context = " ".join(line[start:end].split()).strip(" #*->|")
            out.append((claim, context))
    return out


UNIT_NAMES = {"second": "seconds", "minute": "minutes", "min": "minutes", "hour": "hours", "hr": "hours",
              "day": "days", "week": "weeks", "month": "months", "year": "years", "decade": "decades",
              "percent": "percent"}
WEEK_WORDS = re.compile(r"\b(?:" + "|".join(DAYS + [d + "s" for d in DAYS]) + r"|every\s+day|each\s+day|daily|weekdays|"
                        r"weekends|24/7)\b", re.I)
# Words after a bare number that aren't what it counts ("three before that").
NOT_A_NOUN = set("""a an the of to in on at by for from with and or but than then before after more less over under
about around up down out off per as is are was were be been it its this that these those we you they he she i
our your their his her my me us them so if when while into onto also only just still each every times""".split())


def claim_unit(claim: str, context: str) -> str:
    """What a claim counts, so claims about the same thing sit on one line:
    "six years" and "Ten years" are both years; "open every day" and
    "Wednesday to Sunday" are both days of the week."""
    low = claim.lower()
    if WEEK_WORDS.search(low):
        return "days of the week"
    if re.search(r"\d\s*(?:am|pm)\b|o'clock|\b\d{1,2}:\d{2}\b", low):
        return "times of day"
    if re.search(r"\b(?:" + "|".join(MONTHS) + r")\b|\bmay\b|\b(?:19|20)\d\d\b", low):
        return "dates"
    if re.match(r"[£$€]", claim):
        return "money"
    if "%" in claim:
        return "percent"
    i = context.lower().find(low)
    before = re.findall(r"[a-z]+", context[:i].lower()) if i > 0 else []
    if before and (u := UNIT_NAMES.get(before[-1].rstrip("s"))) and not re.search(r"[a-z]", low):
        return u  # "Week 3", "Weeks 6-8"
    for w in reversed(re.findall(r"[a-z']+", low)):
        if (u := UNIT_NAMES.get(w.rstrip("s"))) or (u := UNIT_NAMES.get(w)):
            return u
        if w in ("every", "each"):
            break
    if re.search(r"\b(?:every|each)\s+(\w+)", low) or re.search(r"\b(?:weekly|monthly|yearly|annually|year-round|all year)\b", low):
        return "how often"
    after = re.findall(r"[a-z][a-z'-]*", context[i + len(claim):].lower()) if i >= 0 else []
    if after and after[0] not in NOT_A_NOUN and len(after[0]) > 2:
        return after[0]
    return "other numbers"


def claims_block(text: str, where: str, rules: facts.Rules = facts.DEFAULT) -> list[str]:
    found = claims(text, rules)
    if not found:
        return []
    shown = found[:MAX_CLAIMS]
    groups: dict[str, list[str]] = {}
    for c, ctx in shown:
        groups.setdefault(claim_unit(c, ctx), []).append(f'{c} ("{ctx}")')
    lines = [f"Numbers, dates and times in the {where}, grouped by what they count, in order ({len(found)}):"]
    lines += [f"- {unit}: " + ", ".join(items) for unit, items in groups.items()]
    if len(found) > MAX_CLAIMS:
        lines.append(f"- and {len(found) - MAX_CLAIMS} more")
    return lines


MD_LINK = re.compile(r"(?<!!)\[([^\]]*)\]\(([^)\s]*)[^)]*\)")


def text_digest(text: str, found: dict | None = None, header: list[str] = (),
                rules: facts.Rules = facts.DEFAULT) -> str:
    """Plain text or Markdown, with its evidence listed first: links that go
    nowhere, the factual checks, and every number, date and time claim.
    Unchanged when it has none of them and no header."""
    dead = [(t.strip() or "(no text)", h or "(no target)") for t, h in MD_LINK.findall(text) if goes_nowhere(h, rules)]
    lines = list(header)
    if dead:
        shown = ", ".join(f"'{t}' -> '{h}'" for t, h in dead[:10])
        more = f", and {len(dead) - 10} more" if len(dead) > 10 else ""
        lines.append(f"Links that go nowhere: {len(dead)} ({shown}{more})")
    lines += facts.digest_lines(found or {})
    lines += claims_block(text, "text", rules)
    if not lines:
        return text
    return "\n".join(lines) + "\n\n## Text\n\n" + text


# --- web pages ---------------------------------------------------------------

@dataclass
class Page:
    url: str
    title: str
    description: str
    lang: str
    viewport: bool
    headings: list[tuple[int, str]]
    links_here: int
    links_away: int
    images: int
    images_alt: int
    images_empty_alt: int
    words: int
    text: str
    scripted: bool  # the server sent little text and the page looks built by JavaScript
    furniture: list[str] = field(default_factory=list)  # kinds of page furniture left out
    dead_links: list[tuple[str, str]] = field(default_factory=list)  # (link text, target) that go nowhere
    comments: int = 0  # HTML comments left out
    invisible: int = 0  # zero-width and bidi control characters taken out
    smuggled: str = ""  # ASCII spelled in tag characters anywhere in the page (injection.tag_text)


async def fetch(url: str, transport: httpx.AsyncBaseTransport | None = None) -> tuple[str, str]:
    """GET the page. Returns (final url, html). Fails loudly, never with an empty page."""
    try:
        async with httpx.AsyncClient(transport=transport, follow_redirects=True, timeout=FETCH_TIMEOUT_S,
                                     headers={"User-Agent": USER_AGENT}) as client:
            r = await client.get(url)
    except httpx.TimeoutException:
        raise DigestError(f"{url}: no response within {FETCH_TIMEOUT_S}s")
    except httpx.HTTPError as e:
        raise DigestError(f"{url}: could not fetch ({type(e).__name__}: {e or 'no detail'})")
    if r.status_code >= 400:
        raise DigestError(f"{url}: HTTP {r.status_code}")
    kind = r.headers.get("content-type", "").split(";")[0].strip().lower()
    if kind and kind not in ("text/html", "application/xhtml+xml", "text/plain", "text/markdown"):
        raise DigestError(f"{url}: not a web page ({kind})")
    if len(r.content) > MAX_PAGE_BYTES:
        raise DigestError(f"{url}: page is {len(r.content) // 1_000_000} MB, more than the "
                          f"{MAX_PAGE_BYTES // 1_000_000} MB limit")
    if not r.text.strip():
        raise DigestError(f"{url}: the server returned an empty page")
    return str(r.url), r.text


# Page furniture: parts of a page that belong to the site or the browser, not
# to what the owner wrote. Removed before anything is counted or extracted.
FURNITURE = [
    ("site header and footer", "//header[@role='banner'] | //footer | //*[@role='banner' or @role='contentinfo']"),
    ("navigation", "//nav | //*[@role='navigation' or @role='search' or @role='menu' or @role='menubar']"),
    ("dialogs and alerts", "//dialog | //*[@role='dialog' or @role='alertdialog' or @role='alert' "
                           "or @role='status' or @role='tooltip']"),
    # Styles are judged in drop_hidden, which this kind runs instead of a plain XPath.
    ("hidden elements", "//*[@hidden] | //*[translate(@aria-hidden, 'TRUE', 'true')='true'] | //template"),
    ("screen-reader-only text", "//*[contains(concat(' ', normalize-space(@class), ' '), ' sr-only ')"
                                " or contains(concat(' ', normalize-space(@class), ' '), ' visually-hidden ')"
                                " or contains(concat(' ', normalize-space(@class), ' '), ' screen-reader-text ')"
                                " or starts-with(@class, 'visuallyHidden') or contains(@class, ' visuallyHidden')]"),
    ("buttons and form controls", "//button | //input | //select | //textarea"),
    ("cookie and promo banners", "//*[re:test(concat(@id, ' ', @class), "
                                 "'(^|[\\s_-])(cookie|consent|gdpr|skip-?link|skip-?to|announcement-?bar)([\\s_-]|$)', 'i')]"),
]
# Known platforms whose own widgets sit inside the owner's content.
SITE_FURNITURE = {
    "github.com": [
        ("GitHub interface panels",
         "//h2[normalize-space()='Achievements' or normalize-space()='Highlights' or normalize-space()='Organizations']"
         "/parent::*"),
        ("GitHub interface panels", "//li[.//profile-timezone] | //local-time | //relative-time"),
        ("GitHub interface panels", "//*[contains(@class, 'js-profile-editable-form')] | //include-fragment"),
        ("GitHub interface panels", "//a[starts-with(@href, '/login')] | //div[a[contains(@href, 'tab=followers')]]"
                                    " | //*[self::a or self::summary][contains(normalize-space(), 'Block or report')]"
                                    " | //span[contains(concat(' ', normalize-space(@class), ' '), ' Label ')]"),
    ],
}
RE_NS = {"re": "http://exslt.org/regular-expressions"}
HIDDEN = "hidden elements"
CSS_COMMENT = re.compile(r"/\*.*?(?:\*/|$)", re.S)
CSS_ESCAPE = re.compile(r"\\(?:([0-9a-fA-F]{1,6})[ \t\n]?|(.))", re.S)
# Hard hiding takes text away from every visitor, so it always goes. Soft hiding is how ordinary sites
# animate in (opacity:0 before a reveal) or lay out (font-size:0 on inline-block wrappers), so its
# text stays unless it speaks to the reviewers. margin-left and margin-top catch -9999px tricks.
HARD = ("display", "visibility")
SOFT = ("opacity", "font-size", "left", "top", "text-indent", "margin-left", "margin-top")
PROPS = HARD + SOFT
# A property name stands alone: padding-top and border-left are not top and left.
NAME = r"(?<![a-z0-9_-])"
HIDING_NAME = re.compile(rf"{NAME}({'|'.join(PROPS)})(?=:)")
DECLARED = re.compile(rf"{NAME}({'|'.join(PROPS)}|--[a-z0-9_-]+):([^;]*)")
NUMBER = re.compile(r"([+-]?(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?)([a-z%]*)")
VAR = re.compile(r"(?i:var)\((--[A-Za-z0-9_-]+)(?:,([^()]*))?\)")
# Absolute lengths in px: a font this size or smaller is a dot, not text.
PX = {"": 1, "px": 1, "pt": 4 / 3, "pc": 16, "in": 96, "cm": 96 / 2.54, "mm": 96 / 25.4, "q": 96 / 101.6}
DEPTH = 8


def token_text(t, depth: int = 0) -> str:
    """A value token as text, escapes decoded: idents by their value, numbers as written with their unit,
    functions with their arguments down to a few levels; deeper ones read as "?(" and are never walked."""
    if t.type == "ident":
        return t.value
    if t.type in ("number", "dimension", "percentage"):
        return t.representation + {"dimension": getattr(t, "lower_unit", ""), "percentage": "%"}.get(t.type, "")
    if t.type == "function":
        if depth >= DEPTH:
            return "?("
        return f"{t.lower_name}({''.join(token_text(a, depth + 1) for a in t.arguments if a.type != 'whitespace')})"
    if t.type in ("() block", "[] block", "{} block"):
        return "?("
    return tinycss2.serialize([t])


def parsed(style: str) -> tuple[list[tuple[str, str]], bool]:
    """Every declaration tinycss2 finds, as a declaration list and as block contents, and whether it hit an error."""
    nodes = tinycss2.parse_declaration_list(style, skip_comments=True, skip_whitespace=True) + \
        tinycss2.parse_blocks_contents(style, skip_comments=True, skip_whitespace=True)
    # Values and custom property names keep their case, as CSS matches var() names case-sensitively;
    # judged() lower-cases a value once its var() are resolved.
    decls = [(d.name if d.name.startswith("--") else d.lower_name,
              "".join(token_text(t) for t in d.value if t.type != "whitespace"))
             for d in nodes if d.type == "declaration"]
    errors = any(n.type == "error" or any(t.type == "error" for t in getattr(n, "value", None) or [])
                 for n in nodes)
    return decls, errors


def split(style: str) -> list[tuple[str, str]]:
    """Every ; ends a declaration and its first : splits it, strings or not."""
    pairs = [d.partition(":") for d in style.split(";")]
    return [(n.strip().lower(), "".join(re.sub(r"!\s*important\s*$", "", v.strip(), flags=re.I).split()).lower())
            for n, colon, v in pairs if colon]


def decoded(m: re.Match) -> str:
    if m.group(2) is not None:
        return m.group(2)
    n = int(m.group(1), 16)
    return chr(n) if 0 < n <= 0x10FFFF and not 0xD800 <= n <= 0xDFFF else "\ufffd"


def flat(style: str) -> list[str]:
    """The style four ways (comments in or out, escapes decoded or not), lower case, with every space,
    quote and backslash gone: text in which a hiding declaration shows whatever a parser makes of it."""
    no_comments = CSS_COMMENT.sub("", style)
    return [re.sub(r"[\s'\"\\]", "", v).lower()
            for v in (style, no_comments, CSS_ESCAPE.sub(decoded, style), CSS_ESCAPE.sub(decoded, no_comments))]


EXPANDED = 4096


# Stands in the inherited custom properties when an element's var() reach too many of them: then any
# var() its own style doesn't settle can't be worked out.
OVERFLOW = "*"
REACHED = 256
CUSTOM_NAME = re.compile(r"--[a-z0-9_-]+")


def clashes(customs: dict[str, str | None]) -> frozenset[str]:
    """Lower-cased names set under two spellings to different values, which a lower-cased reading can't tell apart."""
    seen: dict[str, str | None] = {}
    clash = set()
    for k, v in customs.items():
        if k.lower() in seen and seen[k.lower()] != v:
            clash.add(k.lower())
        seen[k.lower()] = v
    return frozenset(clash)


def resolved(value: str, customs: dict[str, str | None], clash: frozenset[str] = frozenset()) -> str | None:
    """var() replaced by the custom property set on the element or an ancestor, else by its fallback.
    None when one can't be: not set and no fallback, a name in clash, a cycle, or an expansion that
    grows past EXPANDED."""
    unset = False
    total = 0

    def one(m: re.Match) -> str:
        nonlocal unset, total
        if m.group(1).lower() in clash:
            out = None
        elif m.group(1) in customs:
            out = customs[m.group(1)]
        elif OVERFLOW in customs:
            out = None
        elif m.group(2) is not None:
            out = m.group(2)
        else:
            out = None
        if out is None or len(out) > EXPANDED or total + len(out) > EXPANDED:
            unset = True
            return ""
        total += len(out)
        return out
    for _ in range(DEPTH):
        if len(value) > EXPANDED:
            return None
        total = 0
        new = VAR.sub(one, value)
        if unset:
            return None
        if new == value:
            return None if "var(" in value else value
        value = new
    return None


def top_args(args: str) -> list[str]:
    out, depth, start = [], 0, 0
    for i, ch in enumerate(args):
        depth += (ch == "(") - (ch == ")")
        if ch == "," and depth == 0:
            out.append(args[start:i])
            start = i + 1
    return out + [args[start:]]


def can_hide(name: str, value: str, depth: int = 0) -> bool | None:
    """Whether a soft property's value reaches hiding: a number compared by value (opacity 1e-9 is 0),
    or the lowest a calc, clamp, min or max can go. None when it can't be worked out here."""
    value = value.strip()
    if depth > DEPTH or not value:
        return None
    if m := NUMBER.fullmatch(value):
        n, unit = float(m.group(1)), m.group(2)
        if name == "opacity":
            return (n / 100 if unit == "%" else n) <= 0.01
        if name == "font-size":
            return n <= 0 or (n * PX[unit] <= 1 if unit in PX else n <= (5 if unit == "%" else 0.05))
        return n <= -1000
    if value.startswith("(") and value.endswith(")"):
        return can_hide(name, value[1:-1], depth + 1)
    f = re.fullmatch(r"([a-z-]+)\((.*)\)", value, re.S)
    if not f:
        return False if re.fullmatch(r"[a-z-]+", value) else None
    fn, args = f.group(1), top_args(f.group(2))
    each = [can_hide(name, a, depth + 1) for a in args]
    if fn == "calc":
        return each[0] if len(args) == 1 else None
    if fn == "clamp":
        return each[0] if len(args) == 3 else None
    if fn == "min":
        return True if True in each else (None if None in each else False)
    if fn == "max":
        return False if False in each else (None if None in each else True)
    return None


# A font size that shows text again under a font-size:0 wrapper, whatever the wrapper's size: an
# absolute length, rem, a viewport unit or a size keyword. em, %, ex, ch and the like scale from 0.
SIZED = re.compile(r"(?:\d+\.?\d*|\.\d+)(?:e[+-]?\d+)?(?:px|pt|pc|in|cm|mm|q|rem|vw|vh|vmin|vmax|svh|lvh|dvh|svw"
                   r"|lvw|dvw)|xx-small|x-small|small|medium|large|x-large|xx-large|xxx-large")


@dataclass(frozen=True)
class Hiding:
    """What an inline style does to its element's text."""
    hard: str | None = None  # "display" (gone) or "visibility" (gone, but a descendant may show again)
    offset: bool = False  # moved a thousand pixels off the page: gone
    tiny: bool = False  # font-size about 0: gone, except under a descendant that sets a size again
    faint: bool = False  # opacity about 0: kept, as reveal animations start, unless it speaks to the reviewers
    unknown: bool = False  # a soft value that can't be worked out: kept unless it speaks to the reviewers
    shown: bool = False  # sets visibility:visible
    sized: bool = False  # sets a font-size that can be read

    def __or__(self, other: "Hiding") -> "Hiding":
        hard = "display" if "display" in (self.hard, other.hard) else (self.hard or other.hard)
        return Hiding(hard, self.offset or other.offset, self.tiny or other.tiny, self.faint or other.faint,
                      self.unknown or other.unknown, self.shown, self.sized)


def judged(decls: list[tuple[str, str]], inherited: dict[str, str]) -> Hiding:
    """What one reading of a style does, its var() resolved against its own and its ancestors' custom properties."""
    customs = {**inherited, **customs_of(decls)}
    clash = clashes(customs)
    hard, flags = None, set()
    for name, value in decls:
        if name not in PROPS:
            continue
        value = resolved(value, customs, clash)
        value = value.lower() if value is not None else None
        if value is None:
            # A var() that can't be worked out could be anything: hard properties fail closed.
            if name in HARD:
                hard = "display" if name == "display" or hard == "display" else "visibility"
            else:
                flags.add("unknown")
            continue
        word = lambda w: re.search(rf"{NAME}{w}(?![a-z0-9_-])", value)  # noqa: E731
        if name == "display" and word("none"):
            hard = "display"
        elif name == "visibility" and (word("hidden") or word("collapse")):
            hard = hard or "visibility"
        elif name == "visibility" and word("visible"):
            flags.add("shown")
        elif name in SOFT:
            verdict = can_hide(name, value)
            if verdict is None:
                flags.add("unknown")
            elif verdict:
                flags.add({"opacity": "faint", "font-size": "tiny"}.get(name, "offset"))
            elif name == "font-size" and SIZED.fullmatch(value):
                flags.add("sized")
    return Hiding(hard, "offset" in flags, "tiny" in flags, "faint" in flags, "unknown" in flags,
                  "shown" in flags, "sized" in flags)


@lru_cache(maxsize=4096)
def style_kind(style: str, inherited: tuple[tuple[str, str | None], ...] = ()) -> Hiding:
    """What an inline style does to its element's text, given the custom properties its ancestors set.
    Only what can be read off the elements themselves: class rules in a stylesheet, text coloured like
    its background, zero-size boxes, clipping and max-height:0 need the page's CSS worked out, and get
    through."""
    # Hard hiding fails closed: any reading that hides wins, even a declaration a later one overrides,
    # a hiding declaration anywhere in the flattened text, a parse error near a hiding property, or a
    # style too deep or too long to parse. Dropping a little text a visitor could see costs the review
    # less than letting a crafted style talk to the reviewers.
    style = re.sub(r"\r\n|\r|\f", "\n", style)
    texts = flat(style)
    inherited_customs = dict(inherited)
    try:
        decls, errors = parsed(style)
    except (RecursionError, ValueError):
        return Hiding(hard="display")
    readings = [[(m.group(1), m.group(2)) for m in DECLARED.finditer(t)] for t in texts] + [
        split(style.replace("\\", "")), split(CSS_ESCAPE.sub(decoded, CSS_COMMENT.sub("", style))),
        split(CSS_ESCAPE.sub(decoded, style))]
    # The browser's own reading alone says whether the style shows text again.
    out = judged(decls, inherited_customs)
    for r in readings:
        out = out | judged(r, inherited_customs)
    if errors:
        named = {m.group(1) for t in texts for m in HIDING_NAME.finditer(t)}
        out = out | Hiding(hard="display" if named & set(HARD) else None, unknown=bool(named & set(SOFT)))
    return out


def customs_of(decls: list[tuple[str, str]]) -> dict[str, str | None]:
    """Custom properties a style sets; None for one set to two different values."""
    out: dict[str, str | None] = {}
    for n, v in decls:
        if n.startswith("--"):
            out[n] = v if out.get(n, v) == v else None
    return out


def own_customs(style: str) -> dict[str, str | None]:
    try:
        return customs_of(parsed(re.sub(r"\r\n|\r|\f", "\n", style))[0])
    except (RecursionError, ValueError):
        return {}


def reached(style: str, chain) -> tuple[tuple[str, str | None], ...]:
    """The inherited custom properties a style's var() can reach, following their own var() DEPTH deep,
    every spelling of each name included; OVERFLOW alone past REACHED of them or EXPANDED of text."""
    levels = chain[2] if chain is not None else ()
    own = {n.lower() for n in own_customs(style)} if "--" in style or "\\" in style else set()
    out: dict[str, str | None] = {}
    size = 0
    todo = [(n, None, 0) for n in {n for t in flat(style) for n in CUSTOM_NAME.findall(t)}]
    seen: set = set()
    for _ in range(DEPTH):
        new = []
        for lower, referrer, start in todo:
            if (lower, referrer, start) in seen:
                continue
            seen.add((lower, referrer, start))
            # An inherited value holding var() was worked out where it was set, against the names set
            # there; one set again nearer this element would mislead here, so the value can't be used.
            if referrer is not None and (lower in own or any(lower in levels[i] for i in range(start))):
                out[referrer] = None
                continue
            for depth in range(start, len(levels)):
                for name, value in levels[depth].get(lower, {}).items():
                    if name in out:
                        continue
                    size += len(name) + len(value or "")
                    if len(out) >= REACHED or size > EXPANDED:
                        return ((OVERFLOW, None),)
                    out[name] = value
                    new += [(n, name, depth) for n in CUSTOM_NAME.findall((value or "").lower())]
        todo = new
        if not todo:
            break
    return tuple(sorted(out.items()))


def hides(style: str) -> bool:
    """An inline style that hides its element on its own, hard or soft."""
    k = style_kind(style)
    return bool(k.hard or k.offset or k.tiny or k.faint)


def attached(e, root) -> bool:
    while e.getparent() is not None:
        e = e.getparent()
    return e is root


def blank(root, kinds: dict, hidden_by, shown_by) -> bool:
    """Take out the text an element hides, keeping what a descendant shows again; whether any went."""
    gone = False
    stack = [(root, True)]
    while stack:
        e, hidden = stack.pop()
        if e is not root and e in kinds:
            hidden = True if hidden_by(kinds[e]) else (False if shown_by(kinds[e]) else hidden)
        if hidden:
            gone = gone or bool((e.text or "").strip())
            e.text = None
        for c in e:
            if hidden:
                gone = gone or bool((c.tail or "").strip())
                c.tail = None
            stack.append((c, hidden))
    return gone


def drop_hidden(doc) -> bool:
    """Drop what no visitor sees: hidden and aria-hidden elements, templates, styles that hide hard,
    text moved off the page or set at no size; and text faded out, or styled in a way that can't be
    worked out, only when it speaks to the reviewers. Returns whether anything went."""
    found = False
    kept = lambda e: e.getparent() is not None and e.tag not in ("html", "body", "main") \
        and attached(e, doc)  # noqa: E731
    for e in doc.xpath(dict(FURNITURE)[HIDDEN]):
        if kept(e):
            e.drop_tree()
            found = True
    kinds: dict = {}
    # Custom properties set by ancestors, as a linked chain of (parent, {lower name: {name: value}}, levels), so
    # an element setting some costs no copy and each var() looks up only the names it uses.
    stack: list = [(doc, None)]
    while stack:
        e, chain = stack.pop()
        if not isinstance(e.tag, str):
            continue
        style = e.get("style")
        if style:
            kinds[e] = style_kind(style, reached(style, chain)) if chain is not None else style_kind(style)
            if "--" in style or "\\" in style:
                own: dict[str, dict[str, str | None]] = {}
                for name, value in own_customs(style).items():
                    own.setdefault(name.lower(), {})[name] = value
                # Each link carries its levels nearest first, so no element walks the chain again.
                chain = (chain, own, (own, *(chain[2] if chain else ()))) if own else chain
        # Reversed onto the stack, so kinds is in page order and faded text joins as it reads.
        stack.extend((c, chain) for c in reversed(e))
    for e, k in kinds.items():
        if (k.hard == "display" or k.offset) and kept(e):
            e.drop_tree()
            found = True
    for e, k in kinds.items():
        if k.hard == "visibility" and attached(e, doc):
            found = blank(e, kinds, lambda k: k.hard == "visibility", lambda k: k.shown) or found
    for e, k in kinds.items():
        if k.tiny and attached(e, doc):
            found = blank(e, kinds, lambda k: k.tiny, lambda k: k.sized) or found
            # What a child sized again is still under a hidden wrapper: it stays only if it's ordinary text.
            if kept(e) and addressed(e.text_content(), unseen=True):
                e.drop_tree()
                found = True
    # Faded text is read element by element and all together in page order (joined with spaces, with
    # newlines and with nothing), so a sentence split across elements is still found; if any reading
    # speaks to the reviewers every faded element goes.
    soft = [e for e, k in kinds.items() if (k.faint or k.unknown) and not k.offset and kept(e)]
    soft_set = set(soft)
    tops = [e for e in soft if not any(a in soft_set for a in e.iterancestors())]
    texts = [t for t in (e.text_content().strip() for e in tops) if t]
    if texts and any(addressed(t, unseen=True) for t in [*texts, " ".join(texts), "\n".join(texts), "".join(texts)]):
        for e in tops:
            if kept(e):
                e.drop_tree()
        found = True
    return found


PAGE_STATS = ("page", "title", "description", "language", "viewport", "headings", "links", "images", "words")


@dataclass(frozen=True)
class PageRules:
    """Which page statistics the digest lists and which furniture it removes.
    A work profile can change them (profiles.py); the defaults are a website's."""
    stats: tuple[str, ...] = PAGE_STATS
    drop: tuple[str, ...] = tuple(dict.fromkeys(kind for kind, _ in FURNITURE))
    sites: bool = True  # the per-site rules in SITE_FURNITURE


DEFAULT_PAGE = PageRules()


BLOCKS = {"p", "div", "section", "article", "header", "ul", "ol", "table", "tr", "blockquote", "pre",
          "dl", "dt", "dd", "figure", "figcaption", "aside", "details", "summary", "address"}


def drop_repeat(text: str) -> str:
    """A heading that says a name and then its handle, as GitHub's profile h1
    does ("Ada Lovelace adalovelace"), said once. The handle is one token
    written differently from the name, so a name that repeats itself word for
    word ("Bora Bora", "Walla Walla") is left alone."""
    words = text.split()
    key = lambda ws: re.sub(r"[\W_]+", "", "".join(ws)).lower()  # noqa: E731
    k = len(words) - 1
    if k >= 1 and key(words[:k]) == key(words[k:]) and " ".join(words[:k]) != words[k]:
        return " ".join(words[:k])
    return text


def to_text(root) -> str:
    """The element's text with its structure kept: headings as #, list items
    as -, blocks on their own lines. A line repeated right after itself
    (responsive duplicates) is kept once."""
    import copy

    root = copy.deepcopy(root)
    in_pre = {id(e) for pre in root.iter("pre") for e in pre.iter()}
    for el in root.iter():  # source line breaks aren't the page's line breaks
        if not isinstance(el.tag, str):
            continue
        if id(el) not in in_pre:
            el.text = re.sub(r"\s+", " ", el.text) if el.text else el.text
        if el.getparent() is not None and id(el.getparent()) not in in_pre:
            el.tail = re.sub(r"\s+", " ", el.tail) if el.tail else el.tail
    for el in root.iter():
        if not isinstance(el.tag, str):
            continue
        tag = el.tag.lower()
        if tag in ("h1", "h2", "h3", "h4", "h5", "h6"):
            el.text = f"\n\n{'#' * int(tag[1])} " + (el.text or "")
            el.tail = "\n" + (el.tail or "")
        elif tag == "li":
            el.text = "\n- " + (el.text or "")
        elif tag == "br":
            el.tail = "\n" + (el.tail or "")
        elif tag in BLOCKS:
            el.text = "\n" + (el.text or "")
            el.tail = "\n" + (el.tail or "")
    lines: list[str] = []
    for raw in root.text_content().splitlines():
        line = " ".join(raw.split())
        if not line or line == "-":
            if lines and lines[-1]:
                lines.append("")
            continue
        if line in ("#", "##", "###", "####", "#####", "######"):
            continue  # a heading with no text left after the furniture went
        if m := re.match(r"(#{1,6} )(.*)", line):
            line = m.group(1) + drop_repeat(m.group(2))
        last = next((l for l in reversed(lines) if l), None)
        if line == last:
            continue
        lines.append(line)
    return "\n".join(lines).strip()


def strip_furniture(doc, host: str, page: PageRules = DEFAULT_PAGE) -> list[str]:
    """Remove page furniture in place. Returns what kinds were removed, in order."""
    removed: list[str] = []
    # Hidden text goes whatever the profile says: no visitor reads it, so it can only speak to the reviewers.
    rules = [r for r in FURNITURE if r[0] in page.drop or r[0] == HIDDEN] + \
        (SITE_FURNITURE.get(host.removeprefix("www."), []) if page.sites else [])
    for kind, xpath in rules:
        if kind == HIDDEN:
            if drop_hidden(doc) and kind not in removed:
                removed.append(kind)
            continue
        found = [e for e in doc.xpath(xpath, namespaces=RE_NS) if e.getparent() is not None
                 and e.tag not in ("html", "body", "main")]
        for e in found:
            if e.getparent() is not None:  # may already be gone with an ancestor
                e.drop_tree()
        if found and kind not in removed:
            removed.append(kind)
    return removed


def parse_page(url: str, html: str, page: PageRules = DEFAULT_PAGE, rules: facts.Rules = facts.DEFAULT) -> Page:
    import warnings

    import lxml.html
    with warnings.catch_warnings():  # urllib3 warns about optional SOCKS support on import
        warnings.simplefilter("ignore")
        import trafilatura

    doc = lxml.html.fromstring(html)
    comments = doc.xpath("//comment() | //processing-instruction()")
    for c in comments:
        # One outside <html> has no parent; it never reaches the text, and drop_tree can't take it.
        if c.getparent() is not None:
            c.drop_tree()
    for bad in doc.xpath("//script|//style|//noscript|//template"):
        if bad.tag == "script":
            continue  # counted below, removed after
        bad.drop_tree()
    scripts = doc.xpath("//script")
    n_scripts = len(scripts)
    for s in scripts:
        s.drop_tree()
    unseen = 0
    for el in doc.iter():
        unseen += sum(invisible_count(t) for t in (el.text, el.tail) if t)
        el.text, el.tail = (visible(t) if t else t for t in (el.text, el.tail))
        # A browser reads "dis\u200bplay:none" as no rule at all; cleaned, it would hide text a visitor sees.
        for k, v in el.attrib.items():
            if k not in ("style", "class"):
                el.set(k, visible(v))

    def clean(t: str | None) -> str:
        return " ".join((t or "").split())

    title = clean(doc.findtext(".//title"))
    desc = doc.xpath("//meta[@name='description']/@content")
    lang = doc.xpath("/html/@lang")
    viewport = bool(doc.xpath("//meta[@name='viewport']"))

    host = urlparse(url).netloc
    furniture = strip_furniture(doc, host, page)
    # The owner's content: <main> when the page marks it, else the body.
    mains = doc.xpath("//main | //*[@role='main']")
    root = mains[0] if mains and len(" ".join(mains[0].text_content().split())) > 200 else (
        doc.find("body") if doc.find("body") is not None else doc)
    headings = [(int(h.tag[1]), clean(h.text_content())) for h in root.xpath(".//h1|.//h2|.//h3|.//h4")]
    headings = [(lvl, drop_repeat(t)) for lvl, t in headings if t]

    dead: list[tuple[str, str]] = []
    for a in root.xpath(".//a"):
        href = (a.get("href") or "").strip()
        label = clean(a.text_content()) or "(no text)"
        if goes_nowhere(a.get("href"), rules):
            dead.append((label, href if a.get("href") is not None else "(no target)"))
    here = away = 0
    for href in root.xpath(".//a/@href"):
        if href.startswith(("#", "mailto:", "tel:", "javascript:")) or not href.strip():
            continue
        if urlparse(urljoin(url, href)).netloc == host:
            here += 1
        else:
            away += 1

    imgs = root.xpath(".//img")
    alts = [i.get("alt") for i in imgs]

    # With <main> marked and the furniture gone, what's left is the owner's
    # content, so it's converted as it is: trafilatura's boilerplate guessing
    # drops real content there (a profile's bio and links). Without <main>,
    # trafilatura finds the content, unless it throws most of the text away.
    own = to_text(root)
    if mains:
        text = own
    else:
        content_html = lxml.html.tostring(root, encoding="unicode")
        text = trafilatura.extract(f"<html><body>{content_html}</body></html>", url=url, output_format="markdown",
                                   include_comments=False, include_tables=True, include_links=False,
                                   favor_recall=True) or ""
        if len(text.split()) < 0.6 * len(own.split()):
            text = own
    words = len(text.split())
    root_div = bool(doc.xpath("//div[@id='root' or @id='app' or @id='__next' or @id='__nuxt']"))
    scripted = words < 80 and (n_scripts >= 3 or root_div)

    return Page(url=url, title=title, description=clean(desc[0]) if desc else "",
                lang=lang[0] if lang else "", viewport=viewport, headings=headings,
                links_here=here, links_away=away, images=len(imgs),
                images_alt=sum(1 for a in alts if a and a.strip()),
                images_empty_alt=sum(1 for a in alts if a is not None and not a.strip()),
                words=words, text=text.strip(), scripted=scripted, furniture=furniture, dead_links=dead,
                comments=len(comments), invisible=unseen, smuggled=tag_text(html))


def page_digest(p: Page, found: dict | None = None, page: PageRules = DEFAULT_PAGE,
                rules: facts.Rules = facts.DEFAULT) -> str:
    show = set(page.stats)
    lines = [line for stat, line in (("page", f"Page: {p.url}"), ("title", f"Title: {p.title or '(none)'}"),
                                     ("description", f"Description: {p.description or '(none)'}")) if stat in show]
    lang = [line for stat, line in (("language", f"Language: {p.lang or '(not set)'}."),
                                    ("viewport", f"Mobile viewport tag: {'yes' if p.viewport else 'no'}."))
            if stat in show]
    if lang:
        lines.append(" ".join(lang))
    if "headings" in show and p.headings:
        lines.append("Headings:")
        lines += [f"{'  ' * (lvl - 1)}h{lvl} {t}" for lvl, t in p.headings[:40]]
        if len(p.headings) > 40:
            lines.append(f"  ... and {len(p.headings) - 40} more")
    elif "headings" in show:
        lines.append("Headings: none")
    if "links" in show:
        lines.append(f"Links: {p.links_here + p.links_away} ({p.links_here} on this site, {p.links_away} elsewhere)")
    if p.dead_links:
        shown = ", ".join(f"'{t}' -> '{h}'" for t, h in p.dead_links[:10])
        more = f", and {len(p.dead_links) - 10} more" if len(p.dead_links) > 10 else ""
        lines.append(f"Links that go nowhere: {len(p.dead_links)} ({shown}{more})")
    no_alt = p.images - p.images_alt - p.images_empty_alt
    if "images" in show:
        lines.append(f"Images: {p.images} ({p.images_alt} with alt text, {p.images_empty_alt} with empty alt, "
                     f"{no_alt} without any alt)")
    lines += facts.digest_lines(found or {})
    if "words" in show:
        lines.append(f"Words of text: {p.words}")
    lines.append("This digest is text only: layout, colour, type and images are not shown.")
    if p.furniture:
        lines.append("Left out as page furniture, not the owner's content: " + ", ".join(p.furniture) + ".")
    lines += claims_block(p.text, "page text", rules)
    if p.scripted:
        lines.append("Note: this page builds its content with JavaScript. The text below is only what the "
                     "server sent before any script ran, so most of what a visitor sees is likely missing.")
    return "\n".join(lines) + "\n\n## Page text\n\n" + (p.text or "(no text)")


def html_file_input(path: Path, page_rules: PageRules = DEFAULT_PAGE, rules: facts.Rules = facts.DEFAULT,
                    seen: dict | None = None) -> tuple[str, str, str, dict]:
    """A saved page, digested exactly as if it had been fetched."""
    # Only the file name goes in the digest: the path on this machine isn't part of the page.
    page = parse_page(f"file:///{path.name}", path.read_text(errors="replace"), page_rules, rules)
    if seen is not None:
        seen.update(invisible=page.invisible, comments=page.comments, smuggled=page.smuggled)
    found = facts.find(page.text, page.dead_links, rules)
    return page.title or path.name, str(path.resolve()), page_digest(page, found, page_rules, rules), found


async def url_input(url: str, transport: httpx.AsyncBaseTransport | None = None, page_rules: PageRules = DEFAULT_PAGE,
                    rules: facts.Rules = facts.DEFAULT, seen: dict | None = None) -> tuple[str, str, str, dict]:
    """Returns (title, source, digest text, factual checks); seen, if given, gets what the page hid."""
    final, html = await fetch(url, transport)
    page = parse_page(final, html, page_rules, rules)
    if seen is not None:
        seen.update(invisible=page.invisible, comments=page.comments, smuggled=page.smuggled)
    title = page.title or urlparse(final).netloc
    found = facts.find(page.text, page.dead_links, rules)
    return title, final, page_digest(page, found, page_rules, rules), found


# --- folders -----------------------------------------------------------------

SKIP_DIRS = {".git", "node_modules", ".venv", "venv", "env", "__pycache__", "dist", "build", "vendor",
             "third_party", ".next", ".nuxt", "target", ".tox", ".mypy_cache", ".pytest_cache",
             ".ruff_cache", "coverage", ".idea", ".vscode", "site-packages"}
LOCKFILES = {"uv.lock", "package-lock.json", "yarn.lock", "pnpm-lock.yaml", "Cargo.lock", "poetry.lock",
             "Gemfile.lock", "composer.lock", "Pipfile.lock", "go.sum", "bun.lockb"}
SECRET = re.compile(r"(^\.env(\..*)?$|\.pem$|\.key$|\.p12$|\.pfx$|^id_(rsa|ed25519|ecdsa)|"
                    r"^credentials.*\.json$|^secrets?\.|\.keystore$|^\.netrc$|^\.npmrc$|^\.pypirc$)", re.I)
BINARY_EXT = {".png", ".jpg", ".jpeg", ".gif", ".webp", ".ico", ".bmp", ".tiff", ".psd", ".pdf", ".zip",
              ".gz", ".tar", ".tgz", ".bz2", ".xz", ".7z", ".rar", ".dmg", ".iso", ".exe", ".dll", ".so",
              ".dylib", ".a", ".o", ".class", ".jar", ".pyc", ".wasm", ".woff", ".woff2", ".ttf", ".otf",
              ".eot", ".mp3", ".mp4", ".mov", ".wav", ".flac", ".ogg", ".webm", ".avi", ".sqlite", ".db",
              ".gguf", ".bin", ".safetensors", ".pt", ".onnx", ".npy", ".parquet", ".xlsx", ".docx", ".pptx"}
MAX_FILE_BYTES = 200_000
ENTRY_NAMES = {"main", "cli", "app", "index", "server", "__main__", "manage", "run", "setup"}
MANIFESTS = {"pyproject.toml", "package.json", "Cargo.toml", "go.mod", "Makefile", "Dockerfile",
             "docker-compose.yml", "compose.yaml", "requirements.txt", "Gemfile", "pom.xml", "build.gradle",
             "deno.json", "tsconfig.json", "vite.config.ts", "vite.config.js", "next.config.js"}
CONFIG_EXT = {".toml", ".yaml", ".yml", ".ini", ".cfg", ".conf", ".json", ".env.example"}
DOC_EXT = {".md", ".rst", ".txt"}
TREE_DEPTH = 3
TREE_WIDTH = 15
LEFT_OUT_SHOWN = 30


@dataclass
class Folder:
    root: Path
    files: list[Path] = field(default_factory=list)          # readable, relative to root
    skipped: dict[str, list[str]] = field(default_factory=dict)  # reason -> relative paths

    def skip(self, reason: str, rel: str) -> None:
        self.skipped.setdefault(reason, []).append(rel)


def ignore_spec(root: Path):
    """The folder's .gitignore files (root and nested) as one matcher."""
    import pathspec

    lines: list[str] = []
    for gi in [root / ".git" / "info" / "exclude", *sorted(root.rglob(".gitignore"))]:
        if not gi.is_file() or any(part in SKIP_DIRS for part in gi.relative_to(root).parts[:-1]):
            continue
        base = gi.parent.relative_to(root).as_posix() if gi.name == ".gitignore" else "."
        for raw in gi.read_text(errors="replace").splitlines():
            line = raw.strip()
            if not line or line.startswith("#"):
                continue
            neg = line.startswith("!")
            pat = line[1:] if neg else line
            if base != ".":
                pat = f"{base}/{pat.lstrip('/')}" if "/" in pat.rstrip("/") else f"{base}/**/{pat}"
            lines.append(("!" if neg else "") + pat)
    return pathspec.GitIgnoreSpec.from_lines(lines)


def is_binary(path: Path) -> bool:
    if path.suffix.lower() in BINARY_EXT:
        return True
    try:
        with path.open("rb") as f:
            return b"\0" in f.read(2048)
    except OSError:
        return True


def git_visible(root: Path) -> set[str] | None:
    """Files git doesn't ignore (tracked, or untracked and not ignored), relative
    to root. This honours every ignore source: .gitignore files, .git/info/exclude
    and the global excludes file. None when root isn't inside a git repo."""
    out = git(root, "ls-files", "--cached", "--others", "--exclude-standard", "-z", "--", ".")
    if out is None or out.returncode != 0:
        return None
    return {p for p in out.stdout.split("\0") if p}


def scan(root: Path) -> Folder:
    visible = git_visible(root)
    if visible is not None:
        visible_dirs = {str(Path(p).parent.as_posix()) for p in visible}
        visible_dirs |= {"/".join(d.split("/")[:i]) for d in visible_dirs for i in range(1, d.count("/") + 1)}
        def ignored(rel: str, is_dir: bool) -> bool:
            return rel.rstrip("/") not in visible_dirs if is_dir else rel not in visible
    else:
        spec = ignore_spec(root)
        def ignored(rel: str, is_dir: bool) -> bool:
            return spec.match_file(rel + "/" if is_dir else rel)
    folder = Folder(root)
    for dirpath, dirnames, filenames in os.walk(root):
        d = Path(dirpath)
        rel_dir = d.relative_to(root)
        keep = []
        for name in sorted(dirnames):
            rel = (rel_dir / name).as_posix()
            if name in SKIP_DIRS or (name.startswith(".") and name != ".github"):
                folder.skip("folders not read (tooling, dependencies, hidden)", rel + "/")
            elif ignored(rel, True):
                folder.skip("ignored by .gitignore", rel + "/")
            else:
                keep.append(name)
        dirnames[:] = keep
        for name in sorted(filenames):
            p = d / name
            rel = (rel_dir / name).as_posix()
            if SECRET.search(name):
                folder.skip("possible secrets, not opened", rel)
            elif ignored(rel, False):
                folder.skip("ignored by .gitignore", rel)
            elif name.startswith(".") and name not in (".gitignore",):
                folder.skip("hidden files", rel)
            elif name in LOCKFILES:
                folder.skip("lockfiles", rel)
            elif p.is_symlink() or not p.is_file():
                folder.skip("links and special files", rel)
            elif p.stat().st_size > MAX_FILE_BYTES:
                folder.skip(f"files over {MAX_FILE_BYTES // 1000} KB", rel)
            elif is_binary(p):
                folder.skip("binary files", rel)
            else:
                folder.files.append(Path(rel))
    return folder


# A reviewed folder may be someone else's repo, and its own .git/config can
# name commands for git to run (core.fsmonitor, hooks). These flags win over
# repo config, so git only reads files here. Global config still applies: it
# holds the user's global ignore file.
SAFE_GIT = ["git", "-c", "core.fsmonitor=false", "-c", "core.hooksPath=/dev/null",
            "-c", "core.untrackedCache=false", "-c", "diff.external=", "-c", "log.showSignature=false"]


def git(root: Path, *args: str, timeout: int = 20) -> subprocess.CompletedProcess | None:
    try:
        return subprocess.run([*SAFE_GIT, "-C", str(root), *args], capture_output=True, text=True,
                              timeout=timeout, stdin=subprocess.DEVNULL,
                              env={**os.environ, "GIT_TERMINAL_PROMPT": "0", "GIT_OPTIONAL_LOCKS": "0"})
    except (OSError, subprocess.TimeoutExpired):
        return None


def recently_changed(root: Path, commits: int = 50) -> set[str]:
    """Paths (relative to root) touched in the last commits, if it's a git repo."""
    out = git(root, "log", f"-n{commits}", "--name-only", "--no-ext-diff", "--pretty=format:", "--relative",
              timeout=10)
    if out is None or out.returncode != 0:
        return set()
    return {l.strip() for l in out.stdout.splitlines() if l.strip()}


def rank(folder: Folder, recent: set[str]) -> list[Path]:
    """Most useful first: README, manifests and entry points, docs, config,
    source, tests last. Recently changed files move up; deep files move down."""
    def score(rel: Path) -> float:
        name, stem, suf = rel.name, rel.stem.lower(), rel.suffix.lower()
        parts = [p.lower() for p in rel.parts[:-1]]
        is_test = "test" in stem or any(p in ("test", "tests", "spec", "__tests__") for p in parts)
        if stem == "readme" and not parts:
            s = 10.0
        elif name in MANIFESTS:
            s = 4.0
        elif stem in ENTRY_NAMES and not is_test:
            s = 3.5
        elif suf in DOC_EXT and (not parts or parts[0] in ("docs", "doc")):
            s = 2.5
        elif suf in CONFIG_EXT:
            s = 1.5
        elif is_test:
            s = 0.5
        else:
            s = 1.0
        if rel.as_posix() in recent:
            s += 1.5
        return s - 0.25 * len(parts)

    return sorted(folder.files, key=lambda r: (-score(r), r.as_posix()))


def tree(folder: Folder) -> str:
    """Readable files as an indented tree, depth- and width-limited."""
    nested: dict = {}
    for rel in folder.files:
        node = nested
        for part in rel.parts[:-1]:
            node = node.setdefault(part + "/", {})
        node[rel.name] = None

    lines: list[str] = []

    def walk(node: dict, depth: int) -> None:
        items = sorted(node.items(), key=lambda kv: (kv[1] is None, kv[0]))
        for i, (name, child) in enumerate(items):
            if i == TREE_WIDTH:
                lines.append("  " * depth + f"... and {len(items) - TREE_WIDTH} more")
                break
            if child is None:
                lines.append("  " * depth + name)
            elif depth + 1 >= TREE_DEPTH:
                n = sum(1 for _ in _leaves(child))
                lines.append("  " * depth + f"{name} ({n} files)")
            else:
                lines.append("  " * depth + name)
                walk(child, depth + 1)

    walk(nested, 0)
    return "\n".join(lines) or "(no readable files)"


def _leaves(node: dict):
    for child in node.values():
        if child is None:
            yield 1
        else:
            yield from _leaves(child)


def fence(rel: Path, text: str, note: str = "") -> str:
    ticks = "````" if "```" in text else "```"
    lang = rel.suffix.lstrip(".") if rel.suffix else ""
    note = f"{note}\n\n" if note else ""
    return f"## {rel.as_posix()}\n\n{note}{ticks}{lang}\n{text.rstrip()}\n{ticks}"


async def folder_input(root: Path, budget: int, count: Count) -> tuple[str, str, str, dict]:
    """Returns (title, source, digest text, {"left_out": files that didn't fit, "partial": one read in part}).

    Order: a header, what was left out (near the top, so a final trim never
    hides it), the tree, then whole files in rank order while they fit. The
    first file that doesn't fit is shown in part if there's room for a useful
    piece of it; later ones are listed as left out.
    """
    root = root.resolve()
    folder = scan(root)
    if not folder.files:
        raise DigestError(f"{root}: no readable text files (everything was binary, ignored or hidden)")
    ranked = rank(folder, recently_changed(root))

    shown: list[str] = []
    unseen = 0
    smuggled: list[str] = []
    partial: str | None = None
    not_fitted: list[str] = []
    tree_text = tree(folder)
    # Room for the header and the left-out list, which are written last.
    reserve = 120 + 12 * min(LEFT_OUT_SHOWN, len(ranked) + sum(len(v) for v in folder.skipped.values()))
    used = await count(tree_text) + reserve
    for rel in ranked:
        raw = (root / rel).read_text(errors="replace")
        smuggled.append(tag_text(raw))
        text, n = marked(raw)
        unseen += n
        block = fence(rel, text)
        n = await count(block)
        if used + n <= budget:
            shown.append(block)
            used += n
        elif partial is None and budget - used >= 400:
            lines = text.splitlines()
            keep = max(1, int(len(lines) * (budget - used - 60) / n))
            while True:
                block = fence(rel, "\n".join(lines[:keep]), f"(first {keep} of {len(lines)} lines)")
                m = await count(block)
                if used + m <= budget or keep == 1:
                    break
                keep = max(1, int(keep * 0.9))
            if used + m <= budget:
                partial = rel.as_posix()
                shown.append(block)
                used += m
            else:
                not_fitted.append(rel.as_posix())
        else:
            not_fitted.append(rel.as_posix())

    readable = len(folder.files)
    header = [f"Folder: {root.name}",
              f"{readable} readable text files. {len(shown) - (partial is not None)} shown in full"
              + (f", 1 in part ({partial})" if partial else "") + f", {len(not_fitted)} left out for space."]
    left = [("didn't fit in the budget", not_fitted)] + sorted(folder.skipped.items())
    out_lines = []
    for reason, paths in left:
        if not paths:
            continue
        listed = ", ".join(paths[:LEFT_OUT_SHOWN])
        more = f", and {len(paths) - LEFT_OUT_SHOWN} more" if len(paths) > LEFT_OUT_SHOWN else ""
        out_lines.append(f"- {reason} ({len(paths)}): {listed}{more}")
    text = "\n".join(header)
    if out_lines:
        text += "\n\nLeft out, so not reviewed:\n" + "\n".join(out_lines)
    text += f"\n\n## Tree\n\n```\n{tree_text}\n```\n\n" + "\n\n".join(shown)
    # Only files that would have been read: the skipped ones (.git/, lockfiles, binaries) are left out on purpose.
    # Files only lose invisible characters to marks; a name in the tree or a heading just loses them.
    unseen += invisible_count(text)
    return visible(root.name), str(root), visible(text), {"left_out": len(not_fitted), "partial": partial is not None,
                                                           **({"invisible": unseen} if unseen else {}),
                                                           **({"smuggled": s} if (s := "\n".join(filter(None, smuggled))) else {})}
