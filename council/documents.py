"""Word, PowerPoint and PDF files read as Markdown (# headings, - lists, pipe
tables, [text](target) links), so the digest and the factual checks treat them
like any Markdown. A file that can't be read raises DocumentError: it is never
reviewed as bytes."""

from __future__ import annotations

import logging
import posixpath
import re
import zipfile
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from lxml import etree

FORMATS = {".docx": "Word document", ".pptx": "PowerPoint deck", ".pdf": "PDF"}
MAX_PART_BYTES = 50_000_000  # one XML part, uncompressed: a guard against zip bombs
OLE_MAGIC = b"\xd0\xcf\x11\xe0"  # pre-2007 Office files, and password-protected new ones

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"
A = "http://schemas.openxmlformats.org/drawingml/2006/main"
P = "http://schemas.openxmlformats.org/presentationml/2006/main"
R = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL = "http://schemas.openxmlformats.org/package/2006/relationships"
MC = "http://schemas.openxmlformats.org/markup-compatibility/2006"
PARSER = etree.XMLParser(resolve_entities=False, no_network=True, load_dtd=False, huge_tree=False)

# Typed bullet characters, so the list checks see a list wherever it came from.
BULLET = re.compile(r"^(\s*)[•◦▪▫‣●○■□►▸✓✔➢➤–—]\s+")
# A paragraph that starts with a typed bullet or number ("1." or "1" and a tab)
# is a list item the author typed by hand, as pasted text and converters leave them.
TYPED_ITEM = re.compile(r"[•◦▪▫‣●○■□►▸✓✔➢➤–—-]\s+(?P<b>\S.*)|(?P<n>\d{1,2})(?:[.)]\s+|\t\s*)(?P<t>\S.*)", re.S)


def typed_item(text: str) -> str | None:
    m = TYPED_ITEM.fullmatch(text.strip())
    if not m:
        return None
    return f"- {m['b']}" if m["b"] else f"{m['n']}. {m['t']}"


class DocumentError(ValueError):
    pass


@dataclass
class Document:
    text: str
    format: str
    not_shown: list[str] = field(default_factory=list)

    def note(self) -> str:
        return f"Read from a {self.format}. Not shown: {', '.join(['layout and formatting'] + self.not_shown)}."


def read(path: Path) -> Document:
    try:
        return read_file(path)
    except DocumentError as e:
        if path.name in str(e):
            raise
        raise DocumentError(f"can't read {path.name}: {e}") from None


def read_file(path: Path) -> Document:
    fmt = FORMATS[path.suffix.lower()]
    data = path.read_bytes()
    if path.suffix.lower() == ".pdf":
        doc = read_pdf(path.name, data)
    else:
        if data[:4] == OLE_MAGIC:
            raise DocumentError(f"can't read {path.name}: it's password-protected, or an older Office file "
                                f"renamed to {path.suffix}. Remove the password or save it again as {path.suffix}.")
        try:
            z = zipfile.ZipFile(path)
            doc = read_docx(z) if path.suffix.lower() == ".docx" else read_pptx(z)
        except (zipfile.BadZipFile, KeyError, etree.XMLSyntaxError) as e:
            raise DocumentError(f"can't read {path.name}: it isn't a readable {fmt} "
                                f"({type(e).__name__}). It may be damaged; try saving it again.") from None
    doc.text = "\n".join(BULLET.sub(r"\1- ", line) for line in doc.text.splitlines()).strip()
    if not doc.text:
        raise DocumentError(f"can't review {path.name}: it has no text")
    return doc


def part(z: zipfile.ZipFile, name: str, required: bool = True):
    try:
        info = z.getinfo(name)
    except KeyError:
        if required:
            raise
        return None
    if info.file_size > MAX_PART_BYTES:
        raise DocumentError(f"its part {name} is {info.file_size // 1_000_000} MB uncompressed, too large to read")
    return etree.fromstring(z.read(info), PARSER)


