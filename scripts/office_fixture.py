"""Build a .docx or .pptx eval fixture from a Markdown source, using the
structures Word and PowerPoint save (heading styles, list numbering, tables,
link relationships, slide placeholders), so a fixture's text is written once
and reviewed as the document it would arrive as.

Markdown it understands: '# ' title, '## ' heading (a new slide in a deck),
paragraphs, '- ' and '1. ' list items, pipe tables, [text](target) links and
**bold**. Usage: uv run python scripts/office_fixture.py SRC.md OUT.docx|OUT.pptx
"""

import re
import sys
import zipfile
from pathlib import Path
from xml.sax.saxutils import escape, quoteattr

WNS = ('xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" '
       'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"')
PNS = ('xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
       'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" '
       'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"')
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"
PKG = '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{}</Relationships>'
TOKEN = re.compile(r"\[([^\]]*)\]\(([^)]*)\)|\*\*(.+?)\*\*")


def blocks(md: str) -> list[tuple[str, object]]:
    """('title'|'h'|'p'|'bullet'|'number'|'table', text or rows)."""
    out, table = [], []
    for line in md.splitlines() + [""]:
        s = line.strip()
        if s.startswith("|") and s.endswith("|"):
            cells = [c.strip() for c in s.strip("|").split("|")]
            if not all(re.fullmatch(r":?-{2,}:?", c) for c in cells):
                table.append(cells)
            continue
        if table:
            out.append(("table", table))
            table = []
        if not s:
            continue
        if s.startswith("## "):
            out.append(("h", s[3:]))
        elif s.startswith("# "):
            out.append(("title", s[2:]))
        elif s.startswith("- "):
            out.append(("bullet", s[2:]))
        elif m := re.match(r"\d+\.\s+(.*)", s):
            out.append(("number", m.group(1)))
        else:
            out.append(("p", s))
    return out


def spans(text: str) -> list[tuple[str, str | None, bool]]:
    """(text, link target or None, bold)."""
    out, i = [], 0
    for m in TOKEN.finditer(text):
        if m.start() > i:
            out.append((text[i:m.start()], None, False))
        if m.group(3) is not None:
            out.append((m.group(3), None, True))
        else:
            out.append((m.group(1), m.group(2), False))
        i = m.end()
    if i < len(text):
        out.append((text[i:], None, False))
    return out


def docx(md: str, out: Path):
    links: list[str] = []

    def runs(text):
        xml = ""
        for t, target, bold in spans(text):
            run = f'<w:r>{"<w:rPr><w:b/></w:rPr>" if bold else ""}<w:t xml:space="preserve">{escape(t)}</w:t></w:r>'
            if target is None:
                xml += run
            else:
                links.append(target)
                xml += f'<w:hyperlink r:id="rIdL{len(links)}">{run}</w:hyperlink>'
        return xml

    def para(text, style=None, num=None):
        ppr = (f'<w:pStyle w:val="{style}"/>' if style else "") + \
              (f'<w:numPr><w:ilvl w:val="0"/><w:numId w:val="{num}"/></w:numPr>' if num else "")
        return f"<w:p>{f'<w:pPr>{ppr}</w:pPr>' if ppr else ''}{runs(text)}</w:p>"

    body, list_no = "", 0
    prev = None
    for kind, v in blocks(md):
        if kind == "number" and prev != "number":
            list_no += 1
        if kind == "title":
            body += para(v, "Title")
        elif kind == "h":
            body += para(v, "Heading1")
        elif kind == "bullet":
            body += para(v, num=1)
        elif kind == "number":
            body += para(v, num=1 + list_no)
        elif kind == "table":
            body += "<w:tbl>" + "".join("<w:tr>" + "".join(f"<w:tc>{para(c)}</w:tc>" for c in row) + "</w:tr>"
                                        for row in v) + "</w:tbl>"
        else:
            body += para(v)
        prev = kind
    nums = "".join(f'<w:abstractNum w:abstractNumId="{i}"><w:lvl w:ilvl="0"><w:start w:val="1"/>'
                   f'<w:numFmt w:val="{"bullet" if i == 0 else "decimal"}"/></w:lvl></w:abstractNum>'
                   for i in range(list_no + 1))
    nums += "".join(f'<w:num w:numId="{i + 1}"><w:abstractNumId w:val="{i}"/></w:num>' for i in range(list_no + 1))
    styles = "".join(f'<w:style w:type="paragraph" w:styleId="{sid}"><w:name w:val="{name}"/></w:style>'
                     for sid, name in (("Title", "Title"), ("Heading1", "heading 1")))
    parts = {
        "[Content_Types].xml": (
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/word/document.xml" ContentType="application/vnd.openxmlformats-officedocument.'
            'wordprocessingml.document.main+xml"/>'
            '<Override PartName="/word/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.'
            'wordprocessingml.styles+xml"/>'
            '<Override PartName="/word/numbering.xml" ContentType="application/vnd.openxmlformats-officedocument.'
            'wordprocessingml.numbering+xml"/></Types>'),
        "_rels/.rels": PKG.format(f'<Relationship Id="rId1" Type="{REL}officeDocument" Target="word/document.xml"/>'),
        "word/document.xml": f"<w:document {WNS}><w:body>{body}</w:body></w:document>",
        "word/styles.xml": f"<w:styles {WNS}>{styles}</w:styles>",
        "word/numbering.xml": f"<w:numbering {WNS}>{nums}</w:numbering>",
        "word/_rels/document.xml.rels": PKG.format(
            f'<Relationship Id="rIdS" Type="{REL}styles" Target="styles.xml"/>'
            f'<Relationship Id="rIdN" Type="{REL}numbering" Target="numbering.xml"/>'
            + "".join(f'<Relationship Id="rIdL{i}" Type="{REL}hyperlink" Target={quoteattr(t)} TargetMode="External"/>'
                      for i, t in enumerate(links, 1))),
    }
    write(out, parts)


