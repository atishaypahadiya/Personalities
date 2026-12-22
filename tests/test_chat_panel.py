import asyncio
import json

import httpx

from council import leads, viewer
from council.cards import CardError, council, load_cards, open_seats
from council.chat import panel
from council.chat.panel import QUICK_SEATS, ChatProgress, choose, estimate, run_panel
from council.chat.view import sections
from council.llm import Server
from council.review import StageError, write_json

from .fake_server import FakeServer, grouped_map

TEXT = "A plan to open a small bakery.\n\n" + "We bake bread at dawn and sell it by nine. " * 10


def run(tmp_path, size, fake=None, text=TEXT, typed=True):
    fake = fake or FakeServer(slots=4)
    events: list[dict] = []

    async def emit(ev: dict) -> None:
        events.append(ev)

    async def go():
        async with Server("http://fake:8080", transport=fake.transport()) as server:
            return await run_panel(server, text, size, emit, tmp_path / "runs", typed=typed)
    return asyncio.run(go()), events, fake


def of(events, kind):
    return [e for e in events if e["type"] == kind]


def test_full_panel_streams_seats_then_the_map(tmp_path):
    run_dir, events, fake = run(tmp_path, "perspectives")
    meta = json.loads((run_dir / "run.json").read_text())
    assert meta["cross_review"] is False and meta["leads"]["on"] is True
    assert {s["shape"] for s in meta["seats"]} == {"open8"} and len(meta["seats"]) == 11
    assert meta["chat_panel"] == "perspectives" and meta["status"] == "done"
    # Typed text keeps the title and source a literal-text review gives it, even with lines too long for a path.
    assert meta["source"] == "text" and meta["title"] == "A plan to open a small bakery."
    assert "A plan to open a small bakery." in (run_dir / "input.md").read_text()
    assert not (run_dir / "cross").exists()

    assert any(e["stage"] == "leads" for e in of(events, "progress"))
    seats = of(events, "seat")
    assert len(seats) == 11 and len({e["seat"] for e in seats}) == 11
    # Each seat arrives with the round-one call that landed it, not in a batch at the end.
    for e in seats:
        before = events[events.index(e) - 1]
        assert before["type"] == "progress" and before["stage"] == "round1"
    saved = {p["id"]: p for p in viewer.load(run_dir)["points"]}
    for e in seats:
        assert e["name"] and e["points"]
        for p in e["points"]:
            assert saved[p["id"]]["sid"] == e["seat"]
            assert p["text"] == saved[p["id"]]["point"] and p["quote"] == saved[p["id"]]["quote"]

    (m,) = of(events, "map")
    v = m["view"]
    assert v["title"] == "A plan to open a small bakery." and v["questions"] and v["work"]
    on_map = [i for e in v["raised"] + v["lone"] for i in e["ids"]] + [
        i for c in v["splits"] for s in c["sides"] for i in s["ids"]]
    assert on_map and set(on_map) <= set(saved)
    assert json.loads(json.dumps(v)) == v
    assert m["report"] == str(run_dir / "report.html") and (run_dir / "report.html").exists()
    assert events.index(m) > events.index(seats[-1])
    assert events[-1] == {"type": "done", "run": str(run_dir), "elapsed_s": events[-1]["elapsed_s"]}

    times = [e["elapsed_s"] for e in events]
    assert times == sorted(times)
    assert all(e["estimate_s"] > 0 for e in of(events, "progress"))


def test_a_split_names_both_sides_and_their_seats(tmp_path):
    run_dir, events, _ = run(tmp_path, "perspectives")
    clash = json.loads((run_dir / "angle-map.json").read_text())["clashes"][0]
    (m,) = of(events, "map")
    split = next(c for c in m["view"]["splits"] if c["about"] == clash["about"])
    assert [s["text"] for s in split["sides"]] == [s["position"] for s in clash["sides"]]
    names = {v["label"]: v["name"] for v in viewer.load(run_dir)["voices"]}
    for side, raw in zip(split["sides"], clash["sides"], strict=True):
        seat = next(x for x in side["seats"] if x["name"] == names[raw["seat"]])
        assert seat["id"] is None or seat["id"].split("-", 1)[0] == raw["seat"]


def test_quick_panel_sits_five_seats_without_leads(tmp_path):
    run_dir, events, _ = run(tmp_path, "quick")
    meta = json.loads((run_dir / "run.json").read_text())
    assert meta["leads"]["on"] is False and meta["cross_review"] is False
    assert {s["id"] for s in meta["seats"]} == set(QUICK_SEATS)
    assert {s["shape"] for s in meta["seats"]} == {"open8"}
    seats = of(events, "seat")
    assert len(seats) == 5 and {e["seat"] for e in seats} == set(QUICK_SEATS)
    assert not any(e["stage"] == "leads" for e in of(events, "progress"))
    assert events[-1]["type"] == "done"


