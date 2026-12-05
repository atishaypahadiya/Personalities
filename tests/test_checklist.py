import asyncio
import json

import pytest

from council import checklist, prompts
from council.cards import council, load_cards
from council.inputs import Work
from council.llm import Server
from council.review import Progress, new_run, review

from .fake_server import FakeServer, fill

TEXT = ("# Walking weekend\n\nWe meet at the station at 9:30am on Saturday 14 March.\n\n"
        "The coach costs £12 each and leaves from the town hall.\n\n"
        "Lunch is at the Red Lion, about three miles in.")
ITEMS = ["the date and meeting time", "what it costs", "who to contact with questions",
         "what to bring", "what happens if it rains"]


def kind(body) -> str:
    props = body["response_format"]["json_schema"]["schema"]["properties"]
    row = props.get("items", {}).get("items", {})
    if row.get("type") == "string":
        return "items"
    if "present" in row.get("properties", {}):
        return "check"
    return "seat"


def answer(body):
    if kind(body) == "items":
        return {"items": ITEMS}
    if kind(body) == "check":
        return {"items": [
            {"number": 1, "present": True, "quote": "We meet at the station at 9:30am on Saturday 14 March."},
            {"number": 2, "present": True, "quote": "The coach costs £12 each"},
            {"number": 3, "present": True, "quote": "Call Sam on 0123 with questions"},
            {"number": 4, "present": False, "quote": ""},
            {"number": 5, "present": False, "quote": ""}]}
    return fill(body["response_format"]["json_schema"]["schema"])


def test_an_item_counts_as_there_only_with_a_specific_quote_found_in_the_work():
    answers = [{"items": [{"number": 1, "present": True, "quote": "We meet at the station at 9:30am"},
                          {"number": 2, "present": True, "quote": "The coach costs £14 each"},
                          {"number": 3, "present": True, "quote": "Lunch"},
                          {"number": 9, "present": True, "quote": "We meet at the station"},
                          {"number": 4, "present": False, "quote": ""}]},
               {"items": [{"number": 4, "present": True, "quote": "Lunch is at the Red Lion"}]}]
    leads, counts = checklist.missing(ITEMS, answers, TEXT)
    assert [m["item"] for m in leads] == ["what it costs", "who to contact with questions", "what happens if it rains"]
    assert counts == {"items": 5, "present": 2, "unshown": 2, "missing": 3}
    assert not checklist.shows("We ... station ... at", TEXT), "three one-word pieces show nothing specific"
    assert checklist.shows("We meet at ... the town hall", TEXT)
    assert all(m["kind"] == "maybe missing" for m in leads)


def test_missing_items_past_the_cap_are_cut_and_counted():
    items = [f"item {i}" for i in range(10)]
    leads, counts = checklist.missing(items, [], TEXT)
    assert len(leads) == checklist.MAX_MISSING and counts["missing_cut"] == 10 - checklist.MAX_MISSING


def test_items_are_tidied_and_deduplicated():
    assert checklist.parse_items({"items": ["The  date", "the date", " ", "Who to call"]}) == ["The date", "Who to call"]


def test_the_items_call_sees_the_purpose_or_else_the_opening_never_the_whole_work():
    with_about = checklist.items_messages("a trip plan, for the walkers", TEXT)[0]["content"]
    assert "The work is: a trip plan, for the walkers" in with_about and "Red Lion" not in with_about
    long = "Opening line.\n" + "x" * 5000 + "THE END"
    without = checklist.items_messages("", long)[0]["content"]
    assert "Opening line." in without and "THE END" not in without


def test_the_check_call_numbers_the_items_and_says_which_part():
    msg = checklist.check_messages("PART", "a trip plan", ITEMS, 1, 3)[0]["content"]
    assert "This is part 2 of 3 of the work." in msg and "1. the date and meeting time" in msg
    assert "5. what happens if it rains" in msg and "PART" in msg


def test_the_block_comes_after_the_leads_and_says_the_seats_judge():
    w = Work(title="t", source="text", text=TEXT, tokens=1, original_tokens=1, cut=False,
             leads=[{"kind": "two statements", "quote": "a / b", "says": "two values"}],
             missing=[{"kind": "maybe missing", "item": "what to bring"}])
    block = prompts.work_block(w)
    assert block.index("</work>") < block.index("</leads>") < block.index("<checklist>") < block.index("</checklist>")
    assert "- what to bring" in block and "for you to judge" in block
    assert "<checklist>" not in prompts.work_block(Work(title="t", source="text", text=TEXT, tokens=1,
                                                        original_tokens=1, cut=False))


