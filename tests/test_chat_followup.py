import asyncio
import json
from datetime import datetime

import httpx
import pytest

from council.cards import load_cards
from council.chat.followup import ask_seat, parse_at
from council.chat.panel import run_panel, seat_points
from council.llm import CallError, Server

from .fake_server import FakeServer
from .test_chat_talk import sse

SEATS = {"skeptic": "The Technical Skeptic", "first-principles": "The First-Principles Questioner",
         "long-horizon": "The Long-horizon Thinker", "outsider": "The Outside Observer",
         "attacker": "The Attacker"}
TEXT = "A plan to open a small bakery.\n\n" + "We bake bread at dawn and sell it by nine. " * 10


def test_parse_at_by_id_and_name():
    assert parse_at("@skeptic why?", SEATS) == ("skeptic", "why?")
    assert parse_at("@Technical Skeptic why does step two fail?", SEATS) == ("skeptic", "why does step two fail?")
    assert parse_at("@The Technical Skeptic, why?", SEATS) == ("skeptic", "why?")
    assert parse_at("@first principles what if?", SEATS) == ("first-principles", "what if?")
    assert parse_at("@LONG-HORIZON and later?", SEATS) == ("long-horizon", "and later?")


def test_parse_at_prefers_the_longest_match():
    seats = {"outsider": "The Outside Observer", "out": "Out Of Scope"}
    assert parse_at("@out of scope why?", seats) == ("out", "why?")
    assert parse_at("@outsider why?", seats) == ("outsider", "why?")


def test_parse_at_rejects_the_rest():
    assert parse_at("@nobody why?", SEATS) is None
    assert parse_at("hello @skeptic", SEATS) is None
    assert parse_at("@skepticism why?", SEATS) is None
    assert parse_at("@skeptic", SEATS) is None
    assert parse_at("@skeptic   ", SEATS) is None


@pytest.fixture
def panel(tmp_path):
    async def go():
        async with Server("http://fake:8080", transport=FakeServer(slots=4).transport()) as s:
            return await run_panel(s, TEXT, "quick", _drop, tmp_path / "runs", typed=True)

    async def _drop(ev):
        pass
    return asyncio.run(go())


def chat_server(chunks, seen):
    def handler(request):
        seen.append(json.loads(request.content))
        return httpx.Response(200, content=sse(chunks), headers={"content-type": "text/event-stream"})
    return Server("http://x", transport=httpx.MockTransport(handler))


def collect(gen):
    async def go():
        return [t async for t in gen]
    return asyncio.run(go())


def test_ask_seat_sends_only_that_seats_context_and_logs_the_answer(panel):
    meta = json.loads((panel / "run.json").read_text())
    (panel / "marks.json").write_text(json.dumps({"p1": "wrong", "q": "SECRETMARK", "when": "x"}))
    label = next(lab for lab, sid in meta["labels"].items() if sid == "skeptic")
    points = seat_points(panel, "skeptic", label)
    seen: list = []
    out = collect(ask_seat(chat_server(["Step ", "two fails."], seen), panel, "skeptic", "why does step two fail?"))
    assert out == ["Step ", "two fails."]

    sent = json.dumps(seen[0]["messages"])
    skeptic = next(c for c in load_cards() if c.id == "skeptic")
    assert skeptic.name in sent and "bake bread at dawn" in sent and "why does step two fail?" in sent
    assert points and all(p["text"] in sent for p in points)
    for c in load_cards():
        if c.id != "skeptic" and c.name.removeprefix("The ") != skeptic.name.removeprefix("The "):
            assert c.name not in sent and c.name.removeprefix("The ") not in sent, c.name
    assert "SECRETMARK" not in sent

    rows = [json.loads(line) for line in (panel / "followups.jsonl").read_text().splitlines()]
    assert len(rows) == 1 and rows[0]["seat"] == "skeptic"
    assert rows[0]["question"] == "why does step two fail?" and rows[0]["answer"] == "Step two fails."
    assert datetime.fromisoformat(rows[0]["at"]).tzinfo is not None


def test_a_second_follow_up_appends(panel):
    for q in ("one?", "two?"):
        collect(ask_seat(chat_server(["a"], []), panel, "realist", q))
    rows = (panel / "followups.jsonl").read_text().splitlines()
    assert [json.loads(r)["question"] for r in rows] == ["one?", "two?"]


def test_a_failed_stream_logs_nothing(panel):
    bad = Server("http://x", transport=httpx.MockTransport(lambda r: httpx.Response(500)))
    with pytest.raises(CallError, match="HTTP 500"):
        collect(ask_seat(bad, panel, "skeptic", "why?"))
    assert not (panel / "followups.jsonl").exists()


def test_an_unknown_seat_is_an_error(panel):
    with pytest.raises(KeyError):
        collect(ask_seat(chat_server(["a"], []), panel, "nobody", "why?"))
