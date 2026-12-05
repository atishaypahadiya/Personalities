"""Word-free .docx and .pptx for the held-out sets: build them from simple HTML or JSON drafts with
python-docx and python-pptx, apply find-and-replace edits inside one paragraph, and make PDFs with
LibreOffice. Paragraphs are read back the way the blind planter reads them, so every edit is checked
against the text it was planned on."""

import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

import docx
import pptx
from docx.oxml.ns import qn
from docx.text.paragraph import Paragraph
from lxml import html as lhtml

SOFFICE = next((p for p in ("/Applications/LibreOffice.app/Contents/MacOS/soffice", shutil.which("soffice") or "")
                if p and Path(p).exists()), None)


class EditError(Exception):
    pass


def _cell_text(el) -> list[str]:
    """An HTML element's text as lines, split at <br>."""
    lines, cur = [], [el.text or ""]
    for child in el:
        if child.tag == "br":
            lines.append("".join(cur))
            cur = [child.tail or ""]
        else:
            cur.append(child.text_content() + (child.tail or ""))
    lines.append("".join(cur))
    return [" ".join(line.split()) for line in lines]


def _add_lines(par, lines: list[str], bold: bool = False):
    for i, line in enumerate(lines):
        run = par.add_run(line)
        run.bold = bold or None
        if i < len(lines) - 1:
            run.add_break()


def build_docx(draft: Path, out: Path):
    """A .docx from an HTML draft that uses only h1-h3, p, ul, ol, li, table, tr, th, td and br."""
    tree = lhtml.fromstring(draft.read_bytes())
    body = tree.find("body")
    d = docx.Document()
    for el in body:
        if el.tag in ("h1", "h2", "h3"):
            _add_lines(d.add_heading(level=int(el.tag[1])), _cell_text(el))
        elif el.tag == "p":
            _add_lines(d.add_paragraph(), _cell_text(el))
        elif el.tag in ("ul", "ol"):
            style = "List Bullet" if el.tag == "ul" else "List Number"
            for li in el.iter("li"):
                _add_lines(d.add_paragraph(style=style), _cell_text(li))
        elif el.tag == "table":
            rows = list(el.iter("tr"))
            width = max(len(r.findall("th") + r.findall("td")) for r in rows)
            table = d.add_table(rows=len(rows), cols=width)
            table.style = "Table Grid"
            for r, tr in enumerate(rows):
                for c, cell in enumerate([x for x in tr if x.tag in ("th", "td")]):
                    par = table.cell(r, c).paragraphs[0]
                    _add_lines(par, _cell_text(cell), bold=cell.tag == "th")
        else:
            raise ValueError(f"{draft.name}: no rule for <{el.tag}>")
    _plain_properties(d.core_properties, tree.findtext(".//title") or "")
    d.save(out)


def _plain_properties(props, title: str):
    """The library's own author, dates and comments would mark the file as generated."""
    from datetime import datetime
    now = datetime.now().replace(microsecond=0)
    props.author = props.last_modified_by = ""
    props.comments = props.keywords = props.subject = ""
    props.title = title
    props.created = props.modified = now
    props.revision = 1


def build_pptx(draft: Path, out: Path):
    """A .pptx from a JSON list of slides: {layout: title|text, title, bullets, notes}."""
    p = pptx.Presentation()
    layouts = {"title": p.slide_layouts[0], "text": p.slide_layouts[1]}
    for s in json.loads(draft.read_text()):
        slide = p.slides.add_slide(layouts[s["layout"]])
        slide.shapes.title.text = s["title"]
        frame = slide.placeholders[1].text_frame
        for i, b in enumerate(s["bullets"]):
            par = frame.paragraphs[0] if i == 0 else frame.add_paragraph()
            par.text = b
        if s.get("notes"):
            slide.notes_slide.notes_text_frame.text = s["notes"]
    _plain_properties(p.core_properties, json.loads(draft.read_text())[0]["title"])
    p.save(out)


def _replace_in(paragraphs, find: str, repl: str, what: str):
    """Replace find in the one paragraph holding it, after merging that paragraph's runs into its first
    (a find can span runs; merging keeps the first run's formatting for the whole paragraph)."""
    hits = [(p, t) for p, t in paragraphs if find in t]
    n = sum(t.count(find) for _, t in hits)
    if n != 1:
        raise EditError(f"find matches {n} times in the {what}, needs exactly 1")
    (plain, set_text), text = hits[0]
    if not plain:
        # Merging runs would lose or move a link, field, drawing or break here; the drafts never make one.
        raise EditError("find is in a paragraph with a link, field, drawing or break, which this editor leaves alone")
    set_text(text.replace(find, repl))


UNSAFE_DOCX = [qn(t) for t in ("w:hyperlink", "w:fldSimple", "w:fldChar", "w:drawing", "w:noBreakHyphen", "w:sym")]


