import json
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
docx = pytest.importorskip("docx")
pptx = pytest.importorskip("pptx")
import office_files as of  # noqa: E402
from plant_flaws_blind import docx_paragraphs, pptx_paragraphs  # noqa: E402

HTML = """<!doctype html><html><head><meta charset="utf-8"><title>t</title></head><body>
<h1>Street party</h1>
<p>Fenwick Rowe Ltd<br>12 Mill Lane<br>Phone 01632 960527</p>
<h2>Timings</h2>
<ul><li>Road closed 10:00 to 20:00.</li><li>Party from 12:00.</li></ul>
<ol><li>Set up barriers.</li></ol>
<table><tr><th>Hazard</th><th>Control</th></tr><tr><td>Traffic</td><td>Two stewards at each barrier.</td></tr></table>
</body></html>"""


def draft(tmp_path, text=HTML):
    p = tmp_path / "d.html"
    p.write_text(text)
    out = tmp_path / "d.docx"
    of.build_docx(p, out)
    return out


def test_docx_reads_back_as_the_planter_sees_it(tmp_path):
    paras = docx_paragraphs(draft(tmp_path))
    assert "Street party" in paras and "Road closed 10:00 to 20:00." in paras
    assert "Fenwick Rowe Ltd\x0b12 Mill Lane\x0bPhone 01632 960527" in paras
    assert "Hazard" in paras and "Two stewards at each barrier." in paras


def test_docx_edit_merges_runs_so_a_find_across_them_lands(tmp_path):
    src = draft(tmp_path)
    d = docx.Document(src)
    par = next(p for p in d.paragraphs if p.text == "Party from 12:00.")
    par.runs[0].text = "Party from "
    par.add_run("12:00.")
    d.save(src)
    out = tmp_path / "e.docx"
    of.edit_docx(src, out, [{"find": "from 12:00", "replace": "from 13:00"}])
    assert "Party from 13:00." in docx_paragraphs(out)


def test_docx_edits_in_tables_and_broken_lines(tmp_path):
    src, out = draft(tmp_path), tmp_path / "e.docx"
    of.edit_docx(src, out, [{"find": "Two stewards", "replace": "One steward"},
                            {"find": "01632 960527", "replace": "01632 960528"}])
    paras = docx_paragraphs(out)
    assert "One steward at each barrier." in paras
    assert "Fenwick Rowe Ltd\x0b12 Mill Lane\x0bPhone 01632 960528" in paras


def test_docx_find_must_match_exactly_once(tmp_path):
    with pytest.raises(of.EditError, match="matches 0 times"):
        of.edit_docx(draft(tmp_path), tmp_path / "e.docx", [{"find": "nowhere", "replace": "x"}])
    with pytest.raises(of.EditError, match="matches 3 times"):
        of.edit_docx(draft(tmp_path), tmp_path / "e.docx", [{"find": "00", "replace": "x"}])


def test_pptx_build_and_edit_slides_and_notes(tmp_path):
    j = tmp_path / "d.json"
    j.write_text(json.dumps([{"layout": "title", "title": "Fernside", "bullets": ["Office cleaning"],
                              "notes": "Introduce Louise."},
                             {"layout": "text", "title": "Prices", "bullets": ["£72 a visit, plus VAT", "Two hours"],
                              "notes": "Monthly price is £1,560 plus VAT."}]))
    src, out = tmp_path / "d.pptx", tmp_path / "e.pptx"
    of.build_pptx(j, src)
    units = pptx_paragraphs(src)
    assert ("slide 2", "£72 a visit, plus VAT") in units
    assert any("notes" in label and t == "Monthly price is £1,560 plus VAT." for label, t in units)
    of.edit_pptx(src, out, [{"find": "£72 a visit", "replace": "£74 a visit"},
                            {"find": "£1,560", "replace": "£1,650"}])
    texts = [t for _, t in pptx_paragraphs(out)]
    assert "£74 a visit, plus VAT" in texts and "Monthly price is £1,650 plus VAT." in texts


def test_unknown_html_tags_are_refused(tmp_path):
    with pytest.raises(ValueError, match="no rule"):
        draft(tmp_path, HTML.replace("<h2>Timings</h2>", "<div>Timings</div>"))


def test_built_files_carry_no_library_metadata(tmp_path):
    props = docx.Document(draft(tmp_path)).core_properties
    assert props.author == "" and props.last_modified_by == "" and props.comments == "" and props.title == "t"
    assert props.created.year >= 2026


def test_paragraph_with_a_link_is_refused_not_merged(tmp_path):
    src = draft(tmp_path)
    d = docx.Document(src)
    par = next(p for p in d.paragraphs if p.text == "Party from 12:00.")
    link = par._p.makeelement(docx.oxml.ns.qn("w:hyperlink"), {})
    par._p.append(link)
    d.save(src)
    with pytest.raises(of.EditError, match="link, field"):
        of.edit_docx(src, tmp_path / "e.docx", [{"find": "from 12:00", "replace": "from 13:00"}])


@pytest.mark.skipif(of.SOFFICE is None, reason="LibreOffice isn't installed")
def test_pdf_and_render_check(tmp_path):
    pytest.importorskip("pymupdf")
    src = draft(tmp_path)
    pdf = tmp_path / "d.pdf"
    of.to_pdf(src, pdf)
    pages, share = of.render_check(pdf, "\n".join(docx_paragraphs(src)))
    assert pages == 1 and share > 0.97
