import ast
import asyncio
import json
import shutil
from pathlib import Path

import pytest

from council import cli, marks, viewer

from .test_review import FakeServer, run_review


def a_run(tmp_path):
    run_dir, _, _ = asyncio.run(run_review(tmp_path, FakeServer(slots=4)))
    meta = json.loads((run_dir / "run.json").read_text())
    pids = [p["id"] for p in viewer.load(run_dir)["points"]]
    return run_dir, meta, pids


def saved(meta, given, run=None):
    return {"run": run or meta["id"], "saved": "2026-12-08T03:00:00Z", "marks": given}


def test_every_point_in_notes_can_be_marked_and_the_page_carries_kept_marks(tmp_path):
    run_dir, meta, pids = a_run(tmp_path)
    marks.merge(run_dir, saved(meta, {pids[0]: {"mark": "deliberate", "at": "2026-12-08T03:00:00Z"}}), set(pids))
    page = viewer.render(run_dir)
    assert f'class="marks" role="group" aria-label="Your mark" data-pid="{pids[0]}"' in page
    data = page[page.index('id="marks-data">') + len('id="marks-data">'):]
    data = json.loads(data[:data.index("</script>")])
    assert data == {"run": meta["id"], "marks": {pids[0]: {"mark": "deliberate", "at": "2026-12-08T03:00:00Z"}}}


def test_the_later_mark_wins_and_a_cleared_mark_clears(tmp_path):
    run_dir, meta, pids = a_run(tmp_path)
    p = pids[0]
    marks.merge(run_dir, saved(meta, {p: {"mark": "useful", "at": "2026-12-08T03:00:00Z"}}), set(pids))
    changed, _ = marks.merge(run_dir, saved(meta, {p: {"mark": "wrong", "at": "2026-12-08T02:00:00Z"}}), set(pids))
    assert changed == 0 and marks.read(run_dir)[p]["mark"] == "useful"
    # The same moment written another way is not later.
    changed, _ = marks.merge(run_dir, saved(meta, {p: {"mark": "wrong", "at": "2026-12-08T03:00:00.000+00:00"}}), set(pids))
    assert changed == 0
    marks.merge(run_dir, saved(meta, {p: {"mark": None, "at": "2026-12-08T04:00:00Z"}}), set(pids))
    assert marks.read(run_dir) == {}
    # The page still gets the clear, so a browser holding the old mark drops it.
    assert marks.kept(run_dir)[p]["mark"] is None and '"mark": null' in viewer.render(run_dir)
    with pytest.raises(marks.MarksError, match="not a mark"):
        marks.merge(run_dir, saved(meta, {p: {"mark": "useful", "at": "soon"}}), set(pids))
    with pytest.raises(marks.MarksError, match="not a mark"):
        marks.merge(run_dir, saved(meta, {p: {"mark": "useful", "at": "2026-12-09T03:00:00"}}), set(pids))


def test_marks_for_another_run_or_unknown_points_are_refused(tmp_path):
    run_dir, meta, pids = a_run(tmp_path)
    with pytest.raises(marks.MarksError, match="not "):
        marks.merge(run_dir, saved(meta, {}, run="2026-01-01-other"), set(pids))
    with pytest.raises(marks.MarksError, match="not a mark"):
        marks.merge(run_dir, saved(meta, {pids[0]: {"mark": "great", "at": "2026-12-08T03:00:00Z"}}), set(pids))
    _, unknown = marks.merge(run_dir, saved(meta, {"Z-gone": {"mark": "useful", "at": "2026-12-08T03:00:00Z"}}), set(pids))
    assert unknown == ["Z-gone"] and marks.read(run_dir) == {}