def _docx_paras(d):
    for el in d.element.body.iter(qn("w:p")):
        par = Paragraph(el, d)
        plain = next(el.iter(*UNSAFE_DOCX), None) is None
        if any(r.element.find(qn("w:br")) is not None for r in par.runs):
            # Line breaks stay as they are: a find never crosses one (the planter refuses them).
            for r in par.runs:
                yield (plain, _run_setter(r)), r.text
        else:
            yield (plain and bool(par.runs), _para_setter(par)), par.text


def _para_setter(par):
    def set_text(new):
        runs = par.runs
        runs[0].text = new
        for r in runs[1:]:
            r.element.getparent().remove(r.element)
    return set_text


def _run_setter(run):
    def set_text(new):
        run.text = new
    return set_text


def edit_docx(src: Path, out: Path, edits: list[dict]):
    d = docx.Document(src)
    for i, e in enumerate(edits, 1):
        try:
            _replace_in(list(_docx_paras(d)), e["find"], e["replace"], "document")
        except EditError as err:
            raise EditError(f"edit {i}: {err}") from None
    d.save(out)


def _pptx_paras(p):
    def frames(shapes):
        for sh in shapes:
            if sh.has_text_frame:
                yield sh.text_frame
            if getattr(sh, "has_table", False) and sh.has_table:
                for row in sh.table.rows:
                    for cell in row.cells:
                        yield cell.text_frame
    for slide in p.slides:
        if any(sh.shape_type == 6 for sh in slide.shapes):
            # Grouped shapes hold text this editor doesn't walk; the planter's reader does.
            raise EditError("a slide has grouped shapes, which this editor doesn't edit")
        boxes = list(frames(slide.shapes))
        if slide.has_notes_slide:
            boxes.append(slide.notes_slide.notes_text_frame)
        for frame in boxes:
            for par in frame.paragraphs:
                def set_text(new, par=par):
                    runs = par.runs
                    runs[0].text = new
                    for r in runs[1:]:
                        r._r.getparent().remove(r._r)
                if par.runs:
                    plain = next(par._p.iter(qn("a:br"), qn("a:fld")), None) is None
                    yield (plain, set_text), "".join(r.text for r in par.runs)


def edit_pptx(src: Path, out: Path, edits: list[dict]):
    p = pptx.Presentation(src)
    for i, e in enumerate(edits, 1):
        try:
            _replace_in(list(_pptx_paras(p)), e["find"], e["replace"], "slides, tables and notes")
        except EditError as err:
            raise EditError(f"edit {i}: {err}") from None
    p.save(out)


def preflight():
    """Stop before any work if the PDF and render tools are missing."""
    if SOFFICE is None:
        raise EditError("LibreOffice isn't installed (brew install --cask libreoffice)")
    try:
        import pymupdf  # noqa: F401
    except ImportError:
        raise EditError("PyMuPDF isn't installed (uv add --group planting pymupdf)") from None


def to_pdf(src: Path, out: Path):
    """LibreOffice, headless, with its own throwaway profile so it never touches a running copy."""
    if SOFFICE is None:
        raise EditError("LibreOffice isn't installed (brew install --cask libreoffice)")
    # A fresh profile's first start sometimes exits before converting; one retry covers it.
    for attempt in (1, 2):
        with tempfile.TemporaryDirectory() as tmp:
            profile = Path(tmp) / "profile"
            try:
                r = subprocess.run([SOFFICE, f"-env:UserInstallation={profile.as_uri()}", "--headless",
                                    "--convert-to", "pdf", "--outdir", tmp, str(src)],
                                   capture_output=True, text=True, timeout=300)
            except subprocess.TimeoutExpired:
                raise EditError(f"LibreOffice took over 300 s converting {src.suffix} to PDF") from None
            made = Path(tmp) / (src.stem + ".pdf")
            if not r.returncode and made.exists():
                shutil.move(made, out)
                return
    raise EditError(f"LibreOffice couldn't convert {src.suffix} to PDF (exit {r.returncode})")


def _words(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", text.casefold())


def render_check(path: Path, expected: str, images: Path | None = None) -> tuple[int, float]:
    """(pages, share of expected words found in order) after rendering the file to PDF and its pages to images.
    Only counts come back, so it can run on flawed files nobody may read."""
    import difflib

    import pymupdf
    with tempfile.TemporaryDirectory() as tmp:
        pdf = path if path.suffix == ".pdf" else Path(tmp) / "render.pdf"
        if pdf != path:
            to_pdf(path, pdf)
        doc = pymupdf.open(pdf)
        text = []
        for i, page in enumerate(doc, 1):
            text.append(page.get_text())
            pix = page.get_pixmap(dpi=60)
            if images is not None:
                images.mkdir(parents=True, exist_ok=True)
                pix.save(images / f"{path.stem}-p{i}.png")
        pages = doc.page_count
    want, got = _words(expected), _words("\n".join(text))
    sm = difflib.SequenceMatcher(a=want, b=got, autojunk=False)
    return pages, sum(b.size for b in sm.get_matching_blocks()) / max(1, len(want))