def test_the_warm_up_stops_after_the_checklist_only_when_there_is_one():
    from council.review import CHECKLIST_MARKER, warm_steps
    prefix = "sys <work>w</work>\n\n<checklist>\nx\n</checklist>\n\nrules"
    assert warm_steps(prefix, (CHECKLIST_MARKER,))[-1].endswith("</checklist>\n\n")
    assert len(warm_steps(prefix)) == 1, "a work holding the tag warms as it did before the checklist"


async def run(tmp_path, fake, on: bool, monkeypatch, image=None):
    import council.review as rv
    monkeypatch.setattr(rv, "review_settings", lambda: {"endorse": False, "leads": False, "checklist": on})
    seats, chair = council(load_cards(), ["attacker", "advocate", "realist"])
    w = Work(title="Walking weekend", source="text", text=TEXT, tokens=len(TEXT) // 4,
             original_tokens=len(TEXT) // 4, cut=False, about="a trip plan, for the walkers", image=image)
    async with Server("http://fake:8080", transport=fake.transport()) as server:
        settings = await server.connect()
        run_dir = new_run(tmp_path / "runs", w, seats, chair, settings, seed=7, budget=6000)
        meta = await review(server, run_dir, seats, chair, Progress(open("/dev/null", "w")))
    return run_dir, meta


async def resume(run_dir, fake):
    seats, chair = council(load_cards(), ["attacker", "advocate", "realist"])
    async with Server("http://fake:8080", transport=fake.transport()) as server:
        await server.connect()
        return await review(server, run_dir, seats, chair, Progress(open("/dev/null", "w")))


def seat_chats(fake):
    return [b for b in fake.chats() if kind(b) == "seat"]


def test_the_checklist_is_off_by_default_and_costs_no_call(tmp_path, monkeypatch):
    fake = FakeServer(slots=2, answer=answer)
    run_dir, meta = asyncio.run(run(tmp_path, fake, False, monkeypatch))
    assert meta["checklist"] == {"on": False} and all(kind(b) == "seat" for b in fake.chats())
    assert not (run_dir / "checklist.json").exists()


def test_with_the_checklist_on_every_seat_and_the_chair_see_what_wasnt_shown(tmp_path, monkeypatch):
    fake = FakeServer(slots=2, answer=answer)
    run_dir, meta = asyncio.run(run(tmp_path, fake, True, monkeypatch))
    assert meta["status"] == "done"
    c = meta["checklist"]
    assert c["on"] and c["items"] == 5 and c["present"] == 2 and c["unshown"] == 1 and c["missing"] == 3
    assert c["prompt"] == checklist.prompt_hash() and meta["stages"]["items"]["calls"] == 1
    saved = json.loads((run_dir / "checklist.json").read_text())
    assert saved["items"] == ITEMS and [m["item"] for m in saved["missing"]] == ITEMS[2:]
    assert seat_chats(fake) and all("- who to contact with questions" in b["messages"][-1]["content"]
                                    and "- what it costs" not in b["messages"][-1]["content"]
                                    for b in seat_chats(fake))


def test_a_resumed_run_rebuilds_the_checklist_from_the_saved_calls(tmp_path, monkeypatch):
    run_dir, _ = asyncio.run(run(tmp_path, FakeServer(slots=2, answer=answer), True, monkeypatch))
    for f in (run_dir / "round1").glob("*.json"):
        f.unlink()
    fake = FakeServer(slots=2, answer=answer)
    meta = asyncio.run(resume(run_dir, fake))
    assert meta["status"] == "done" and meta["checklist"]["missing"] == 3
    assert len(seat_chats(fake)) == 3 and len(fake.chats()) == 3, "round one again, no new checklist calls"


@pytest.mark.parametrize("broken", ["items", "check"])
def test_a_failed_checklist_call_leaves_a_review_without_it_and_retries_only_before_seats_answer(
        tmp_path, monkeypatch, broken):
    def bad(body):
        if kind(body) == broken:
            raise RuntimeError("checklist call broke")
        return answer(body)
    fake = FakeServer(slots=2, answer=bad)
    run_dir, meta = asyncio.run(run(tmp_path, fake, True, monkeypatch))
    assert meta["status"] == "done" and "checklist call broke" in meta["checklist"]["failed"]
    assert not any("<checklist>" in b["messages"][-1]["content"] for b in seat_chats(fake))
    fake2 = FakeServer(slots=2, answer=answer)
    assert "failed" in asyncio.run(resume(run_dir, fake2))["checklist"] and fake2.chats() == []
    for f in (run_dir / "round1").glob("*.json"):
        f.unlink()
    meta3 = asyncio.run(resume(run_dir, FakeServer(slots=2, answer=answer)))
    assert "failed" not in meta3["checklist"] and meta3["checklist"]["missing"] == 3


def test_an_empty_checklist_is_a_failed_stage_not_a_clean_bill(tmp_path, monkeypatch):
    def empty(body):
        return {"items": [" ", ""]} if kind(body) == "items" else answer(body)
    run_dir, meta = asyncio.run(run(tmp_path, FakeServer(slots=2, answer=empty), True, monkeypatch))
    assert "empty" in meta["checklist"]["failed"] and "missing" not in meta["checklist"]


def test_a_picture_gets_no_checklist_call(tmp_path, monkeypatch):
    from .test_images import png
    fake = FakeServer(slots=2, answer=answer)
    _, meta = asyncio.run(run(tmp_path, fake, True, monkeypatch, image=str(png(tmp_path / "poster.png"))))
    assert meta["checklist"] == {"on": True, "prompt": checklist.prompt_hash()}
    assert all(kind(b) == "seat" for b in fake.chats())


def test_an_eval_with_the_checklist_turns_it_on_in_every_run(tmp_path, monkeypatch):
    from council import cli
    import council.review as rv
    monkeypatch.setattr(rv, "review_settings", lambda: {"endorse": False, "leads": False, "checklist": False})
    fake = FakeServer(slots=4, answer=answer)
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(cli, "Server", lambda url: Server(url, transport=fake.transport()))
    cli.main(["eval", "--tuning", "tuning-v2", "--only", "choir-clean", "--seeds", "101", "--checklist"])
    eval_dir = next((tmp_path / "runs").glob("eval-*"))
    plan = json.loads((eval_dir / "eval.json").read_text())
    assert plan["checklist"] is True and plan["leads"] is False
    run_meta = json.loads((eval_dir / "choir-clean-s101" / "run.json").read_text())
    assert run_meta["checklist"]["on"] is True and "checklist" in run_meta["stages"]
    assert run_meta["leads"] == {"on": False}
    with pytest.raises(SystemExit, match="leave out --leads and --checklist"):
        cli.main(["eval", "--resume", str(eval_dir), "--checklist"])


def test_a_resume_refuses_checklist_prompts_changed_since_the_run_started(tmp_path, monkeypatch):
    run_dir, _ = asyncio.run(run(tmp_path, FakeServer(slots=2, answer=answer), True, monkeypatch))
    for f in (run_dir / "round1").glob("*.json"):
        f.unlink()
    monkeypatch.setattr(checklist, "prompt_hash", lambda: "changed")
    with pytest.raises(RuntimeError, match="checklist prompts changed"):
        asyncio.run(resume(run_dir, FakeServer(slots=2, answer=answer)))


def test_a_seat_quoting_a_checklist_item_is_not_inventing(tmp_path, monkeypatch):
    def quoting(body):
        if kind(body) != "seat":
            return answer(body)
        out = fill(body["response_format"]["json_schema"]["schema"])
        for part in out.values():
            if isinstance(part, dict) and "quote" in part:
                part["quote"] = "who to contact with questions"
        return out
    _, meta = asyncio.run(run(tmp_path, FakeServer(slots=2, answer=quoting), True, monkeypatch))
    sources = {src for seat in meta["checks"]["round1"].values() for src in seat["quotes"].values()}
    assert sources == {"checklist"}


def test_replay_refuses_the_leads_and_checklist_flags():
    from council import cli
    with pytest.raises(SystemExit, match="leave out --leads and --checklist"):
        cli.main(["eval", "--replay", "chairman", "eval-x", "--checklist"])
