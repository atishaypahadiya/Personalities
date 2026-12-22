"""Turn what the user passed into one plain-text piece of work, within a token budget."""

from __future__ import annotations

import codecs
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Awaitable, Callable

from . import documents, facts, profiles
from .digest import DIGEST_VERSION, MD_LINK, DigestError, folder_input, goes_nowhere, html_file_input, \
    is_binary, text_digest, url_input
from .injection import addressed, marked, tag_text, visible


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
    digest: dict | None = None  # {"kind": page|folder|text|document|question|decision, "version": n}
    found: dict | None = None   # factual checks: {"certain": [...], "possible": [...]} (facts.py)
    profile: dict | None = None  # {"name", "version"} (profiles.py); None for runs from before profiles
    image: str | None = None  # path to the picture when the work is one; text is then a one-line stand-in
    leads: list[dict] | None = None  # possible clashes from the facts check (leads.py), shown after the work
    missing: list[dict] | None = None  # checklist items no quote showed present (checklist.py), shown after the leads
    left_out: int = 0  # files of a folder that didn't fit in the budget
    partial: bool = False  # one more file of a folder read only in part
    cut_pct: int = 0  # the share of the work cut, as the cut note tells the seats
    pinned: bool = False  # about is the chat's settled context line, which a seat may say is wrong
    addressed: dict | None = None  # text in the work written to AI reviewers (injection.py); found, never removed
    invisible: int = 0  # invisible characters taken out of a page, or marked in the owner's own files
    comments: int = 0  # HTML comments left out of a page


# Formats that look like files a person would pass but can't be read here. The
# text-based ones (.rtf, .xml exports) would otherwise be reviewed as markup.
UNREADABLE = {".doc": "an older Word file: save it as .docx", ".ppt": "an older PowerPoint file: save it as .pptx",
              ".rtf": "rich text: save it as .docx or plain text", ".pages": "save it as .docx or PDF",
              ".key": "save it as .pptx or PDF", ".odt": "save it as .docx", ".odp": "save it as .pptx",
              ".xls": "a spreadsheet: export the part to review as text", ".xlsx": "a spreadsheet: export "
              "the part to review as text", ".numbers": "a spreadsheet: export the part to review as text",
              ".epub": "save it as PDF or text"}
FILE_LIKE = re.compile(r"\S+\.[A-Za-z][A-Za-z0-9]{0,4}")


def file_title(path: Path) -> str:
    """A file's name, except a README, which is named for its repo: every README is called README."""
    if path.stem.lower() != "readme":
        return path.name
    folder = path.resolve().parent
    repo = next((d for d in (folder, *folder.parents) if (d / ".git").exists()), folder)
    return repo.name or path.name


def exists(path: Path) -> bool:
    """False, not an OSError, for text no file system takes as a name (a run over 255 bytes, say)."""
    try:
        return path.exists()
    except OSError:
        return False


def read_source(arg: str) -> tuple[str, str, str]:
    """Returns (title, source, text)."""
    if arg == "-":
        text = sys.stdin.read()
        return first_line(text), "stdin", text
    path = Path(arg).expanduser()
    if exists(path) and path.is_file():
        return file_title(path), str(path.resolve()), read_text_file(path)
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
CUT_SHARE = re.compile(r"About (\d+)% of it is not shown\. Don't critique what you can't see\.\]$")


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


def dead_links(text: str, rules: facts.Rules = facts.DEFAULT) -> list[tuple[str, str]]:
    return [(a.strip() or "(no text)", h or "(no target)") for a, h in MD_LINK.findall(text)
            if goes_nowhere(h, rules)]


def is_url(arg: str) -> bool:
    return arg.startswith(("http://", "https://"))


# What llama.cpp's image loader reads; a WebP has to be saved as PNG or JPEG first.
IMAGE_TYPES = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".gif": "image/gif"}
IMAGE_MAX_BYTES = 10 * 1024 * 1024


def input_kind(arg: str) -> str:
    if is_url(arg):
        return "page"
    path = Path(arg).expanduser() if arg != "-" and "\n" not in arg else None
    if path is not None and not exists(path):
        path = None
    if path is not None and path.is_dir():
        return "folder"
    if path is not None and path.is_file() and path.suffix.lower() in documents.FORMATS:
        return "document"
    if path is not None and path.is_file() and path.suffix.lower() in (".html", ".htm"):
        return "page"
    if path is not None and path.is_file() and path.suffix.lower() in IMAGE_TYPES:
        return "image"
    if path is not None and path.is_file() and path.suffix.lower() == ".webp":
        raise InputError(f"{path.name}: save it as PNG or JPEG; WebP can't be read by the model server")
    return "text"


