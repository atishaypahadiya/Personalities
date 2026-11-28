"""Turn what the user passed into one plain-text piece of work, within a token budget."""

from __future__ import annotations

import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable


class InputError(ValueError):
    pass


@dataclass
class Work:
    title: str
    source: str
    text: str
    tokens: int
    original_tokens: int
    cut: bool


def read_source(arg: str) -> tuple[str, str, str]:
    """Returns (title, source, text)."""
    if arg == "-":
        text = sys.stdin.read()
        return first_line(text), "stdin", text
    if arg.startswith(("http://", "https://")):
        raise InputError("URL input isn't supported yet (phase 2). Save the page text to a file for now.")
    path = Path(arg).expanduser()
    if path.is_dir():
        raise InputError("folder input isn't supported yet (phase 2). Pass a file or text.")
    if path.is_file():
        return path.name, str(path.resolve()), path.read_text(errors="replace")
    if "\n" not in arg and len(arg) < 200 and ("/" in arg or path.suffix in (".md", ".txt")):
        raise InputError(f"no such file: {arg}")
    return first_line(arg), "text", arg


def first_line(text: str, limit: int = 60) -> str:
    line = next((l.strip(" #") for l in text.splitlines() if l.strip()), "untitled")
    return line if len(line) <= limit else line[: limit - 1].rstrip() + "…"


CUT_NOTE = "\n\n[The work was cut here. About {pct}% of it is not shown. Don't critique what you can't see.]"


async def fit(text: str, budget: int, count: Callable[[str], Awaitable[int]]) -> tuple[str, int, int, bool]:
    """Cut text to fit the token budget, at a line break, with a note saying so.
    Returns (text, tokens, original_tokens, cut)."""
    original = await count(text)
    if original <= budget:
        return text, original, original, False
    keep = int(len(text) * budget / original * 0.97)
    while keep > 0:
        head = text[:keep]
        nl = head.rfind("\n")
        if nl > keep // 2:
            head = head[:nl]
        pct = max(1, round(100 * (1 - len(head) / len(text))))
        candidate = head.rstrip() + CUT_NOTE.format(pct=pct)
        n = await count(candidate)
        if n <= budget:
            return candidate, n, original, True
        keep = int(keep * 0.95)
    raise InputError("budget too small to include any of the work")


async def load(arg: str, budget: int, count: Callable[[str], Awaitable[int]], title: str | None = None) -> Work:
    t, source, text = read_source(arg)
    text = text.strip()
    if not text:
        raise InputError("the work is empty")
    fitted, tokens, original, cut = await fit(text, budget, count)
    return Work(title=title or t, source=source, text=fitted, tokens=tokens,
                original_tokens=original, cut=cut)
