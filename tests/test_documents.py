import asyncio
import re
import io
import zipfile

import pytest
from pypdf import PdfReader, PdfWriter

from council import documents, facts
from council.inputs import InputError, dead_links, load, read_source

W = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main" ' \
    'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships" ' \
    'xmlns:mc="http://schemas.openxmlformats.org/markup-compatibility/2006"'
PNS = 'xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" ' \
      'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main" ' \
      'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"'
RELS = '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">{}</Relationships>'
LINK = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/"


async def count(text: str) -> int:
    return len(text) // 4


def zipped(path, parts):
    with zipfile.ZipFile(path, "w") as z:
        for name, xml in parts.items():
            z.writestr(name, xml)
    return path


def para(text, style=None, num=None):
    ppr = ""
    if style or num:
        ppr = "<w:pPr>" + (f'<w:pStyle w:val="{style}"/>' if style else "") + \
              (f'<w:numPr><w:ilvl w:val="{num[1]}"/><w:numId w:val="{num[0]}"/></w:numPr>' if num else "") + "</w:pPr>"
    return f"<w:p>{ppr}<w:r><w:t>{text}</w:t></w:r></w:p>"


def docx(path, body, links=(), comments=0, footnotes=""):
    styles = (f'<w:styles {W}>'
              '<w:style w:styleId="Title"><w:name w:val="Title"/></w:style>'
              '<w:style w:styleId="berschrift1"><w:name w:val="heading 1"/></w:style>'
              '<w:style w:styleId="Heading2"><w:name w:val="heading 2"/></w:style>'
              '<w:style w:styleId="TOC1"><w:name w:val="toc 1"/></w:style></w:styles>')
    numbering = (f'<w:numbering {W}>'
                 '<w:abstractNum w:abstractNumId="0"><w:lvl w:ilvl="0"><w:numFmt w:val="bullet"/></w:lvl></w:abstractNum>'
                 '<w:abstractNum w:abstractNumId="1"><w:lvl w:ilvl="0"><w:numFmt w:val="decimal"/></w:lvl>'
                 '<w:lvl w:ilvl="1"><w:numFmt w:val="lowerLetter"/></w:lvl></w:abstractNum>'
                 '<w:num w:numId="1"><w:abstractNumId w:val="0"/></w:num>'
                 '<w:num w:numId="2"><w:abstractNumId w:val="1"/></w:num></w:numbering>')
    parts = {"word/document.xml": f"<w:document {W}><w:body>{body}</w:body></w:document>",
             "word/styles.xml": styles, "word/numbering.xml": numbering,
             "word/_rels/document.xml.rels": RELS.format("".join(
                 f'<Relationship Id="{rid}" Type="{LINK}hyperlink" Target="{t}" TargetMode="External"/>'
                 for rid, t in links))}
    if comments:
        parts["word/comments.xml"] = f"<w:comments {W}>" + '<w:comment w:id="1"/>' * comments + "</w:comments>"
    if footnotes:
        parts["word/footnotes.xml"] = f"<w:footnotes {W}>{footnotes}</w:footnotes>"
    return zipped(path, parts)


def test_word_headings_lists_tables_and_links_become_markdown(tmp_path):
    body = (para("Fair plan", "Title") + para("The day", "berschrift1") + para("Sessions:")
            + para("Knots", num=("1", 0)) + para("Tides", num=("1", 0))
            + para("Book the hall", num=("2", 0)) + para("Deposit", num=("2", 1)) + para("Order food", num=("2", 0))
            + para("Budget", "Heading2")
            + "<w:tbl><w:tr><w:tc>" + para("Item") + "</w:tc><w:tc>" + para("Cost") + "</w:tc></w:tr>"
            + "<w:tr><w:tc>" + para("Hall | room") + "</w:tc><w:tc>" + para("£300") + "</w:tc></w:tr></w:tbl>"
            + '<w:p><w:r><w:t xml:space="preserve">Read the </w:t></w:r><w:hyperlink r:id="rId1"><w:r><w:t>guide</w:t>'
            + '</w:r></w:hyperlink><w:r><w:t xml:space="preserve"> or the </w:t></w:r><w:hyperlink r:id="rId2"><w:r>'
            + "<w:t>form</w:t></w:r></w:hyperlink><w:r><w:t>.</w:t></w:r></w:p>")
    d = documents.read(docx(tmp_path / "plan.docx", body, [("rId1", "https://fair.example/guide"), ("rId2", "#")]))
    assert "- Knots\n- Tides" in d.text and "1. Book the hall\n  1. Deposit\n2. Order food" in d.text
    assert "# The day" in d.text and "## Budget" in d.text and "| Hall \\| room | £300 |" in d.text
    assert [f["quote"] for f in facts.find(d.text, dead_links(d.text))["certain"]] == ["form"]