def image_input(path: Path) -> str:
    size = path.stat().st_size
    if size > IMAGE_MAX_BYTES:
        raise InputError(f"{path.name} is {size // (1024 * 1024)} MB; images up to "
                         f"{IMAGE_MAX_BYTES // (1024 * 1024)} MB can be reviewed")
    return f"[The work is the picture {path.name}, shown above.]"


ASK_KINDS = {"question": "a question I'm asking the council", "decision": "a decision I'm weighing"}


async def load_ask(text: str, kind: str, count: Callable[[str], Awaitable[int]], title: str | None = None,
                   about: str = "", kind_of_work: str | None = None) -> Work:
    """A question or a decision on its own, with no work attached: the ask is the work."""
    text = visible(text).strip()
    if not text:
        raise InputError(f"the {kind} is empty")
    try:
        prof = profiles.choose(kind_of_work, kind)
    except profiles.ProfileError as e:
        raise InputError(str(e)) from None
    n = await count(text)
    return Work(title=visible(title or first_line(text)), source=kind, text=text, tokens=n, original_tokens=n,
                cut=False, about=" ".join(visible(about or ASK_KINDS[kind]).split()),
                digest={"kind": kind, "version": DIGEST_VERSION[kind]}, found=None, profile=prof.record())


async def load(arg: str, budget: int, count: Callable[[str], Awaitable[int]], title: str | None = None,
               about: str = "", transport=None, kind_of_work: str | None = None) -> Work:
    """A file, stdin, literal text, a URL (fetched and digested) or a folder (digested),
    read with the work profile named, else the one made for that kind of input."""
    kind = input_kind(arg)
    try:
        # A picture's about line names what it shows ("a website screenshot"), not how to read it.
        prof = profiles.choose(kind_of_work, kind, "" if kind == "image" else about)
    except profiles.ProfileError as e:
        raise InputError(str(e)) from None
    if prof.inputs and set(prof.inputs) <= set(ASK_KINDS):
        raise InputError(f"the {prof.name} profile is for --ask and --decide, not for a file or text")
    if (kind == "image") != ("image" in prof.inputs):
        raise InputError(f"the {prof.name} profile is {'not ' if kind == 'image' else ''}for pictures")
    if kind == "image":
        path = Path(arg).expanduser()
        text = visible(image_input(path))
        n = await count(text)
        return Work(title=visible(title or path.name), source=str(path.resolve()), text=text, tokens=n,
                    original_tokens=n, cut=False, about=" ".join(visible(about).split()), digest={"kind": "image", "version": DIGEST_VERSION["image"]},
                    found=None, profile=prof.record(), image=str(path.resolve()))
    rules = prof.facts
    left_out, partial = 0, False
    seen = {"invisible": 0, "comments": 0, "smuggled": ""}
    try:
        found = None
        if kind == "page" and is_url(arg):
            t, source, text, found = await url_input(arg, transport, prof.page, rules, seen)
        elif kind == "page":
            t, source, text, found = html_file_input(Path(arg).expanduser(), prof.page, rules, seen)
        elif kind == "folder":
            t, source, text, room = await folder_input(Path(arg).expanduser(), budget, count)
            left_out, partial, seen["invisible"] = room["left_out"], room["partial"], room.get("invisible", 0)
            seen["smuggled"] = room.get("smuggled", "")
        elif kind == "document":
            path = Path(arg).expanduser()
            doc = documents.read(path)
            t, source = file_title(path), str(path.resolve())
            # The owner's own file: invisible characters are written out where they were, not deleted.
            body, seen["invisible"] = marked(doc.text)
            seen["smuggled"] = tag_text(doc.text)
            found = facts.find(body, dead_links(body, rules), rules)
            text = text_digest(body, found, header=[doc.note()], rules=rules)
        else:
            t, source, raw = read_source(arg)
            seen["smuggled"] = tag_text(raw)
            raw, seen["invisible"] = marked(raw)
            raw = raw.strip()
            found = facts.find(raw, dead_links(raw, rules), rules)
            text = text_digest(raw, found, rules=rules)
    except (DigestError, documents.DocumentError) as e:
        raise InputError(str(e)) from None
    # Every kind was cleaned where it was read; this also covers file names in a folder's tree and headings.
    text = visible(text).strip()
    if not text:
        raise InputError("the work is empty")
    fitted, tokens, original, cut = await fit(text, budget, count)
    share = CUT_SHARE.search(fitted) if cut else None
    return Work(title=visible(title or t), source=source, text=fitted, tokens=tokens,
                original_tokens=original, cut=cut, about=" ".join(visible(about).split()),
                digest={"kind": kind, "version": DIGEST_VERSION[kind]}, found=found, profile=prof.record(),
                left_out=left_out, partial=partial, cut_pct=int(share.group(1)) if share else 0,
                addressed=addressed(fitted, seen.pop("smuggled")), **seen)