def test_council_marks_keeps_the_file_redraws_the_page_and_counts_by_seat(tmp_path, monkeypatch, capsys):
    run_dir, meta, pids = a_run(tmp_path)
    monkeypatch.setattr(cli, "RUNS", run_dir.parent)
    f = tmp_path / "marks-download.json"
    f.write_text(json.dumps(saved(meta, {pids[0]: {"mark": "knew", "at": "2026-12-08T03:00:00Z"}})))
    assert cli.main(["marks", meta["id"], str(f)]) == 0
    out = capsys.readouterr().out
    assert "1 mark kept" in out and "knew it 1" in out
    assert '"knew"' in (run_dir / "report.html").read_text()
    assert cli.main(["marks"]) == 0 and "knew it 1" in capsys.readouterr().out
    with pytest.raises(SystemExit, match="not a marks file"):
        cli.main(["marks", meta["id"], str(tmp_path)])


def test_no_prompt_ever_reads_the_owners_marks():
    # Marks are for the owner's eyes; a seat told a choice was deliberate would lean toward agreeing.
    imports: dict[str, set[str]] = {}
    for f in Path(cli.__file__).parent.glob("*.py"):
        mine = imports.setdefault(f.stem, set())
        for node in ast.walk(ast.parse(f.read_text())):
            if isinstance(node, ast.ImportFrom) and node.level == 1:
                mine |= {node.module} if node.module else {a.name for a in node.names}
    readers, grew = {"marks"}, True
    while grew:
        more = {m for m, deps in imports.items() if deps & readers} - readers
        readers |= more
        grew = bool(more)
    # The reports read marks (since-last-time carries them); nothing that builds or sends a prompt may.
    assert readers - {"marks", "__main__"} == {"cli", "viewer", "since", "report"}


def test_in_the_chat_only_the_server_reads_marks_and_hands_them_to_the_page():
    # The chat reaches viewer for the map, and viewer imports marks to draw reports, so only direct reads tell.
    direct = set()
    for f in (Path(cli.__file__).parent / "chat").glob("*.py"):
        for node in ast.walk(ast.parse(f.read_text())):
            if isinstance(node, ast.ImportFrom) and node.level == 2 and (
                    node.module == "marks" or (not node.module and "marks" in {a.name for a in node.names})):
                direct.add(f.stem)
    assert direct == {"web"}


def useful_map(pids):
    on_map = {"A-weakness", "B-strength", "C-strength", "D-strength", "E-strength", "F-strength", "A-strength",
              "G-strength"}
    return {
        "agreed": [{"point": "The hours are short", "ids": ["A-weakness", "B-strength"]},
                   {"point": "Nobody passes at dawn", "ids": ["C-strength", "D-strength"]}],
        "clashes": [{"about": "The price", "sides": [
            {"seat": "E", "quote": "", "position": "Too high", "ids": ["E-strength"]},
            {"seat": "F", "quote": "", "position": "Fair", "ids": ["F-strength"]}]}],
        "singletons": [{"seat": "A", "quote": "", "point": "Sell coffee too", "ids": ["A-strength"]},
                       {"seat": "G", "quote": "", "point": "Ask the landlord", "ids": ["G-strength"]}],
        "questions": [],
        "dropped": [{"ids": [p for p in pids if p not in on_map], "reason": "duplicate of another point"}],
    }


def another(run_dir, name, given, amap="keep"):
    d = run_dir.parent / name
    shutil.copytree(run_dir, d)
    (d / marks.FILE).write_text(json.dumps({"run": name, "marks": {
        p: {"mark": m, "at": "2026-12-08T03:00:00Z"} for p, m in given.items()}}))
    if amap is None:
        (d / "angle-map.json").unlink()
    elif amap != "keep":
        (d / "angle-map.json").write_text(amap)
    return d