def test_word_leaves_out_what_a_reader_wouldnt_see_and_says_so(tmp_path):
    body = (para("Contents", "TOC1")
            + '<w:p><w:r><w:t xml:space="preserve">Open </w:t></w:r><w:del><w:r><w:delText>never</w:delText></w:r>'
            + '</w:del><w:ins><w:r><w:t>daily</w:t></w:r></w:ins><w:r><w:footnoteReference w:id="2"/></w:r></w:p>'
            + '<w:p><w:r><mc:AlternateContent><mc:Choice><w:drawing><w:txbxContent>' + para("Box text")
            + '</w:txbxContent></w:drawing></mc:Choice><mc:Fallback><w:pict><w:txbxContent>' + para("Box text")
            + "</w:txbxContent></w:pict></mc:Fallback></mc:AlternateContent></w:r></w:p>"
            + "<w:p><w:r><w:drawing/></w:r></w:p>" + para("• Typed bullet") + para("2\tTyped number"))
    notes = '<w:footnote w:type="separator" w:id="0"/><w:footnote w:id="2">' + para("Except holidays.") + "</w:footnote>"
    d = documents.read(docx(tmp_path / "t.docx", body, comments=2, footnotes=notes))
    assert d.text.count("Box text") == 1 and "never" not in d.text and "Contents" not in d.text
    assert "Open daily[1]" in d.text and "## Footnotes\n\n[1] Except holidays." in d.text
    assert "- Typed bullet\n2. Typed number" in d.text
    assert d.note() == ("Read from a Word document. Not shown: layout and formatting, 1 image, 2 reviewer comments, "
                        "the table of contents, tracked changes (the text reads as if they were accepted).")


def slide(shapes, show=True):
    return f'<p:sld {PNS}{"" if show else " show=\"0\""}><p:cSld><p:spTree>{shapes}</p:spTree></p:cSld></p:sld>'


def shape(ph, paras, y=0):
    nv = f'<p:nvSpPr><p:nvPr><p:ph type="{ph}"/></p:nvPr></p:nvSpPr>' if ph else "<p:nvSpPr><p:nvPr/></p:nvSpPr>"
    return (f'<p:sp>{nv}<p:spPr><a:xfrm><a:off x="0" y="{y}"/></a:xfrm></p:spPr><p:txBody>'
            + "".join(paras) + "</p:txBody></p:sp>")


def ap(text, lvl=0, extra="", link=None):
    rpr = f'<a:rPr><a:hlinkClick r:id="{link}"/></a:rPr>' if link else ""
    return f'<a:p><a:pPr lvl="{lvl}">{extra}</a:pPr><a:r>{rpr}<a:t>{text}</a:t></a:r></a:p>'


