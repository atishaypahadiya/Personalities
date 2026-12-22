"""The full report of a Sweep names its calls Call k and shows each point once, as the chat does; an eval's plain-arm
run, made of the same calls, keeps its reviewers' names and the council's sections."""
import asyncio
import html
import json
import re

from council import marks, report, viewer
from council.chat.panel import run_panel
from council.llm import Server

from .fake_server import FakeServer, grouped_map

TEXT = "A plan to open a small bakery.\n\n" + "We bake bread at dawn and sell it by nine. " * 10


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


def test_a_sweep_report_names_calls_and_ranks_each_point_once(tmp_path):
    run_dir = sweep_run(tmp_path)
    md = report.render(run_dir)
    assert "Reviewer" not in md and "### Call 1\n" in md
    heads = re.findall(r"^## (.+)$", md, re.M)
    assert heads[:4] == ["Raised by several", "Raised once", "Where calls split", "Questions to sit with"]
    assert "Each call's points" in heads and "Cross-review" not in heads and "Raised by one seat only" not in heads
    several = md.split("## Raised by several")[1].split("## Raised once")[0]
    assert re.findall(r"; (\d) calls\)", several) == ["4", "2"]
    once = md.split("## Raised once")[1].split("## Where")[0]
    assert once.count("- **Call ") == 2 and "Unsold bread has no plan." in once
    assert "Sweep: eleven plain calls of nine points, no facts check." in md

    page = text_of(viewer.render(run_dir))
    assert "Reviewer" not in page and "Call 1" in page and ", round one" not in page
    assert "Raised by several" in page and "Raised once" in page and "Where they agreed" not in page
    assert "Opening hours miss the commute. (4 calls)" in page and "4 calls" in page
    assert page.index("Opening hours miss the commute. (4 calls)") < page.index("No price list. (2 calls)")
    assert "From the chair, after a Sweep: eleven plain calls of nine points." in page
    assert "more calls raised it" in page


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


def test_the_marks_tally_counts_a_sweeps_calls_by_number(tmp_path):
    run_dir = sweep_run(tmp_path)
    pid = viewer.load(run_dir)["points"][0]["id"]
    meta = json.loads((run_dir / "run.json").read_text())
    marks.merge(run_dir, {"run": meta["id"], "marks": {pid: {"mark": "useful", "at": "2026-12-22T10:00:00+00:00"}}},
                {pid})
    (name,) = marks.tally([run_dir])
    assert re.fullmatch(r"Call \d+", name)
    as_eval_plain_run(run_dir)
    (name,) = marks.tally([run_dir])
    assert re.fullmatch(r"Reviewer \d+", name)
