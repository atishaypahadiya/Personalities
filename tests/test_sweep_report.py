"""The full report of a Sweep shows each point once, ranked by how many calls raised it, and never names a call;
an eval's plain-arm run, made of the same calls, renders exactly as it did before the modes."""
import asyncio
import html
import json
import re
import shutil
from pathlib import Path

from council import marks, report, viewer
from council.chat.panel import run_panel
from council.llm import Server

from .fake_server import FakeServer, grouped_map

TEXT = "A plan to open a small bakery.\n\n" + "We bake bread at dawn and sell it by nine. " * 10
PLAIN_ARM = Path(__file__).parent / "fixtures" / "plain-arm"


def sweep_run(tmp_path):
    async def emit(ev):
        pass

    async def go():
        async with Server("http://fake:8080", transport=FakeServer(slots=4, answer=grouped_map).transport()) as s:
            return await run_panel(s, TEXT, "sweep", emit, tmp_path / "runs", typed=True)
    return asyncio.run(go())


def text_of(page: str) -> str:
    page = re.sub(r"<(script|style)\b.*?</\1>", "", page, flags=re.S)
    return html.unescape(re.sub(r"<[^>]+>", "\n", page))


def as_eval_plain_run(run_dir):
    """The same run as the eval's plain arm records it: plain-k seats, and no mode."""
    meta = json.loads((run_dir / "run.json").read_text())
    del meta["chat_panel"]
    (run_dir / "run.json").write_text(json.dumps(meta))


def test_a_sweep_report_ranks_each_point_once_with_its_count_and_names_no_call(tmp_path):
    run_dir = sweep_run(tmp_path)
    md = report.render(run_dir)
    assert "Reviewer" not in md and not re.search(r"\bCall \d", md)
    heads = re.findall(r"^## (.+)$", md, re.M)
    assert heads[:4] == ["Raised by several", "Raised once", "Where calls split", "Questions to sit with"]
    assert not {"Each call's points", "Round one", "Cross-review", "Raised by one seat only"} & set(heads)
    assert not re.search(r"^### ", md.split("## Questions")[1], re.M)
    several = md.split("## Raised by several")[1].split("## Raised once")[0]
    assert re.findall(r"^- (.+)$", several, re.M) == ["Opening hours miss the commute. (4 calls)",
                                                     "No price list. (2 calls)"]
    assert "  > quote text" in several
    once = md.split("## Raised once")[1].split("## Where")[0]
    assert re.findall(r"^- (.+)$", once, re.M) == ["Unsold bread has no plan. (1 call)",
                                                  "Flour costs are left out. (1 call)"]
    split = md.split("## Where calls split")[1].split("## Questions")[0]
    assert "- Nine is too early. (1 call)" in split and "- Nine is fine. (1 call)" in split
    assert "Duplicate of another point: 89 points" in md
    assert "Sweep: eleven plain calls of nine points, no facts check." in md

    raw = viewer.render(run_dir)
    page = text_of(raw)
    assert "Reviewer" not in raw and not re.search(r"\bCall \d", raw)
    assert "Raised by several" in page and "Raised once" in page and "Where they agreed" not in page
    assert page.index("Opening hours miss the commute. (4 calls)") < page.index("No price list. (2 calls)")
    assert "Unsold bread has no plan. (1 call)" in page and "Nine is too early. (1 call)" in page
    assert "From the chair, after a Sweep: eleven plain calls of nine points." in page
    assert "more calls raised it" in page and "how many calls raised it" in raw
    # No call has a row of its own: no voice to pick in Notes, and no answers under How it ran.
    assert 'class="pick"' not in raw and 'class="voice"' not in raw and 'class="answer"' not in raw
    assert 'class="everyone" aria-pressed="true" hidden' in raw
    assert "credited to a call are in that call's own words" in page


def test_an_eval_plain_arm_report_is_byte_for_byte_as_before_the_modes(tmp_path, monkeypatch):
    """report.md and report.html as main rendered this plain-arm run before the modes (assets left out)."""
    (src,) = [d for d in PLAIN_ARM.iterdir() if d.is_dir()]
    run_dir = tmp_path / "runs" / src.name
    shutil.copytree(src, run_dir)
    monkeypatch.setattr(viewer, "fonts_css", lambda: "")
    monkeypatch.setattr(viewer, "_b64", lambda name: "")
    monkeypatch.setattr(viewer, "CSS", "")
    monkeypatch.setattr(viewer, "JS", "")
    assert report.render(run_dir) == (PLAIN_ARM / "report.md").read_text()
    assert viewer.render(run_dir) == (PLAIN_ARM / "report.html").read_text()


def test_an_eval_plain_arm_report_keeps_its_reviewers_and_the_councils_sections(tmp_path):
    run_dir = sweep_run(tmp_path)
    as_eval_plain_run(run_dir)
    md = report.render(run_dir)
    assert "Call " not in md and "### Reviewer 1\n" in md
    heads = re.findall(r"^## (.+)$", md, re.M)
    assert {"Raised by one seat only", "Raised by most seats", "Where seats clashed", "Round one",
            "Cross-review"} <= set(heads)
    page = text_of(viewer.render(run_dir))
    assert "Call " not in page and "Reviewer 1, round one" in page
    assert "Where they agreed" in page and "Only one voice saw these" in page and "more voices raised it" in page


def test_the_marks_tally_counts_a_sweep_as_one_and_an_eval_plain_arm_by_reviewer(tmp_path):
    run_dir = sweep_run(tmp_path)
    pid = viewer.load(run_dir)["points"][0]["id"]
    meta = json.loads((run_dir / "run.json").read_text())
    marks.merge(run_dir, {"run": meta["id"], "marks": {pid: {"mark": "useful", "at": "2026-12-22T10:00:00+00:00"}}},
                {pid})
    assert list(marks.tally([run_dir])) == ["Sweep"]
    as_eval_plain_run(run_dir)
    (name,) = marks.tally([run_dir])
    assert re.fullmatch(r"Reviewer \d+", name)


def test_a_message_names_no_call():
    names = [f"Reviewer {k}" for k in range(1, 12)]
    assert viewer.unnamed("2 of 11 call(s) failed: Reviewer 1: timed out; Reviewer 10: HTTP 500", names) == (
        "2 of 11 call(s) failed: timed out; HTTP 500")
    assert viewer.unnamed("prompts too long: Reviewer 11 9000", names) == "prompts too long: a call 9000"