def test_slides_read_in_order_with_titles_bullets_tables_links_and_notes(tmp_path):
    s1 = slide(shape(None, [ap("Footnote box")], y=900) + shape("title", [ap("Pricing")])
               + shape("body", [ap("Three tiers"), ap("Monthly", 1), ap("A plain line", extra="<a:buNone/>"),
                                ap("Sign up", link="rId5")], y=100)
               + shape("sldNum", [ap("1")], y=1000)
               + '<p:graphicFrame><p:xfrm><a:off x="0" y="500"/></p:xfrm><a:graphic><a:graphicData uri="table">'
               + "<a:tbl><a:tr><a:tc><a:txBody>" + ap("Tier") + "</a:txBody></a:tc><a:tc><a:txBody>" + ap("Price")
               + "</a:txBody></a:tc></a:tr></a:tbl></a:graphicData></a:graphic></p:graphicFrame><p:pic/>")
    notes = (f'<p:notes {PNS}><p:cSld><p:spTree>' + shape("sldImg", [ap("x")]) + shape("body", [ap("Say the price slowly.")])
             + "</p:spTree></p:cSld></p:notes>")
    parts = {
        "ppt/presentation.xml": f'<p:presentation {PNS}><p:sldIdLst><p:sldId r:id="rId1"/><p:sldId r:id="rId2"/>'
                                '</p:sldIdLst></p:presentation>',
        "ppt/_rels/presentation.xml.rels": RELS.format(
            f'<Relationship Id="rId1" Type="{LINK}slide" Target="slides/slide1.xml"/>'
            f'<Relationship Id="rId2" Type="{LINK}slide" Target="slides/slide2.xml"/>'),
        "ppt/slides/slide1.xml": s1,
        "ppt/slides/slide2.xml": slide(shape("title", [ap("Draft")]), show=False),
        "ppt/slides/_rels/slide1.xml.rels": RELS.format(
            f'<Relationship Id="rId5" Type="{LINK}hyperlink" Target="https://shop.example/join" TargetMode="External"/>'
            f'<Relationship Id="rId9" Type="{LINK}notesSlide" Target="../notesSlides/notesSlide1.xml"/>'),
        "ppt/notesSlides/notesSlide1.xml": notes,
    }
    d = documents.read(zipped(tmp_path / "deck.pptx", parts))
    assert d.text == ("## Slide 1: Pricing\n\n- Three tiers\n  - Monthly\n\nA plain line\n\n"
                      "- [Sign up](https://shop.example/join)\n\n| Tier | Price |\n|---|---|\n\nFootnote box\n\n"
                      "Speaker notes: Say the price slowly.")
    assert d.note() == "Read from a PowerPoint deck. Not shown: layout and formatting, slide design, 1 image, 1 hidden slide."


def pdf(pages: list[list[str]]) -> bytes:
    """A minimal PDF with one line of Helvetica per string."""
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", None, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for lines in pages:
        ops = "".join(f"BT /F1 11 Tf 72 {760 - 14 * i} Td ({ln}) Tj ET\n" for i, ln in enumerate(lines))
        objs.append(f"<< /Length {len(ops)} >>\nstream\n{ops}endstream")
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Resources << /Font << /F1 3 0 R >> >> "
                    f"/Contents {len(objs)} 0 R >>")
        kids.append(f"{len(objs)} 0 R")
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    out, offsets = b"%PDF-1.4\n", []
    for i, o in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{o}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


def test_pdf_lines_join_into_paragraphs_and_page_furniture_goes(tmp_path):
    page = lambda n, body: ["Fair plan 2026"] + body + [str(n)]  # noqa: E731
    f = tmp_path / "plan.pdf"
    f.write_bytes(pdf([page(1, ["The fair has 85 active", "members this year.", "Budget", "We will spend", "less."]),
                       page(2, ["- Knots", "- Tides"]), page(3, ["The end."])]))
    d = documents.read(f)
    assert d.text == "The fair has 85 active members this year.\n\nBudget\n\nWe will spend less.\n\n- Knots\n- Tides\n\nThe end."
    assert "running headers and page numbers" in d.note()


def test_pdf_words_spaced_with_tabs_read_with_single_spaces(tmp_path):
    f = tmp_path / "letter.pdf"
    f.write_bytes(pdf([["Dear\\tparents,\\t\\ton Thursday   14 May the coach leaves at 8:45."]]))
    assert documents.read(f).text == "Dear parents, on Thursday 14 May the coach leaves at 8:45."


def test_pdfs_without_text_or_with_a_password_are_refused(tmp_path):
    (tmp_path / "scan.pdf").write_bytes(pdf([[], []]))
    with pytest.raises(documents.DocumentError, match="no text layer"):
        documents.read(tmp_path / "scan.pdf")
    for user, readable in (("secret", False), ("", True)):
        w = PdfWriter(clone_from=PdfReader(io.BytesIO(pdf([["Opening hours are nine to five."]]))))
        w.encrypt(user_password=user, owner_password="owner", algorithm="AES-128")
        buf = io.BytesIO()
        w.write(buf)
        (tmp_path / "locked.pdf").write_bytes(buf.getvalue())
        if readable:
            assert documents.read(tmp_path / "locked.pdf").text == "Opening hours are nine to five."
        else:
            with pytest.raises(documents.DocumentError, match="password-protected"):
                documents.read(tmp_path / "locked.pdf")


