"""Turn what the user passed into one plain-text piece of work, within a token budget."""

from __future__ import annotations

import codecs
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable

from . import documents, facts
from .digest import DIGEST_VERSION, MD_LINK, DigestError, folder_input, goes_nowhere, html_file_input, \
    is_binary, text_digest, url_input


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
    about: str = ""
    digest: dict | None = None  # {"kind": page|folder|text|document, "version": n}
    found: dict | None = None   # factual checks: {"certain": [...], "possible": [...]} (facts.py)


# Formats that look like files a person would pass but can't be read here. The
# text-based ones (.rtf, .xml exports) would otherwise be reviewed as markup.
UNREADABLE = {".doc": "an older Word file: save it as .docx", ".ppt": "an older PowerPoint file: save it as .pptx",
              ".rtf": "rich text: save it as .docx or plain text", ".pages": "save it as .docx or PDF",
              ".key": "save it as .pptx or PDF", ".odt": "save it as .docx", ".odp": "save it as .pptx",
              ".xls": "a spreadsheet: export the part to review as text", ".xlsx": "a spreadsheet: export "
              "the part to review as text", ".numbers": "a spreadsheet: export the part to review as text",
              ".epub": "save it as PDF or text"}
FILE_LIKE = re.compile(r"\S+\.[A-Za-z][A-Za-z0-9]{0,4}")


def read_source(arg: str) -> tuple[str, str, str]:
    """Returns (title, source, text)."""
    if arg == "-":
        text = sys.stdin.read()
        return first_line(text), "stdin", text
    path = Path(arg).expanduser()
    if path.is_file():
        return path.name, str(path.resolve()), read_text_file(path)
    if "\n" not in arg and len(arg) < 200 and ("/" in arg or FILE_LIKE.fullmatch(arg)):
        raise InputError(f"no such file: {arg}")
    return first_line(arg), "text", arg


def read_text_file(path: Path) -> str:
    """The file's text, or an InputError that says why it can't be read."""
    advice = UNREADABLE.get(path.suffix.lower())
    if advice:
        raise InputError(f"can't read {path.name}: {advice}")
    data = path.read_bytes()
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        try:
            return data.decode("utf-16")
        except UnicodeDecodeError:
            pass
    elif not is_binary(path):
        try:
            return data.decode("utf-8-sig")
        except UnicodeDecodeError as e:
            raise InputError(f"can't read {path.name}: it isn't UTF-8 text (byte {e.start}). "
                             "Save it again as UTF-8.") from None
    raise InputError(f"can't read {path.name}: it isn't text. Pass a .docx, .pptx, .pdf, Markdown or "
                     "plain-text file.")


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


def dead_links(text: str) -> list[tuple[str, str]]:
    return [(a.strip() or "(no text)", h or "(no target)") for a, h in MD_LINK.findall(text) if goes_nowhere(h)]


def is_url(arg: str) -> bool:
    return arg.startswith(("http://", "https://"))


async def load(arg: str, budget: int, count: Callable[[str], Awaitable[int]], title: str | None = None,
               about: str = "", transport=None) -> Work:
    """A file, stdin, literal text, a URL (fetched and digested) or a folder (digested)."""
    try:
        path = Path(arg).expanduser() if not is_url(arg) and arg != "-" and "\n" not in arg else None
        found = None
        if is_url(arg):
            kind = "page"
            t, source, text, found = await url_input(arg, transport)
        elif path is not None and path.is_dir():
            kind = "folder"
            t, source, text = await folder_input(path, budget, count)
        elif path is not None and path.is_file() and path.suffix.lower() in documents.FORMATS:
            kind = "document"
            doc = documents.read(path)
            t, source = path.name, str(path.resolve())
            found = facts.find(doc.text, dead_links(doc.text))
            text = text_digest(doc.text, found, header=[doc.note()])
        elif path is not None and path.is_file() and path.suffix.lower() in (".html", ".htm"):
            kind = "page"
            t, source, text, found = html_file_input(path)
        else:
            kind = "text"
            t, source, raw = read_source(arg)
            raw = raw.strip()
            found = facts.find(raw, dead_links(raw))
            text = text_digest(raw, found)
    except (DigestError, documents.DocumentError) as e:
        raise InputError(str(e)) from None
    text = text.strip()
    if not text:
        raise InputError("the work is empty")
    fitted, tokens, original, cut = await fit(text, budget, count)
    return Work(title=title or t, source=source, text=fitted, tokens=tokens,
                original_tokens=original, cut=cut, about=" ".join(about.split()),
                digest={"kind": kind, "version": DIGEST_VERSION[kind]}, found=found)