def rels(z: zipfile.ZipFile, of: str) -> dict[str, tuple[str, str, bool]]:
    """Relationship id -> (type, target, external) for the part named `of`."""
    d, f = posixpath.split(of)
    root = part(z, f"{d}/_rels/{f}.rels", required=False)
    out = {}
    for r in (root if root is not None else []):
        external = r.get("TargetMode") == "External"
        target = r.get("Target", "")
        if not external:
            target = target.lstrip("/") if target.startswith("/") else posixpath.normpath(posixpath.join(d, target))
        out[r.get("Id")] = (r.get("Type", "").rsplit("/", 1)[-1], target, external)
    return out


def tag(el) -> str:
    return etree.QName(el).localname if isinstance(el.tag, str) else ""


def md_link(text: str, target: str) -> str:
    text = text.replace("[", "(").replace("]", ")")
    if not text.strip():
        return text
    return f"[{text}]({target.replace(' ', '%20').replace(')', '%29')})"


def pipe_table(rows: list[list[str]]) -> str:
    rows = [r for r in rows if any(c.strip() for c in r)]
    if not rows:
        return ""
    width = max(len(r) for r in rows)
    cell = lambda c: " ".join(c.split()).replace("|", "\\|")  # noqa: E731
    lines = ["| " + " | ".join(cell(c) for c in r + [""] * (width - len(r))) + " |" for r in rows]
    lines.insert(1, "|" + "---|" * width)
    return "\n".join(lines)


def join_blocks(blocks: list[tuple[str, str]]) -> str:
    """Blocks as (kind, text); list items stay on consecutive lines, as the list checks need."""
    out, prev = [], None
    for kind, text in blocks:
        if text.strip():
            out.append(("\n" if prev == kind == "item" else "\n\n") + text)
            prev = kind
    return "".join(out).strip()


def read_docx(z: zipfile.ZipFile) -> Document:
    body = part(z, "word/document.xml").find(f"{{{W}}}body")
    if body is None:
        raise DocumentError("it's saved in the Strict Open XML format. Save it again as a standard .docx.")
    links = {rid: t for rid, (_, t, _) in rels(z, "word/document.xml").items()}
    styles = docx_styles(part(z, "word/styles.xml", required=False))
    numbering = docx_numbering(part(z, "word/numbering.xml", required=False))
    w = Word(links, styles, numbering)
    for child in body:
        w.block(child)
    notes = []
    for name, label in (("footnotes", "Footnotes"), ("endnotes", "Endnotes")):
        root = part(z, f"word/{name}.xml", required=False)
        found = [n for n in (root if root is not None else [])
                 if tag(n) == name[:-1] and n.get(f"{{{W}}}type") in (None, "normal")]
        if found:
            nl = Word(links, styles, numbering, w.note_ids)
            for n in found:
                text = " ".join(nl.paragraph(p)[1] for p in n.iter(f"{{{W}}}p")).strip()
                notes.append(("p", f"[{nl.note_ids.get(n.get(f'{{{W}}}id'), '?')}] {text}"))
            w.blocks += [("h", f"## {label}")] + notes
            notes = []
    not_shown = []
    if w.images:
        not_shown.append(f"{w.images} image{'s' * (w.images != 1)}")
    comments = part(z, "word/comments.xml", required=False)
    n = len(comments.findall(f"{{{W}}}comment")) if comments is not None else 0
    if n:
        not_shown.append(f"{n} reviewer comment{'s' * (n != 1)}")
    if any(f.startswith(("word/header", "word/footer")) for f in z.namelist()):
        not_shown.append("page headers and footers")
    if w.toc:
        not_shown.append("the table of contents")
    if w.tracked:
        not_shown.append("tracked changes (the text reads as if they were accepted)")
    return Document(join_blocks(w.blocks), FORMATS[".docx"], not_shown)


def docx_styles(root) -> dict[str, str]:
    """Style id -> 'h1'..'h6', 'toc' or ''. Built-in names stay English in every
    language edition of Word, so they are matched by name, not by id."""
    out = {}
    for s in (root.iter(f"{{{W}}}style") if root is not None else []):
        name_el = s.find(f"{{{W}}}name")
        name = (name_el.get(f"{{{W}}}val", "") if name_el is not None else "").lower()
        lvl = s.find(f"{{{W}}}pPr/{{{W}}}outlineLvl")
        m = re.fullmatch(r"heading (\d)", name)
        if name == "title":
            out[s.get(f"{{{W}}}styleId")] = "h1"
        elif m or (lvl is not None and lvl.get(f"{{{W}}}val", "9").isdigit() and int(lvl.get(f"{{{W}}}val")) < 6):
            level = int(m.group(1)) if m else int(lvl.get(f"{{{W}}}val")) + 1
            out[s.get(f"{{{W}}}styleId")] = f"h{min(level, 6)}"
        elif name.startswith("toc ") or name == "table of figures":
            out[s.get(f"{{{W}}}styleId")] = "toc"
    return out