def test_useful_counts_lone_and_shared_points_and_nothing_else(tmp_path, capsys):
    run_dir, meta, pids = a_run(tmp_path)
    (run_dir / "angle-map.json").write_text(json.dumps(useful_map(pids)))
    ent = viewer.entries(viewer.load(run_dir))
    by_kind = marks.kinds(ent["agreed"], ent["lone"])
    assert by_kind == {"lone": {"A-strength", "G-strength"},
                       "shared": {"A-weakness", "B-strength", "C-strength", "D-strength"}}

    at = "2026-12-08T03:00:00Z"
    lone = {"A-strength": "useful", "G-strength": "wrong"}
    shared = {"A-weakness": "useful", "C-strength": "knew", "D-strength": "deliberate", "B-strength": "useful"}
    split, off_map = {"E-strength": "useful"}, {"H-strength": "useful"}
    given = lone | shared | split | off_map
    marks.merge(run_dir, saved(meta, {p: {"mark": m, "at": at} for p, m in given.items()}), set(pids))
    marks.merge(run_dir, saved(meta, {"B-strength": {"mark": None, "at": "2026-12-08T04:00:00Z"}}), set(pids))
    assert marks.useful(marks.read(run_dir), by_kind) == {"lone": [1, 2], "shared": [1, 3]}
    # A cleared mark counts for nothing even when it's handed over.
    assert marks.useful(marks.kept(run_dir), by_kind) == {"lone": [1, 2], "shared": [1, 3]}

    another(run_dir, "2026-12-09-other", {"A-strength": "useful", "C-strength": "wrong"})
    another(run_dir, "2026-12-09-broken", {"A-strength": "useful"}, amap="{not a map")
    another(run_dir, "2026-12-09-no-map", {"A-strength": "useful"}, amap=None)
    another(run_dir, "2026-12-09-unmarked", {})
    another(run_dir, "2026-12-09-mid-save", {"A-strength": "useful"})
    (run_dir.parent / "2026-12-09-mid-save" / marks.FILE).write_text('{"run": "x", "marks": {"A-str')
    assert marks.useful_by_run(run_dir.parent) == {
        run_dir.name: {"lone": [1, 2], "shared": [1, 3], "mode": "perspectives"},
        "2026-12-09-other": {"lone": [1, 1], "shared": [0, 1], "mode": "perspectives"}}
    assert "Left 2026-12-09-broken out of the Useful tallies" in capsys.readouterr().err
    assert marks.useful_by_run(tmp_path / "no-runs-yet") == {}


def test_a_runs_counts_are_kept_until_its_marks_or_map_change(tmp_path, monkeypatch, capsys):
    run_dir, meta, pids = a_run(tmp_path)
    (run_dir / "angle-map.json").write_text(json.dumps(useful_map(pids)))
    at = "2026-12-08T03:00:00Z"
    marks.merge(run_dir, saved(meta, {"A-strength": {"mark": "useful", "at": at}}), set(pids))
    another(run_dir, "2026-12-09-broken", {"A-strength": "useful"}, amap="{not a map")
    real, loads = viewer.load, []
    monkeypatch.setattr(viewer, "load", lambda d: loads.append(d.name) or real(d))
    runs = run_dir.parent

    assert marks.useful_by_run(runs)[run_dir.name] == {"lone": [1, 1], "shared": [0, 0], "mode": "perspectives"}
    assert marks.useful_by_run(runs)[run_dir.name] == {"lone": [1, 1], "shared": [0, 0], "mode": "perspectives"}
    assert sorted(loads) == ["2026-12-09-broken", run_dir.name]
    # A broken run is reported once per change, not on every page open.
    assert capsys.readouterr().err.count("Left 2026-12-09-broken out") == 1

    marks.merge(run_dir, saved(meta, {"A-weakness": {"mark": "wrong", "at": at}}), set(pids))
    assert marks.useful_by_run(runs)[run_dir.name] == {"lone": [1, 1], "shared": [0, 1], "mode": "perspectives"}
    amap = useful_map(pids)
    amap["singletons"].append({"seat": "A", "quote": "", "point": "Fewer loaves", "ids": ["A-weakness"]})
    amap["agreed"][0]["ids"] = ["B-strength"]
    (run_dir / "angle-map.json").write_text(json.dumps(amap))
    assert marks.useful_by_run(runs)[run_dir.name] == {"lone": [1, 2], "shared": [0, 0], "mode": "perspectives"}
    assert loads.count(run_dir.name) == 3