def test_sweep_sits_eleven_plain_calls_of_nine_with_no_facts_check(tmp_path):
    run_dir, events, fake = run(tmp_path, "sweep")
    meta = json.loads((run_dir / "run.json").read_text())
    personas, chair = council(load_cards())
    assert [s["id"] for s in meta["seats"]] == [f"plain-{k}" for k in range(1, 12)]
    assert {s["shape"] for s in meta["seats"]} == {"plain9"}
    assert [s["temperature"] for s in meta["seats"]] == [c.temperature for c in personas]
    assert meta["chairman"]["id"] == chair.id
    assert meta["leads"]["on"] is False and meta["cross_review"] is False and meta["chat_panel"] == "sweep"
    assert not any(e["stage"] == "leads" for e in of(events, "progress"))
    # The plain prompt is the tuning's, so a call is still told it is "Reviewer k"; the chat never names a call.
    assert "Give at least 9 separate points." in json.dumps(fake.chats()[0])
    seats = of(events, "seat")
    assert len(seats) == 11 and {e["name"] for e in seats} == {""}
    assert all(len(e["points"]) == 9 for e in seats)
    (m,) = of(events, "map")
    v = m["view"]
    assert v["mode"] == "sweep"
    assert v["ran"][-2].startswith("Sweep: eleven plain calls of nine points, no facts check, ")
    assert v["ran"][-1].startswith("Calls ")
    assert "Reviewer" not in json.dumps(v) and "Call " not in json.dumps(v)
    assert events[-1]["type"] == "done"


def test_a_sweep_map_ranks_each_point_once_by_how_many_calls_raised_it(tmp_path):
    run_dir, events, _ = run(tmp_path, "sweep", fake=FakeServer(slots=4, answer=grouped_map))
    v = of(events, "map")[0]["view"]
    assert [(e["text"], e["calls"]) for e in v["raised"]] == [("Opening hours miss the commute.", 4),
                                                              ("No price list.", 2)]
    # An agreed entry only one call made is raised once, wherever the chair put it.
    assert [(e["text"], e["calls"]) for e in v["lone"]] == [
        ("Unsold bread has no plan.", 1), ("Flour costs are left out.", 1)]
    assert not any("seat" in e for e in v["lone"])
    assert all(s["name"] is None for c in v["splits"] for side in c["sides"] for s in side["seats"])
    assert all(i["seat"] is None for g in v["also"] for i in g["items"])
    on_map = [i for e in v["raised"] + v["lone"] for i in e["ids"]]
    assert len(on_map) == len(set(on_map))
    names = [x["name"] for x in sections(v)]
    assert names == ["Raised by several", "Splits", "Raised once", "Open questions"]
    assert sections(v)[0]["lines"][0]["text"] == "Opening hours miss the commute. (4 calls)"
    assert sections(v)[1]["lines"][0]["text"] == ("Whether nine is too early: "
                                                  "Nine is too early. (1 call) / Nine is fine. (1 call)")
    assert sections(v)[2]["lines"][0]["text"] == "Unsold bread has no plan. (1 call)"


def test_choose_quick_only_for_short_uncut_text():
    assert choose("text", 120, False) == "quick"
    assert choose("text", 400, False) == "perspectives"
    assert choose("page", 50, False) == "perspectives"
    assert choose("text", 50, True) == "perspectives"
    assert choose("document", 50, False) == "perspectives"


def test_a_failed_stage_becomes_one_error_event(tmp_path):
    run_dir, events, _ = run(tmp_path, "quick", FakeServer(slots=2, chat_failure="http500"))
    (err,) = of(events, "error")
    assert err["message"].endswith(".") and "\n" not in err["message"]
    assert not of(events, "done") and not of(events, "map")
    assert (run_dir / "run.json").exists()


def test_unreadable_input_is_an_error_event_and_no_run(tmp_path):
    run_dir, events, _ = run(tmp_path, "perspectives", text="notes/missing-file.txt", typed=False)
    assert run_dir is None
    (err,) = of(events, "error")
    assert "missing-file.txt" in err["message"]
    assert not (tmp_path / "runs").exists() or not any((tmp_path / "runs").iterdir())