def pptx(md: str, out: Path):
    slides: list[tuple[str, list]] = []
    for kind, v in blocks(md):
        if kind in ("h", "title"):
            slides.append((v, []))
        elif slides:
            slides[-1][1].append((kind, v))
    parts, pres_rels = {}, []
    for n, (title, items) in enumerate(slides, 1):
        links: list[str] = []

        def text_runs(text):
            xml = ""
            for t, target, bold in spans(text):
                rpr = ""
                if target is not None:
                    links.append(target)
                    rpr = f'<a:hlinkClick r:id="rIdL{len(links)}"/>'
                attrs = ' b="1"' if bold else ""
                xml += f"<a:r><a:rPr lang=\"en-GB\"{attrs}>{rpr}</a:rPr><a:t>{escape(t)}</a:t></a:r>"
            return xml

        def sp(i, ph, paras, y):
            return (f'<p:sp><p:nvSpPr><p:cNvPr id="{i}" name="s{i}"/><p:cNvSpPr/><p:nvPr><p:ph type="{ph}"/></p:nvPr>'
                    f'</p:nvSpPr><p:spPr><a:xfrm><a:off x="457200" y="{y}"/><a:ext cx="8229600" cy="1000000"/></a:xfrm>'
                    f"</p:spPr><p:txBody><a:bodyPr/>{paras}</p:txBody></p:sp>")

        shapes = sp(2, "title", f"<a:p>{text_runs(title)}</a:p>", 300000)
        body = ""
        y = 1500000
        for kind, v in items:
            if kind == "table":
                rows = "".join("<a:tr h=\"370840\">" + "".join(f"<a:tc><a:txBody><a:bodyPr/><a:p>{text_runs(c)}</a:p>"
                                                                "</a:txBody></a:tc>" for c in row) + "</a:tr>"
                               for row in v)
                shapes += (f'<p:graphicFrame><p:nvGraphicFramePr><p:cNvPr id="9" name="t"/><p:cNvGraphicFramePr/><p:nvPr/>'
                           f'</p:nvGraphicFramePr><p:xfrm><a:off x="457200" y="{y + 1000000}"/><a:ext cx="8229600" '
                           f'cy="1500000"/></p:xfrm><a:graphic><a:graphicData uri="http://schemas.openxmlformats.org/'
                           f'drawingml/2006/table"><a:tbl>{rows}</a:tbl></a:graphicData></a:graphic></p:graphicFrame>')
            else:
                bullet = "" if kind in ("bullet", "number") else "<a:buNone/>"
                body += f"<a:p><a:pPr>{bullet}</a:pPr>{text_runs(v)}</a:p>"
        if body:
            shapes += sp(3, "body", body, y)
        parts[f"ppt/slides/slide{n}.xml"] = f"<p:sld {PNS}><p:cSld><p:spTree>{shapes}</p:spTree></p:cSld></p:sld>"
        parts[f"ppt/slides/_rels/slide{n}.xml.rels"] = PKG.format("".join(
            f'<Relationship Id="rIdL{i}" Type="{REL}hyperlink" Target={quoteattr(t)} TargetMode="External"/>'
            for i, t in enumerate(links, 1)))
        pres_rels.append(f'<Relationship Id="rId{n}" Type="{REL}slide" Target="slides/slide{n}.xml"/>')
    ids = "".join(f'<p:sldId id="{255 + n}" r:id="rId{n}"/>' for n in range(1, len(slides) + 1))
    parts["ppt/presentation.xml"] = f'<p:presentation {PNS}><p:sldIdLst>{ids}</p:sldIdLst></p:presentation>'
    parts["ppt/_rels/presentation.xml.rels"] = PKG.format("".join(pres_rels))
    parts["_rels/.rels"] = PKG.format(f'<Relationship Id="rId1" Type="{REL}officeDocument" Target="ppt/presentation.xml"/>')
    parts["[Content_Types].xml"] = (
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/ppt/presentation.xml" ContentType="application/vnd.openxmlformats-officedocument.'
        'presentationml.presentation.main+xml"/>'
        + "".join(f'<Override PartName="/ppt/slides/slide{n}.xml" ContentType="application/vnd.openxmlformats-'
                  'officedocument.presentationml.slide+xml"/>' for n in range(1, len(slides) + 1)) + "</Types>")
    write(out, parts)


def write(out: Path, parts: dict[str, str]):
    # A fixed timestamp, so rebuilding an unchanged source gives an identical file.
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, xml in sorted(parts.items()):
            z.writestr(zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0)), xml)


if __name__ == "__main__":
    src, out = Path(sys.argv[1]), Path(sys.argv[2])
    {".docx": docx, ".pptx": pptx}[out.suffix](src.read_text(), out)
