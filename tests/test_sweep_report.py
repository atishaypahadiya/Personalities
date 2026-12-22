"""The full report of a Sweep shows each point once, ranked by how many calls raised it, and never names a call;
an eval's plain-arm run, made of the same calls, renders exactly as it did before the modes."""
import asyncio
import hashlib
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
MAIN_PAGE_SHA256 = "bd5bb6b0b3f19f425261fc523c6042daff6205ef5dd48df4562efdaeba65595d"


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
    """report.md and report.html as main rendered this plain-arm run before the modes: the page whole by its hash,
    and without its assets in full, so a failure shows where it differs."""
    (src,) = [d for d in PLAIN_ARM.iterdir() if d.is_dir()]
    run_dir = tmp_path / "runs" / src.name
    shutil.copytree(src, run_dir)
    # The whole page, its look and script included, hashed as main rendered it before the modes (main 376186c).
    assert hashlib.sha256(viewer.render(run_dir).encode()).hexdigest() == MAIN_PAGE_SHA256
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
    pid = viewer.sweep_groups(viewer.load(run_dir))[0][0]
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


def given(run_dir, at_by_pid: dict[str, tuple[str | None, str]]):
    meta = json.loads((run_dir / "run.json").read_text())
    marks.merge(run_dir, {"run": meta["id"], "marks": {p: {"mark": m, "at": at} for p, (m, at) in at_by_pid.items()}},
                set(at_by_pid))


def test_a_sweep_entry_has_one_mark_the_latest_on_any_of_its_points(tmp_path):
    run_dir = sweep_run(tmp_path)
    run = viewer.load(run_dir)
    four = viewer.sweep_groups(run)[0]
    assert len(four) >= 4
    given(run_dir, {four[1]: ("wrong", "2026-12-22T10:00:00+00:00"), four[2]: ("useful", "2026-12-22T11:00:00+00:00")})
    resolved = marks.by_entry(marks.kept(run_dir), viewer.sweep_groups(run))
    assert {p: m["mark"] for p, m in resolved.items()} == {four[0]: "useful"}
    # Counted once per entry, however many of its points carry a mark.
    (got,) = marks.useful_by_run(tmp_path / "runs").values()
    assert got["shared"] == [1, 1] and got["mode"] == "sweep"
    assert marks.tally([run_dir]) == {"Sweep": {"useful": 1}}
    # The report shows that mark on the entry, under its first point, and has buttons only there.
    raw = viewer.render(run_dir)
    data = json.loads(re.search(r'id="marks-data">(.*?)</script>', raw, re.S).group(1))
    assert {p: m["mark"] for p, m in data["marks"].items()} == {four[0]: "useful"}
    pids = set(re.findall(r'class="marks" role="group" aria-label="Your mark" data-pid="([^"]+)"', raw))
    assert four[0] in pids and not set(four[1:]) & pids
    # Only entries take a mark, as in the chat: a split's sides in Notes are text alone.
    assert pids == {ids[0] for ids in viewer.sweep_groups(run)}
    sides = [s["ids"][0] for c in viewer.entries(run)["clashes"] for s in c["sides"]]
    assert sides and not set(sides) & pids
    given(run_dir, {sides[0]: ("useful", "2026-12-22T10:30:00+00:00")})
    assert marks.tally([run_dir]) == {"Sweep": {"useful": 1}}
    # A later clear on the first point clears the entry.
    given(run_dir, {four[0]: (None, "2026-12-22T12:00:00+00:00")})
    assert marks.by_entry(marks.kept(run_dir), viewer.sweep_groups(run))[four[0]]["mark"] is None
    assert marks.tally([run_dir]) == {}


def test_a_sweeps_notes_show_each_entry_once_with_its_count(tmp_path):
    run_dir = sweep_run(tmp_path)
    page = text_of(viewer.render(run_dir)).split("What the council saw")[1]
    assert page.count("Opening hours miss the commute. (4 calls)") == 1
    assert page.count("Unsold bread has no plan. (1 call)") == 1 and "point text" not in page


def test_a_sweep_report_keeps_a_blank_line_around_a_left_out_lone_point(tmp_path):
    run_dir = sweep_run(tmp_path)
    meta = json.loads((run_dir / "run.json").read_text())
    meta["checks"]["chairman"].setdefault("lone", {})["removed"] = [{"seat": "A", "point": "As the others said."}]
    (run_dir / "run.json").write_text(json.dumps(meta))
    md = report.render(run_dir)
    assert "\n\n1 more was left out because it referred to other calls (kept in run.json).\n\n## Where calls split" in md
    assert "\n\n\n" not in md


def shown(x):
    """What a page or a prompt shows of the chat's view: everything but the point ids it links by."""
    if isinstance(x, dict):
        return {k: shown(v) for k, v in x.items() if k not in ("id", "ids", "ink")}
    return [shown(v) for v in x] if isinstance(x, list) else x