def docx_numbering(root) -> dict[tuple[str, int], str]:
    """(numId, level) -> number format ('bullet', 'decimal', ...)."""
    if root is None:
        return {}
    abstract = {}
    for a in root.iter(f"{{{W}}}abstractNum"):
        for lvl in a.findall(f"{{{W}}}lvl"):
            fmt = lvl.find(f"{{{W}}}numFmt")
            abstract[(a.get(f"{{{W}}}abstractNumId"), int(lvl.get(f"{{{W}}}ilvl", "0")))] = \
                fmt.get(f"{{{W}}}val") if fmt is not None else "bullet"
    out = {}
    for n in root.iter(f"{{{W}}}num"):
        ref = n.find(f"{{{W}}}abstractNumId")
        if ref is None:
            continue
        for (aid, lvl), fmt in abstract.items():
            if aid == ref.get(f"{{{W}}}val"):
                out[(n.get(f"{{{W}}}numId"), lvl)] = fmt
    return out


SKIP_W = {"del", "moveFrom", "delText", "instrText", "txbxContent", "Fallback", "rPr", "pPr", "sectPr"}


class Word:
    def __init__(self, links, styles, numbering, note_ids=None):
        self.links, self.styles, self.numbering = links, styles, numbering
        self.blocks: list[tuple[str, str]] = []
        self.counters: dict[tuple[str, int], int] = {}
        self.note_ids: dict[str, int] = note_ids if note_ids is not None else {}
        self.images = 0
        self.toc = False
        self.tracked = False

    def block(self, el):
        t = tag(el)
        if t == "p":
            kind, text = self.paragraph(el)
            if kind == "toc":
                self.toc = True
            elif kind:
                self.blocks.append((kind, text))
            for box in el.iter(f"{{{W}}}txbxContent"):
                if not any(tag(a) == "Fallback" for a in box.iterancestors()):
                    for child in box:
                        self.block(child)
        elif t == "tbl":
            rows = [[" ".join(self.paragraph(p)[1] for p in tc.iter(f"{{{W}}}p")) for tc in tr.findall(f"{{{W}}}tc")]
                    for tr in el.findall(f"{{{W}}}tr")]
            self.blocks.append(("table", pipe_table(rows)))
        elif t in ("sdt", "sdtContent", "customXml", "ins", "smartTag"):
            for child in el:
                self.block(child)

    def paragraph(self, p) -> tuple[str, str]:
        """(kind, Markdown line): kind is 'h', 'item', 'p', 'toc' or '' for an empty paragraph."""
        segs: list[tuple[str, str | None]] = []
        field = {"instr": "", "link": None, "in": False}
        self.runs(p, None, segs, field)
        text = ""
        i = 0
        while i < len(segs):
            s, link = segs[i]
            j = i
            while j + 1 < len(segs) and segs[j + 1][1] == link:
                j += 1
            chunk = "".join(x for x, _ in segs[i:j + 1])
            text += chunk if link is None else md_link(chunk, link)
            i = j + 1
        text = text.strip()
        if not text:
            return "", ""
        ppr = p.find(f"{{{W}}}pPr")
        style = ppr.find(f"{{{W}}}pStyle") if ppr is not None else None
        kind = self.styles.get(style.get(f"{{{W}}}val")) if style is not None else None
        if kind == "toc":
            return "toc", text
        if kind and kind.startswith("h"):
            return "h", "#" * int(kind[1]) + " " + " ".join(text.split())
        if typed_item(text):
            return "item", " ".join(typed_item(text).split())
        num = ppr.find(f"{{{W}}}numPr") if ppr is not None else None
        if num is not None and num.find(f"{{{W}}}numId") is not None:
            nid = num.find(f"{{{W}}}numId").get(f"{{{W}}}val")
            ilvl_el = num.find(f"{{{W}}}ilvl")
            lvl = int(ilvl_el.get(f"{{{W}}}val", "0")) if ilvl_el is not None else 0
            if nid != "0":
                fmt = self.numbering.get((nid, lvl), "bullet")
                for key in [k for k in self.counters if k[0] == nid and k[1] > lvl]:
                    del self.counters[key]
                self.counters[(nid, lvl)] = self.counters.get((nid, lvl), 0) + 1
                marker = "-" if fmt in ("bullet", "none") else f"{self.counters[(nid, lvl)]}."
                return "item", "  " * lvl + f"{marker} " + " ".join(text.split())
        return "p", text

    def runs(self, el, link, segs, field):
        for c in el:
            t = tag(c)
            if t in SKIP_W:
                if t in ("del", "moveFrom"):
                    self.tracked = True
                if t == "instrText" and field["in"]:
                    field["instr"] += c.text or ""
                continue
            if t == "ins":
                self.tracked = True
            if t == "hyperlink":
                rid = c.get(f"{{{R}}}id")
                if rid is None and c.get(f"{{{W}}}anchor"):
                    self.runs(c, link, segs, field)  # a jump inside the document, not a link out
                else:
                    self.runs(c, self.links.get(rid, ""), segs, field)
            elif t == "fldChar":
                kind = c.get(f"{{{W}}}fldCharType")
                if kind == "begin":
                    field.update(instr="", link=None, **{"in": True})
                elif kind == "separate":
                    m = re.match(r'\s*HYPERLINK\s+"([^"]*)"', field["instr"])
                    field.update(link=m.group(1) if m else None, **{"in": False})
                elif kind == "end":
                    field.update(link=None, **{"in": False})
            elif t == "t":
                segs.append((c.text or "", link if link is not None else field["link"]))
            elif t in ("tab", "ptab"):
                segs.append(("\t", link))
            elif t in ("br", "cr"):
                segs.append(("\n", link))
            elif t == "noBreakHyphen":
                segs.append(("-", link))
            elif t in ("footnoteReference", "endnoteReference"):
                nid = c.get(f"{{{W}}}id")
                self.note_ids.setdefault(nid, len(self.note_ids) + 1)
                segs.append((f"[{self.note_ids[nid]}]", None))
            elif t in ("drawing", "pict", "object"):
                if not any(tag(x) == "txbxContent" for x in c.iter()):
                    self.images += 1
            else:
                self.runs(c, link, segs, field)


