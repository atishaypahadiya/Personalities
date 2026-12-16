import asyncio
import json

import httpx
import pytest

from council.chat.talk import (NOTE, leans_to_verdict, split_offer, stream_events,
                               stream_reply, system_prompt)
from council.llm import CallError, Server

PANEL = {
    "title": "Pricing page",
    "seats": [{"seat": "skeptic", "name": "The Skeptic",
               "points": [{"id": "p1", "text": "Nobody asked for tiers", "quote": "three tiers"}]}],
    "map": {"sections": [{"name": "Where they split",
                          "lines": [{"text": "Tiers help or confuse", "ids": ["p1"]}]}]},
    "marks": {"p1": "wrong", "q": "Useful", "when": "2026-01-02T03:04:05Z"},
}


def sse(chunks: list[str]) -> bytes:
    lines = [f"data: {json.dumps({'choices': [{'delta': {'content': c}}]})}\n\n" for c in chunks]
    return ("".join(lines) + "data: [DONE]\n\n").encode()


def server(chunks: list[str], seen: list | None = None) -> Server:
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append((request.url.path, json.loads(request.content)))
        return httpx.Response(200, content=sse(chunks), headers={"content-type": "text/event-stream"})
    return Server("http://x", transport=httpx.MockTransport(handler))


def collect(gen) -> list:
    async def go():
        return [e async for e in gen]
    return asyncio.run(go())


def test_stream_reply_yields_deltas_in_order_and_sends_request():
    seen: list = []
    out = collect(stream_reply(server(["Hel", "lo", "!"], seen), [{"role": "user", "content": "hi"}]))
    assert out == ["Hel", "lo", "!"]
    path, body = seen[0]
    assert path == "/v1/chat/completions"
    assert body["stream"] is True and body["temperature"] == 0.7
    assert body["max_tokens"] == 1500


def test_split_offer():
    assert split_offer("Nice idea.\n[[panel]]") == ("Nice idea.", True)
    assert split_offer("Nice idea.") == ("Nice idea.", False)


def test_leans_to_verdict():
    for t in ["You should go with option B", "I recommend the first one", "It scores 8/10",
              "the best choice is the second", "My verdict: keep the free tier.", "I'd go with the shorter headline.",
              "Honestly it's a 7/10 from me.", "I'd rate it 4 out of 5.", "Option B is the way to go."]:
        assert leans_to_verdict(t), t
    for t in ["The biggest split is between price and trust.", "Which matters more to you, speed or trust?",
              "Let's go with the flow and see what you want to share.", "About 1/5 of the budget goes to ads.",
              "4 out of 5 seats agree on the price.", "The meeting on 3/10 moved to Friday.",
              "The best option depends on what you value.", "I can suggest a few angles to think about.",
              "Want me to go with a full panel instead?"]:
        assert not leans_to_verdict(t), t


def test_system_prompt_uses_only_whitelisted_panel_fields():
    p = system_prompt(PANEL)
    assert "Tiers help or confuse" in p and "Nobody asked for tiers" in p and "[[panel]]" in p
    for leaked in ["Useful", "wrong", "2026-01-02", "marks"]:
        assert leaked not in p
    assert "Nobody asked" not in system_prompt(None)


def test_events_hold_back_split_marker():
    events = collect(stream_events(server(["Good idea.\n[[pan", "el]]"]), []))
    texts = "".join(e["text"] for e in events if e["type"] == "token")
    assert "[[" not in texts and "pan" not in texts.replace("Good idea.", "")
    assert texts.strip() == "Good idea."
    assert events[-1] == {"type": "offer"}


def test_events_release_false_marker_start():
    events = collect(stream_events(server(["a [[", "b]] c"]), []))
    assert "".join(e["text"] for e in events if e["type"] == "token") == "a [[b]] c"
    assert all(e["type"] == "token" for e in events)


def test_events_note_on_verdict_leaning_only_with_a_panel():
    events = collect(stream_events(server(["I recommend ", "option B."]), [], panel=True))
    assert events[-1] == {"type": "note", "text": "This reply leans toward a verdict."}
    assert NOTE == events[-1]["text"]
    plain = collect(stream_events(server(["I recommend ", "option B."]), []))
    assert all(e["type"] == "token" for e in plain)


def failing(status: int, body: bytes, ctype: str = "application/json") -> Server:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(status, content=body, headers={"content-type": ctype})
    return Server("http://x", transport=httpx.MockTransport(handler))


def test_an_http_error_carries_llama_servers_own_message():
    body = json.dumps({"error": {"code": 400, "type": "exceed_context_size_error",
                                 "message": "the request exceeds the available context size"}}).encode()
    with pytest.raises(CallError, match="the request exceeds the available context size") as e:
        collect(stream_reply(failing(400, body), []))
    assert e.value.status == 400


def test_an_http_error_without_json_gives_the_status_line():
    with pytest.raises(CallError, match="HTTP 500 Internal Server Error") as e:
        collect(stream_reply(failing(500, b"slot 3: failed", "text/plain"), []))
    assert e.value.status == 500


def test_an_error_line_mid_stream_raises():
    lines = (f"data: {json.dumps({'choices': [{'delta': {'content': 'Hel'}}]})}\n\n"
             f"data: {json.dumps({'error': {'code': 500, 'message': 'Context size has been exceeded.'}})}\n\n")
    with pytest.raises(CallError, match="Context size has been exceeded"):
        collect(stream_reply(failing(200, lines.encode(), "text/event-stream"), []))


def test_events_marker_in_one_chunk_keeps_the_text():
    events = collect(stream_events(server(["Nice idea.\n[[panel]]"]), []))
    assert "".join(e["text"] for e in events if e["type"] == "token") == "Nice idea."
    assert events[-1] == {"type": "offer"}


def test_events_trailing_whitespace_after_marker_leaks_nothing():
    for chunks in (["Nice idea.\n[[panel]]", "\n"], ["Nice idea.\n[[panel]]\n"]):
        events = collect(stream_events(server(chunks), []))
        assert "".join(e["text"] for e in events if e["type"] == "token") == "Nice idea."
        assert events[-1] == {"type": "offer"}


def test_events_mid_reply_marker_never_shows_and_offers_nothing():
    events = collect(stream_events(server(["[[panel]]", " thanks"]), []))
    assert "".join(e["text"] for e in events if e["type"] == "token") == " thanks"
    assert {"type": "offer"} not in events