NAMED = re.compile(r"Reviewer|plain-\d|\b[A-Z]{1,2}-point-\d")


def test_a_sweep_never_shows_a_call_name_the_model_wrote(tmp_path):
    from council.chat.view import sections, view

    from .fake_server import named_map

    async def emit(ev):
        events.append(ev)

    events = []

    async def go():
        async with Server("http://fake:8080", transport=FakeServer(slots=4, answer=named_map).transport()) as s:
            return await run_panel(s, TEXT, "sweep", emit, tmp_path / "runs", typed=True)
    run_dir = asyncio.run(go())
    raw = json.dumps(json.loads((run_dir / "angle-map.json").read_text()))
    assert "Reviewer 3" in raw and "As Reviewer 1," in (run_dir / "round1" / "plain-1.json").read_text()

    md = report.render(run_dir)
    # Quotes are the work's words, shown as written; everything else is clean.
    assert "  > Reviewer 3 said so" in md
    md = md.replace("Reviewer 3 said so", "")
    assert not NAMED.search(md), NAMED.search(md)
    assert "As a call, opening hours miss the commute (a call's point). so do a call and a call." in md
    assert "### Whether a call is right about nine" in md and "1. What would a call ask?" in md
    page = text_of(viewer.render(run_dir))
    assert not NAMED.search(page), NAMED.search(page)
    v = view(run_dir)
    assert not NAMED.search(json.dumps(shown(v))) and not NAMED.search(json.dumps(shown(sections(v))))
    seats = [e for e in events if e["type"] == "seat"]
    assert seats and not NAMED.search(json.dumps([p["text"] for e in seats for p in e["points"]]))
    assert {p["quote"] for e in seats for p in e["points"]} == {"Reviewer 3 said so"}


def test_a_sweeps_file_error_names_no_call(tmp_path, monkeypatch):
    from council.chat import panel

    async def failed(server, run_dir, seats, chair, progress):
        raise FileNotFoundError(2, "No such file or directory", str(run_dir / "round1" / "plain-3.json"))
    monkeypatch.setattr(panel, "review", failed)
    events = []

    async def emit(ev):
        events.append(ev)

    async def go():
        async with Server("http://fake:8080", transport=FakeServer(slots=4).transport()) as s:
            return await run_panel(s, TEXT, "sweep", emit, tmp_path / "runs", typed=True)
    asyncio.run(go())
    (err,) = [e for e in events if e["type"] == "error"]
    assert "plain-" not in err["message"] and "No such file or directory" in err["message"]


def test_a_sweep_reports_run_section_fits_a_sweep(tmp_path):
    md = report.render(sweep_run(tmp_path)).split("## Run")[1]
    assert "half the seats" not in md and "one seat on every side" not in md and "Round one checks" not in md
    assert "Checks on the calls: " in md and "| cross |" not in md and "| round1 |" in md


def test_the_sweep_scrubber_leaves_ordinary_words_and_quotes_alone(tmp_path):
    run_dir = sweep_run(tmp_path)
    meta = json.loads((run_dir / "run.json").read_text())
    meta["labels"] = {"A": "plain-1", "I": "plain-2", "D": "plain-3"} | {
        lab: sid for lab, sid in meta["labels"].items() if sid not in ("plain-1", "plain-2", "plain-3")}
    scrub = viewer.scrubber(meta)
    ordinary = ["When I call I get voicemail.", "The seat I booked was fine.", "Row 3, seat A is broken.",
                "The call D.C. office", "Call 3 times before noon.", "Call 1-800-FLOWERS now.", "Seat belts",
                "Call 911", "See A-1", "Reviewer 12 is not a call here.", "Reviewers agree."]
    assert [scrub(t) for t in ordinary] == ordinary
    assert scrub("As Reviewer 1, the hours are short; see A-point-3.") == "As a call, the hours are short; see a call's point."
    assert scrub("Reviewer 10: dawn is early, as plain-4 says.") == "dawn is early, as a call says."
    # A quote is the work's own words: the report and the chat show it as it was written.
    quote = "Reviewer 1 approved the hours."
    answer = json.loads((run_dir / "round1" / "plain-1.json").read_text())
    field = next(iter(viewer.parts_of(answer["result"]["content"])))
    answer["result"]["content"][field]["quote"] = quote
    (run_dir / "round1" / "plain-1.json").write_text(json.dumps(answer))
    from council.chat.panel import seat_points
    label = {sid: lab for lab, sid in json.loads((run_dir / "run.json").read_text())["labels"].items()}["plain-1"]
    assert seat_points(run_dir, "plain-1", label, viewer.scrubber(meta))[0]["quote"] == quote
    assert next(p for p in viewer.load(run_dir)["points"] if p["sid"] == "plain-1")["quote"] == quote