def read_pptx(z: zipfile.ZipFile) -> Document:
    pres = part(z, "ppt/presentation.xml")
    prels = rels(z, "ppt/presentation.xml")
    blocks: list[tuple[str, str]] = []
    hidden = images = charts = 0
    n = 0
    for sid in pres.iter(f"{{{P}}}sldId"):
        path = prels[sid.get(f"{{{R}}}id")][1]
        slide = part(z, path)
        n += 1
        if slide.get("show") == "0":
            hidden += 1
            continue
        srels = rels(z, path)
        s = Slide({rid: t for rid, (_, t, _) in srels.items()})
        s.shapes(slide.find(f"{{{P}}}cSld/{{{P}}}spTree"), (0, 0))
        images += s.images
        charts += s.charts
        title = " ".join(t for _, t in s.titles)
        blocks.append(("h", f"## Slide {n}" + (f": {title}" if title else "")))
        for _, _, kind, text in sorted(s.items, key=lambda x: x[:2]):
            blocks.append((kind, text))
        notes = next((t for _, (typ, t, ext) in srels.items() if typ == "notesSlide" and not ext), None)
        if notes:
            ns = Slide({})
            ns.shapes(part(z, notes).find(f"{{{P}}}cSld/{{{P}}}spTree"), (0, 0), notes=True)
            said = " ".join(text for *_, text in sorted(ns.items, key=lambda x: x[:2])).strip()
            if said:
                blocks.append(("p", "Speaker notes: " + " ".join(said.split())))
    if not n:
        raise DocumentError("the deck has no slides")
    not_shown = ["slide design"]
    if images:
        not_shown.append(f"{images} image{'s' * (images != 1)}")
    if charts:
        not_shown.append(f"{charts} chart{'s' * (charts != 1)}")
    if hidden:
        not_shown.append(f"{hidden} hidden slide{'s' * (hidden != 1)}")
    return Document(join_blocks(blocks), FORMATS[".pptx"], not_shown)