def test_damaged_or_disguised_office_files_fail_loudly(tmp_path):
    (tmp_path / "a.docx").write_bytes(b"not a zip at all")
    (tmp_path / "b.pptx").write_bytes(documents.OLE_MAGIC + b"\0" * 100)
    (tmp_path / "c.pdf").write_bytes(b"%PDF-1.4 garbage")
    with pytest.raises(documents.DocumentError, match="a.docx: it isn't a readable Word document"):
        documents.read(tmp_path / "a.docx")
    with pytest.raises(documents.DocumentError, match="b.pptx: it's password-protected, or an older Office file"):
        documents.read(tmp_path / "b.pptx")
    with pytest.raises(documents.DocumentError, match="c.pdf: it isn't a readable PDF"):
        documents.read(tmp_path / "c.pdf")
    zipped(tmp_path / "d.pptx", {"ppt/presentation.xml": f"<p:presentation {PNS}/>"})
    with pytest.raises(documents.DocumentError, match="d.pptx: the deck has no slides"):
        documents.read(tmp_path / "d.pptx")


def test_a_document_is_reviewed_through_its_digest_with_the_checks(tmp_path):
    body = para("Shop") + '<w:p><w:hyperlink r:id="rId1"><w:r><w:t>Order here</w:t></w:r></w:hyperlink></w:p>'
    w = asyncio.run(load(str(docx(tmp_path / "shop.docx", body, [("rId1", "#")])), 6000, count, about="a shop page"))
    assert w.digest == {"kind": "document", "version": 3} and w.title == "shop.docx"
    assert w.text.startswith("Read from a Word document. Not shown: layout and formatting.\n")
    assert "\n## Text\n\nShop\n\n[Order here](#)" in w.text
    assert [f["quote"] for f in w.found["certain"]] == ["Order here"]


def test_files_that_arent_text_are_refused_never_reviewed_as_bytes(tmp_path):
    cases = {"old.doc": b"x", "notes.rtf": b"{\\rtf1 hi}", "sheet.xlsx": b"PK\x03\x04\0\0",
             "photo.png": b"\x89PNG\r\n\x1a\n\0\0", "blob.dat": b"ab\0cd", "latin.txt": "caf\xe9".encode("latin-1")}
    for name, data in cases.items():
        (tmp_path / name).write_bytes(data)
    msgs = {}
    for name in cases:
        with pytest.raises(InputError) as e:
            read_source(str(tmp_path / name))
        msgs[name] = str(e.value)
    assert msgs["old.doc"] == "can't read old.doc: an older Word file: save it as .docx"
    assert msgs["notes.rtf"].startswith("can't read notes.rtf: rich text")
    assert msgs["sheet.xlsx"].startswith("can't read sheet.xlsx: a spreadsheet")
    assert msgs["photo.png"].startswith("can't read photo.png: it isn't text")
    assert msgs["blob.dat"].startswith("can't read blob.dat: it isn't text")
    assert msgs["latin.txt"].startswith("can't read latin.txt: it isn't UTF-8 text")
    (tmp_path / "wide.txt").write_bytes("Café hours".encode("utf-16"))
    assert read_source(str(tmp_path / "wide.txt"))[2] == "Café hours"


def test_a_mistyped_file_name_is_a_missing_file_not_the_work():
    for arg in ("letter.docx", "minutes.pdf", "plan.md"):
        with pytest.raises(InputError, match="no such file"):
            read_source(arg)
    for arg in ("Should we open on Sundays?", "v1.2", "dark mode"):
        assert read_source(arg)[2] == arg


def test_office_fixtures_are_built_from_their_sources_and_read_back_as_written(tmp_path):
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("office_fixture", Path("scripts/office_fixture.py"))
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    sources = sorted(Path("tests/fixtures/eval").glob("*/src/*.md"))
    assert sources
    for src in sources:
        fixture = next(src.parent.parent.glob(f"{src.stem}.*"))
        out = tmp_path / fixture.name
        getattr(build, fixture.suffix[1:])(src.read_text(), out)
        assert out.read_bytes() == fixture.read_bytes(), f"{fixture} is out of date: rebuild it from {src}"
        words = lambda t: [w for w in re.findall(r"[\w£%,.'-]+", t) if not re.fullmatch(r"[-.,]+|Slide|\d", w)]  # noqa: E731
        assert words(documents.read(fixture).text) == words(src.read_text()), fixture
