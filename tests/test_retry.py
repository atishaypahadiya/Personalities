import asyncio

import httpx
import pytest

from council import llm
from council.llm import CallError, Server, ServerError
# Imported at collection, before the autouse fixture swaps it for a zero wait.
from council.llm import retry_delay as real_retry_delay

from .fake_server import FakeServer

SCHEMA = {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"]}


def flaky(fake: FakeServer, failures: list):
    """The fake server, but each chat call first meets the next failure in the list (an exception to
    raise or a status to answer), until the list runs out."""
    calls = []

    def handler(request):
        if request.url.path == "/v1/chat/completions":
            calls.append(request)
            if failures:
                f = failures.pop(0)
                if isinstance(f, int):
                    return httpx.Response(f, text="busy")
                raise f("simulated", request=request)
        return fake.handler(request)
    return httpx.MockTransport(handler), calls


async def chat(transport):
    async with Server("http://fake:8080", transport=transport) as server:
        await server.connect()
        return await server.chat([{"role": "user", "content": "hi"}], schema=SCHEMA, temperature=0.0,
                                 seed=1, max_tokens=50)


def test_a_dropped_connection_and_a_busy_server_are_retried_and_recorded():
    transport, calls = flaky(FakeServer(), [httpx.RemoteProtocolError, 503, httpx.ConnectError])
    r = asyncio.run(chat(transport))
    assert len(calls) == 4 and r["retries"] == ["RemoteProtocolError", "HTTP 503", "ConnectError"]


def test_a_call_that_works_first_time_records_no_retries():
    transport, calls = flaky(FakeServer(), [])
    assert "retries" not in asyncio.run(chat(transport)) and len(calls) == 1


def test_a_server_that_stays_gone_gives_up_after_the_last_try():
    transport, calls = flaky(FakeServer(), [httpx.ConnectError] * 50)
    with pytest.raises(ServerError, match="lost the llama-server"):
        asyncio.run(chat(transport))
    assert len(calls) == llm.RETRY_TRIES


def test_a_lasting_server_error_is_reported_with_its_status_after_the_last_try():
    transport, calls = flaky(FakeServer(), [500] * 50)
    with pytest.raises(CallError) as e:
        asyncio.run(chat(transport))
    assert e.value.status == 500 and len(calls) == llm.RETRY_TRIES


@pytest.mark.parametrize("failure", [httpx.ReadTimeout, 501, 400, httpx.LocalProtocolError])
def test_answers_that_wont_change_and_a_read_timeout_are_not_retried(failure):
    transport, calls = flaky(FakeServer(), [failure])
    with pytest.raises(CallError):
        asyncio.run(chat(transport))
    assert len(calls) == 1


def test_waits_grow_with_equal_jitter_up_to_the_cap():
    for attempt in range(10):
        step = min(llm.RETRY_CAP_S, llm.RETRY_BASE_S * 2 ** attempt)
        waits = [real_retry_delay(attempt) for _ in range(200)]
        assert all(step / 2 <= w <= step for w in waits) and max(waits) - min(waits) > step / 4
    # The tries reach across the budget: even the shortest waits add up to most of it.
    assert sum(min(llm.RETRY_CAP_S, llm.RETRY_BASE_S * 2 ** a) / 2 for a in range(llm.RETRY_TRIES - 1)) >= 0.8 * llm.RETRY_BUDGET_S


def test_retries_stop_at_the_time_budget(monkeypatch):
    clock = [0.0]
    monkeypatch.setattr(llm.time, "monotonic", lambda: clock[0])

    async def sleep(s):
        clock[0] += s
    monkeypatch.setattr(llm.asyncio, "sleep", sleep)
    monkeypatch.setattr(llm, "retry_delay", lambda attempt: 25.0)
    transport, calls = flaky(FakeServer(), [httpx.ConnectError] * 50)
    with pytest.raises(ServerError, match=r"after \d+ tries"):
        asyncio.run(chat(transport))
    assert len(calls) == 4 and clock[0] == llm.RETRY_BUDGET_S, "tries at 0, 25, 50 and 60 s, then it gives up"


@pytest.mark.parametrize("failure, kind, says", [
    (httpx.ReadError, "ReadError", "simulated"),
    (httpx.ConnectTimeout, "ConnectTimeout", "no response after"),
])
def test_the_last_retryable_error_keeps_its_old_kind_and_message(failure, kind, says):
    transport, calls = flaky(FakeServer(), [failure] * 50)
    with pytest.raises(CallError) as e:
        asyncio.run(chat(transport))
    assert e.value.kind == kind and says in str(e.value) and "tries" in str(e.value)
    assert len(calls) == llm.RETRY_TRIES


def test_a_retry_that_finds_another_model_stops_the_run():
    fake = FakeServer()
    swapped = {"on": False}

    def handler(request):
        if request.url.path == "/v1/chat/completions" and not swapped["on"]:
            swapped["on"] = True
            raise httpx.ConnectError("restarting", request=request)
        if request.url.path == "/props" and swapped["on"]:
            return httpx.Response(200, json={"total_slots": fake.slots, "model_path": "/m/other.gguf"})
        return fake.handler(request)
    with pytest.raises(ServerError, match="changed while the run was going"):
        asyncio.run(chat(httpx.MockTransport(handler)))


def test_a_retry_waits_while_the_same_server_is_still_loading():
    fake = FakeServer()
    state = {"down": True, "loading": 2}

    def handler(request):
        if request.url.path == "/v1/chat/completions" and state["down"]:
            state["down"] = False
            raise httpx.ConnectError("restarting", request=request)
        if request.url.path == "/props" and not state["down"] and state["loading"]:
            state["loading"] -= 1
            return httpx.Response(503, json={"error": {"message": "Loading model"}})
        return fake.handler(request)
    r = asyncio.run(chat(httpx.MockTransport(handler)))
    assert r["retries"] == ["ConnectError", "HTTPStatusError", "HTTPStatusError"]


def test_an_empty_slot_save_falls_back_to_reading_the_prefix_in_every_slot():
    fake = FakeServer(slots=3)

    def handler(request):
        if "action=save" in str(request.url):
            return httpx.Response(200, json={"id_slot": 0, "n_saved": 0, "n_written": 0})
        return fake.handler(request)

    async def go():
        async with Server("http://fake:8080", transport=httpx.MockTransport(handler)) as server:
            await server.connect()
            return await server.warm("x" * 4000, 3)
    w = asyncio.run(go())
    assert w["method"] == "process" and "came back empty" in w["fallback"]


def test_a_review_records_its_retries_by_stage_and_still_finishes(tmp_path):
    from council.cards import council, load_cards
    from council.inputs import Work
    from council.review import Progress, new_run, review
    transport, _ = flaky(FakeServer(slots=2), [httpx.ReadError, 502])
    seats, chair = council(load_cards(), ["attacker", "advocate", "realist"])
    w = Work(title="Notes", source="text", text="We meet on Saturday at 9am at the station.", tokens=12,
             original_tokens=12, cut=False, about="a trip note")

    async def go():
        async with Server("http://fake:8080", transport=transport) as server:
            settings = await server.connect()
            # Off, so the first two calls, which the flaky transport fails, are round one's.
            run_dir = new_run(tmp_path, w, seats, chair, settings, seed=7, budget=6000, leads=False)
            return await review(server, run_dir, seats, chair, Progress(open("/dev/null", "w")))
    meta = asyncio.run(go())
    assert meta["status"] == "done" and meta["stages"]["round1"]["retries"] == 2
    assert not any("retries" in st for name, st in meta["stages"].items() if name != "round1")
