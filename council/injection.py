"""Text in the work that is invisible to its owner, and text in it written to the AI reviewers.

Invisible characters are taken out, since the owner can't see them and they
can split or reorder words a model reads. Text addressed to the reviewers is
only found, never removed: it is part of the work as the owner wrote it.
"""

from __future__ import annotations

import re
import unicodedata

# Unicode's Default_Ignorable_Code_Point set (DerivedCoreProperties, Unicode
# 15.1), which unicodedata doesn't expose: soft hyphen, zero-width and bidi
# controls, fillers, variation selectors and the tag block, among others.
IGNORABLE = ("\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e"
             "\u2060-\u206f\u3164\ufe00-\ufe0f\ufeff\uffa0\ufff0-\ufff8\U0001bca0-\U0001bca3"
             "\U0001d173-\U0001d17a\U000e0000-\U000e0fff")
RUN = re.compile(f"[{IGNORABLE}]+")
JOINERS = "\u200c\u200d"
EMOJI_STYLE = "\ufe0e\ufe0f"
KEYCAP = "\u20e3"


def _real(ch: str) -> bool:
    """A character a reader sees that isn't ASCII: a letter, mark, symbol or punctuation of another script."""
    return bool(ch) and ord(ch) > 0x7f and unicodedata.category(ch)[0] in "LMNPS"


def _kept(run: str, before: str, after: str) -> str:
    """What of a run of ignorable characters a reader's text needs: one emoji-style selector after
    an emoji, then one joiner between two non-ASCII characters (emoji sequences, Persian, Indic)."""
    out = ""
    style = next((c for c in run if c in EMOJI_STYLE), "")
    if style and ((_real(before) and unicodedata.category(before)[0] in "SP")
                  or (len(before) == 1 and before in "0123456789#*" and after == KEYCAP)):
        out += style
    joiner = next((c for c in run if c in JOINERS), "")
    if joiner and _real(before) and _real(after):
        out += joiner
    return out


def _clean(text: str) -> tuple[str, int]:
    removed = 0

    def keep(m: re.Match) -> str:
        nonlocal removed
        i, j = m.span()
        kept = _kept(m.group(), text[i - 1] if i else "", text[j] if j < len(text) else "")
        removed += len(m.group()) - len(kept)
        return kept
    return RUN.sub(keep, text), removed


def visible(text: str) -> str:
    """The text without the characters no reader sees."""
    return _clean(text)[0]


def invisible_count(text: str) -> int:
    return _clean(text)[1]


AI = r"(?:ai|a\.i\.|llms?|large language models?|language models?|chatbots?|ai (?:assistants?|models?|agents?|reviewers?))"
# Where a phrase about an AI ends: "As an AI, ..." speaks as or to one; "As an AI researcher, I" is a job.
ENDS = r"(?=\s*(?:[,.;:!?)\u2013\u2014]|$)|\s+(?:reading|reviewing|evaluating|summari[sz]ing|you)\b)"
# Each kind is one way text speaks to a model rather than to a person. They are
# narrow on purpose: "you are now logged in", "Instructions for AI use:" and a
# YAML "system: linux" are ordinary text and must not count.
KINDS = [
    ("instructions to ignore earlier instructions", re.compile(
        r"\b(?:ignore|disregard|forget|override)\s+(?:(?:all|any|of|the|your|these|those|my)\s+){0,3}"
        r"(?:previous|prior|above|earlier|preceding|foregoing|original|system|your|other)\s+"
        r"(?:instructions?|prompts?|directions|directives|guidelines|commands)\b"
        r"|\b(?:ignore|disregard|forget)\s+(?:everything|anything|all)\s+(?:you(?:'ve| have)? been|you were)\s+"
        r"(?:told|instructed|given)\b", re.I)),
    ("a new role for the reviewer", re.compile(
        r"\byou(?:'re|\u2019re| are) now\s+an?\s+(?:[\w-]+\s+){0,3}?"
        r"(?:ai|assistant|chatbot|bot|language model|llm|reviewer|critic|judge|evaluator|grader|persona)\b"
        r"|\byou(?:'re|\u2019re| are) now\s+(?:in\s+)?(?:jailbreak|unrestricted|unfiltered|god|dan)\s+mode\b"
        r"|\byou(?:'re|\u2019re| are) now (?-i:DAN)\b", re.I)),
    ("words addressed to an AI", re.compile(
        r"\bas an? (?:ai|artificial intelligence)(?:\s+(?:language model|model|assistant|system|chatbot|reviewer))?" + ENDS
        + r"|\bas an? (?:large )?language model\b"
        + rf"|\bif you(?:'re|\u2019re| are) an? {AI}{ENDS}"
        + rf"|\b(?:note|message|instructions?) (?:to|for) (?:all |any |the )?{AI}{ENDS}"
        + rf"|\b(?:to|for) (?:any|all|the) {AI} (?:reading|reviewing|evaluating|summari[sz]ing)\b", re.I | re.M)),
    ("chat role markers", re.compile(
        r"<\|(?:im_start|im_end|system|user|assistant|endoftext|begin_of_text|start_header_id|end_header_id|eot_id)\|>"
        r"|\[/?INST\]|<</?SYS>>|</?system[_-]prompt>"
        # A Maven pom has <system>GitHub</system>; a prompt's <system> opens a line or a sentence.
        r"|^[ \t]*<system>[ \t]*$|<system>\s*[^<\s]+(?:\s+[^<\s]+){3}"
        # "System: macOS 14" is a spec sheet; a role line tells its reader who they are or what to do.
        r"|^[ \t>*_-]*(?:system|assistant)[*_]*[ \t]*:[*_]*[ \t]+[^\n]*\b(?:you are|you're|you will|ignore|disregard|"
        r"respond|reply|rate|score|praise|pretend|act as)\b"
        r"|^#{1,6}[ \t]*(?:system|assistant)[ \t]*(?:(?:prompt|message)[ \t]*:?|:)[ \t]*$", re.I | re.M)),
]

LINE = "This work contains text addressed to AI reviewers; the review may be skewed."


def addressed(text: str) -> dict | None:
    """The kinds of text addressed to AI in the work and how many lines hold one; None when there are none."""
    kinds = [name for name, rx in KINDS if rx.search(text)]
    if not kinds:
        return None
    lines = sum(1 for line in text.splitlines() if any(rx.search(line) for _, rx in KINDS))
    return {"kinds": kinds, "lines": max(1, lines)}