FURNITURE_PH = {"dt", "ftr", "sldNum", "hdr", "sldImg"}


class Slide:
    def __init__(self, links):
        self.links = links
        self.titles: list[tuple[tuple[int, int], str]] = []
        self.items: list[tuple[int, int, str, str]] = []  # (y, x, kind, text)
        self.images = self.charts = 0

    def shapes(self, tree, origin, notes=False):
        for sh in (tree if tree is not None else []):
            t = tag(sh)
            pos = self.position(sh, origin)
            if t == "grpSp":
                self.shapes(sh, pos, notes)
            elif t == "pic":
                self.images += 1
            elif t == "graphicFrame":
                data = sh.find(f".//{{{A}}}graphicData")
                uri = data.get("uri", "") if data is not None else ""
                tbl = sh.find(f".//{{{A}}}tbl")
                if tbl is not None:
                    rows = [[self.text(tc.find(f"{{{A}}}txBody"))[0] for tc in tr.findall(f"{{{A}}}tc")]
                            for tr in tbl.findall(f"{{{A}}}tr")]
                    self.items.append((*pos, "table", pipe_table(rows)))
                elif "chart" in uri:
                    self.charts += 1
            elif t == "sp":
                ph = sh.find(f"{{{P}}}nvSpPr/{{{P}}}nvPr/{{{P}}}ph")
                ptype = ph.get("type", "body" if ph.get("idx") else "obj") if ph is not None else None
                if ptype in FURNITURE_PH or (notes and ptype != "body"):
                    continue
                body = sh.find(f"{{{P}}}txBody")
                if body is None:
                    continue
                if ptype in ("title", "ctrTitle"):
                    text = " ".join(self.text(body)[0].split())
                    if text:
                        self.titles.append((pos, text))
                    continue
                bulleted = ptype in ("body", "obj") and not notes
                for line, lvl, bullet in self.text(body)[1]:
                    if bulleted and bullet is not False or bullet:
                        self.items.append((*pos, "item", "  " * lvl + "- " + line))
                    elif typed_item(line):
                        self.items.append((*pos, "item", typed_item(line)))
                    else:
                        self.items.append((*pos, "p", line))

    def position(self, sh, origin):
        off = sh.find(f"{{{P}}}xfrm/{{{A}}}off")  # tables and charts keep theirs in the slide namespace
        if off is None:
            off = sh.find(f".//{{{A}}}xfrm/{{{A}}}off")
        if off is None:
            return origin
        return int(off.get("y", 0)), int(off.get("x", 0))

    def text(self, body) -> tuple[str, list[tuple[str, int, bool | None]]]:
        """(all text, [(paragraph, level, bullet)]); bullet is None when the paragraph doesn't say."""
        paras = []
        for p in (body.findall(f"{{{A}}}p") if body is not None else []):
            segs = []
            for r in p:
                t = tag(r)
                if t in ("r", "fld"):
                    click = r.find(f"{{{A}}}rPr/{{{A}}}hlinkClick")
                    link = None
                    if click is not None:
                        rid = click.get(f"{{{R}}}id")
                        if rid or not click.get("action", "").startswith("ppaction://"):
                            link = self.links.get(rid, "")
                    segs.append((r.findtext(f"{{{A}}}t") or "", link))
                elif t == "br":
                    segs.append(("\n", None))
            line = "".join(s if link is None else md_link(s, link) for s, link in segs).strip()
            if not line:
                continue
            ppr = p.find(f"{{{A}}}pPr")
            lvl = int(ppr.get("lvl", "0")) if ppr is not None else 0
            bullet = None
            if ppr is not None and ppr.find(f"{{{A}}}buNone") is not None:
                bullet = False
            elif ppr is not None and (ppr.find(f"{{{A}}}buChar") is not None or ppr.find(f"{{{A}}}buAutoNum") is not None):
                bullet = True
            paras.append((" ".join(line.split()), lvl, bullet))
        return "\n".join(p for p, _, _ in paras), paras