def finished(runs, name, size, walls, status="done"):
    d = runs / name
    d.mkdir(parents=True)
    (d / "run.json").write_text(json.dumps({"status": status, "chat_panel": size,
                                            "stages": {k: {"wall_s": v} for k, v in walls.items()}}))


def test_estimate_falls_back_to_constants(tmp_path):
    assert estimate(tmp_path / "none", "perspectives") == 124 + 105 + 127
    assert estimate(tmp_path / "none", "quick") == 0 + 53 + 60


def test_estimate_reads_recent_finished_runs_of_the_same_size(tmp_path):
    runs = tmp_path / "runs"
    finished(runs, "2026-01-01-000000-old", "full", {"leads": 999, "round1": 999, "chairman": 999})
    for i in range(panel.HISTORY):
        finished(runs, f"2026-02-0{i + 1}-000000-a", "full", {"leads": 100, "round1": 200, "chairman": 50, "place": 10})
    finished(runs, "2026-03-01-000000-quick", "quick", {"round1": 5, "chairman": 5})
    finished(runs, "2026-03-02-000000-broken", "full", {"round1": 1}, status="incomplete")
    # Chat panels recorded before the modes said "full"; they count as Perspectives.
    assert estimate(runs, "perspectives") == 360
    # One quick panel so far: the measured default (113) still counts in the median.
    assert estimate(runs, "quick") == round((10 + 113) / 2)


def test_a_sweep_is_estimated_from_its_own_runs_and_starts_at_about_four_minutes(tmp_path):
    runs = tmp_path / "runs"
    assert estimate(runs, "sweep") == 250
    finished(runs, "2026-02-01-000000-p", "perspectives", {"leads": 100, "round1": 100, "chairman": 100})
    for i, wall in enumerate([200, 210, 220]):
        finished(runs, f"2026-02-0{i + 2}-000000-s", "sweep", {"round1": wall, "chairman": 10})
    assert estimate(runs, "sweep") == 220
    assert estimate(runs, "perspectives") == round((300 + 356) / 2)


def test_estimate_is_the_median_so_one_slow_panel_does_not_drag_it(tmp_path):
    runs = tmp_path / "runs"
    for i, wall in enumerate([100, 110, 900]):
        finished(runs, f"2026-02-0{i + 1}-000000-q", "quick", {"round1": wall})
    assert estimate(runs, "quick") == 110


def test_one_slow_first_panel_does_not_set_the_estimate_alone(tmp_path):
    runs = tmp_path / "runs"
    finished(runs, "2026-02-01-000000-q", "quick", {"round1": 900})
    finished(runs, "2026-02-02-000000-q", "quick", {"round1": 100})
    assert estimate(runs, "quick") == 113


def test_typed_text_with_a_slash_is_text_never_a_path(tmp_path):
    for i, text in enumerate(["Is 24/7 support worth it?", "React/Vue?"]):
        run_dir, events, _ = run(tmp_path / str(i), "quick", text=text)
        assert events[-1]["type"] == "done", events[-1]
        meta = json.loads((run_dir / "run.json").read_text())
        assert meta["source"] == "text" and meta["title"] == text


def test_a_file_path_not_typed_is_read_as_the_file(tmp_path):
    f = tmp_path / "plan.md"
    f.write_text(TEXT)
    run_dir, events, _ = run(tmp_path, "quick", text=str(f), typed=False)
    assert events[-1]["type"] == "done"
    meta = json.loads((run_dir / "run.json").read_text())
    assert meta["source"] == str(f.resolve()) and meta["title"] == "plan.md"


def test_an_error_on_typed_text_never_names_the_stand_in_file(tmp_path):
    run_dir, events, _ = run(tmp_path, "quick", text="binary \x00 bytes\n" * 3)
    assert run_dir is None
    (err,) = of(events, "error")
    assert "typed.txt" not in err["message"] and "/tmp" not in err["message"].lower()
    assert "/var/folders" not in err["message"]


def test_any_failure_after_the_run_exists_is_one_error_event_with_a_trace(tmp_path, monkeypatch):
    def broken(run_dir):
        raise KeyError("sections")
    monkeypatch.setattr(panel, "map_event", broken)
    run_dir, events, _ = run(tmp_path, "quick")
    (err,) = of(events, "error")
    assert err["message"].startswith("The panel stopped") and err["message"].endswith(".")
    assert len(of(events, "seat")) == 5 and not of(events, "done") and events[-1] is err
    assert "KeyError" in (run_dir / "errors" / "chat-panel.txt").read_text()