PAGE_NUMBER = re.compile(r"^(?:page\s+)?\d{1,4}(?:\s*(?:of|/)\s*\d{1,4})?$", re.I)
ITEM = re.compile(r"^(?:- |\d{1,2}[.)]\s)")
END = re.compile(r"[.!?:;\"”')\]]$")


def read_pdf(name: str, data: bytes) -> Document:
    import io

    from pypdf import PdfReader

    # pypdf logs font and structure warnings that say nothing about the text it returns.
    logging.getLogger("pypdf").setLevel(logging.ERROR)

    try:
        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted and not reader.decrypt(""):
            raise DocumentError(f"can't read {name}: it's password-protected. Save a copy without the password.")
        pages = []
        for page in reader.pages:
            try:
                pages.append(page.extract_text() or "")
            except Exception:  # one damaged page shouldn't hide the rest; it's reported as unreadable
                pages.append("")
    except DocumentError:
        raise
    except Exception as e:  # pypdf raises many types on damaged files; any of them means unreadable
        raise DocumentError(f"can't read {name}: it isn't a readable PDF ({type(e).__name__}). "
                            "It may be damaged; try exporting it again.") from None
    empty = [i + 1 for i, t in enumerate(pages) if len(re.sub(r"\s", "", t)) < 10]
    if len(empty) == len(pages):
        raise DocumentError(f"can't read {name}: it has no text layer, so it's probably scanned or made of "
                            "images. Run it through text recognition (OCR) or export the text, then review that.")
    # Word's "Save as PDF" spaces words with tabs, which read back between every word.
    lines_by_page = [[" ".join(ln.split()) for ln in t.splitlines()] for t in pages]
    repeated = set()
    if len(pages) >= 3:
        seen = Counter(ln for lines in lines_by_page for ln in set(lines) if ln and len(ln) < 80)
        repeated = {ln for ln, c in seen.items() if c >= 0.6 * len(pages)}
    dropped = False
    kept = []
    for lines in lines_by_page:
        for ln in lines:
            if ln and (ln in repeated or PAGE_NUMBER.match(ln)):
                dropped = True
                continue
            kept.append(BULLET.sub("- ", ln))
        kept.append("")
    not_shown = ["tables as drawn (their cells read as lines)"]
    if dropped:
        not_shown.append("running headers and page numbers")
    if empty:
        one = len(empty) == 1
        not_shown.append(f"page{'' if one else 's'} {', '.join(map(str, empty))}, which "
                         f"{'has' if one else 'have'} no text (scans or images)")
    return Document(reflow(kept), FORMATS[".pdf"], not_shown)


def reflow(lines: list[str]) -> str:
    """PDF text comes as one line per printed line. Lines of a paragraph are
    joined so a claim split across a line break stays one sentence; a short
    unpunctuated line between paragraphs stays on its own, as a heading would."""
    blocks: list[tuple[str, str]] = []
    cur: list[str] = []
    kind = "p"

    def flush():
        nonlocal cur
        if cur:
            text = cur[0]
            for ln in cur[1:]:
                text += ln if text.endswith("-") and text[-2:-1].isalpha() else " " + ln
            blocks.append((kind, text))
        cur = []

    for i, ln in enumerate(lines):
        if not ln:
            flush()
            continue
        nxt = next((x for x in lines[i + 1:] if x), "")
        heading = (len(ln) <= 70 and len(ln.split()) <= 10 and not END.search(ln) and not ITEM.match(ln)
                   and (ln[0].isupper() or ln[0].isdigit()) and (not cur or END.search(cur[-1]))
                   and (nxt[:1].isupper() or ITEM.match(nxt) is not None))
        if ITEM.match(ln) or heading:
            flush()
            kind = "item" if ITEM.match(ln) else "p"
            cur = [ln]
            if heading:
                flush()
            continue
        if cur and END.search(cur[-1]) and (ln[0].isupper() or ln[0].isdigit()):
            flush()
        if not cur:
            kind = "p"
        cur.append(ln)
    flush()
    return join_blocks(blocks)