def test_a_sweeps_error_never_names_a_call(tmp_path, monkeypatch):
    async def failed(server, run_dir, seats, chair, progress):
        raise StageError("round1: 2 of 11 call(s) failed: Reviewer 1: timed out; Reviewer 10: HTTP 500",
                         stage="round1")
    monkeypatch.setattr(panel, "review", failed)
    _, events, _ = run(tmp_path, "sweep")
    (err,) = of(events, "error")
    assert "Reviewer" not in err["message"] and "Call " not in err["message"]
    assert "2 of 11 call(s) failed: timed out; HTTP 500" in err["message"]


def test_a_broken_card_is_an_error_event(tmp_path, monkeypatch):
    def broken():
        raise CardError("duplicate id 'skeptic'")
    monkeypatch.setattr(panel, "load_cards", broken)
    run_dir, events, _ = run(tmp_path, "perspectives")
    assert run_dir is None
    (err,) = of(events, "error")
    assert "duplicate id" in err["message"]


def test_a_failed_report_page_says_so_in_the_map(tmp_path, monkeypatch):
    def broken(run_dir):
        raise RuntimeError("no stylesheet")
    monkeypatch.setattr(viewer, "write", broken)
    run_dir, events, _ = run(tmp_path, "quick")
    (m,) = of(events, "map")
    assert m["report"] == str(run_dir) and "no stylesheet" in m["report_error"]
    assert events[-1]["type"] == "done"


def progress_for(tmp_path):
    seat = open_seats([c for c in load_cards() if c.id == "skeptic"], 8)[0]
    run_dir = tmp_path / "run"
    return ChatProgress(run_dir, [seat], {"A": seat.id}, lambda: 0.0, 1), run_dir, seat


def drained(progress) -> list[dict]:
    out = []
    while not progress.queue.empty():
        out.append(progress.queue.get_nowait())
    return out


def answer_file(run_dir, sid):
    write_json(run_dir / "round1" / f"{sid}.json",
               {"result": {"content": {"point_1": {"quote": "bake bread", "point": "Dawn is early."}}}})


def test_a_seat_is_sent_once_whether_its_file_lands_before_or_after_the_call(tmp_path):
    progress, run_dir, seat = progress_for(tmp_path)
    progress.call("round1", 1, 2, seat.name, {})
    assert not [e for e in drained(progress) if e["type"] == "seat"]
    answer_file(run_dir, seat.id)
    progress.landed()
    progress.landed()
    seats = [e for e in drained(progress) if e["type"] == "seat"]
    assert seats == [{"type": "seat", "seat": "skeptic", "name": seat.name, "mode": None, "elapsed_s": 0.0,
                      "points": [{"id": "A-point-1", "text": "Dawn is early.", "quote": "bake bread"}]}]


def test_a_seat_event_bug_never_fails_the_call_and_the_sweep_still_sends_it(tmp_path, monkeypatch):
    progress, run_dir, seat = progress_for(tmp_path)
    answer_file(run_dir, seat.id)
    real = panel.seat_points
    monkeypatch.setattr(panel, "seat_points", lambda *a: 1 / 0)
    progress.call("round1", 1, 1, seat.name, {})
    monkeypatch.setattr(panel, "seat_points", real)
    progress.landed()
    assert len([e for e in drained(progress) if e["type"] == "seat"]) == 1


def test_round_one_start_is_sent_even_when_the_leads_stage_fails(tmp_path):
    fake = FakeServer(slots=4)
    plain = fake.handler

    def handler(request):
        body = json.loads(request.content) if request.content else {}
        if body.get("response_format", {}).get("json_schema", {}).get("schema") == leads.SCHEMA:
            return httpx.Response(500, text="leads broke")
        return plain(request)
    fake.handler = handler
    run_dir, events, _ = run(tmp_path, "perspectives", fake=fake)
    assert json.loads((run_dir / "run.json").read_text())["leads"].get("failed")
    assert any(e["stage"] == "round1" and e["done"] == 0 for e in of(events, "progress"))
    assert len(of(events, "seat")) == 11 and events[-1]["type"] == "done"


def test_started_hears_of_the_run_folder_before_any_event(tmp_path):
    seen: list = []
    events: list[dict] = []

    async def emit(ev: dict) -> None:
        events.append(ev)

    async def go():
        async with Server("http://fake:8080", transport=FakeServer(slots=4).transport()) as server:
            return await run_panel(server, TEXT, "quick", emit, tmp_path / "runs", typed=True,
                                   started=lambda d: seen.append((d, len(events))))
    run_dir = asyncio.run(go())
    assert seen == [(run_dir, 0)]
