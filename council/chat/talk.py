"""The chat model: streamed replies, its rules, and the checks on what it says."""
from __future__ import annotations

import json
import re
from typing import AsyncIterator

from ..llm import CallError, Server

MARKER = "[[panel]]"
NOTE = "This reply leans toward a verdict."
MAX_TOKENS = 1500

RULES = f"""You are the chat in a local tool that reviews the owner's work with a council of personas. Chat normally and briefly.

When the owner shares an idea, a draft or a decision, answer it normally, then end with {MARKER} on its own line. That offers them a panel; do not mention the marker.

When a panel is in context, lay out its angles. Never recommend, rank or score.

If asked what to do, name the biggest split in the panel and ask the one question whose answer would settle it for the owner. Do not choose for them.

Never invent a seat's view beyond what the panel says."""

SWEEP = ("This panel was a Sweep: one plain reviewer called eleven times, its points merged into one map, so there "
         "are no seats. Speak of how many calls raised a point, never of one call or what a call thinks.")

# Why a rule set and not a model call: the check runs after tokens are already on screen.
# Each pattern needs verdict or score wording, so plain chat ("go with the flow", "4 out of 5 seats") passes.
_SCORE = r"\d+(\.\d+)?\s*(/|out of)\s*(5|10|100)\b"
_VERDICT = [re.compile(p, re.I) for p in (
    r"\byou should (go with|pick|choose|take|use|ship|drop|launch)\b",
    r"\bi(?: would|'d|’d)? (recommend|advise)\b",
    r"\b(i'd|i’d|i would|just) go with\b",
    r"\bmy (verdict|recommendation|advice|pick|vote)\b",
    r"\b(scores?|scored|rate|rated|rating|grade|give it)\b[^.?!]{0,30}?\b" + _SCORE,
    r"\ban? \d+(\.\d+)?\s*/\s*10\b",
    r"\bthe (best|right|better|clear|obvious) (choice|option|call|pick|move) (is|would be|here is)\b",
    r"\b(is|would be|seems) the (best|right|better|clear|obvious) (choice|option|call|pick|move)\b",
    r"\bis the way to go\b",
)]


def system_prompt(panel: dict | None) -> str:
    if not panel:
        return RULES
    out = [RULES, "", *([SWEEP, ""] if panel.get("sweep") else []), f"Panel on: {panel.get('title', '')}"]
    for seat in panel.get("seats", []):
        out.append(f"\n{seat.get('name', seat.get('seat', ''))}:")
        for p in seat.get("points", []):
            out.append(f"- [{p['id']}] {p['text']} (\"{p.get('quote', '')}\")")
    out.append("\nMap:")
    for sec in panel.get("map", {}).get("sections", []):
        out.append(f"\n{sec['name']}")
        for line in sec.get("lines", []):
            quote = f" (\"{line['quote']}\")" if line.get("quote") else ""
            out.append(f"- {line['text']}{quote} [{', '.join(line.get('ids', []))}]")
    return "\n".join(out)


def split_offer(reply: str) -> tuple[str, bool]:
    text = reply.rstrip()
    if text.endswith(MARKER):
        return text[: -len(MARKER)].rstrip(), True
    return reply, False


def leans_to_verdict(reply: str) -> bool:
    return any(p.search(reply) for p in _VERDICT)


def _message(data, fallback: str) -> str:
    err = data.get("error") if isinstance(data, dict) else None
    msg = err.get("message") if isinstance(err, dict) else err if isinstance(err, str) else None
    return msg.strip() if isinstance(msg, str) and msg.strip() else fallback


async def stream_reply(server: Server, messages: list[dict]) -> AsyncIterator[str]:
    body = {"messages": messages, "stream": True, "temperature": 0.7, "max_tokens": MAX_TOKENS}
    async with server.http.stream("POST", "/v1/chat/completions", json=body) as r:
        if r.status_code >= 400:
            await r.aread()
            status = f"llama-server answered HTTP {r.status_code} {r.reason_phrase}".strip()
            try:
                data = r.json()
            except ValueError:
                data = None
            raise CallError(_message(data, status), status=r.status_code, kind="HTTPStatusError")
        async for line in r.aiter_lines():
            if not line.startswith("data: "):
                continue
            data = line[6:].strip()
            if data == "[DONE]":
                return
            chunk = json.loads(data)
            # llama-server reports a failure after the 200 as one more data line, then ends the stream.
            if isinstance(chunk, dict) and "error" in chunk:
                raise CallError(_message(chunk, "llama-server stopped the reply with an error"), kind="StreamError")
            for choice in chunk.get("choices", []):
                text = choice.get("delta", {}).get("content")
                if text:
                    yield text


def _held(buf: str) -> int:
    """Length of the buffer's tail that could still become the marker."""
    for n in range(min(len(buf), len(MARKER) - 1), 0, -1):
        if MARKER.startswith(buf[-n:]):
            return n
    return 0


async def stream_events(server: Server, messages: list[dict], panel: bool = False) -> AsyncIterator[dict]:
    """A reply as token, offer and note events; the verdict note only matters when a panel is being discussed."""
    full, pending = "", ""
    async for text in stream_reply(server, messages):
        full += text
        pending += text
        if MARKER in pending:
            continue
        keep = _held(pending)
        out, pending = pending[: len(pending) - keep], pending[len(pending) - keep:]
        if out:
            yield {"type": "token", "text": out}
    visible, offer = split_offer(full)
    rest = pending.replace(MARKER, "")
    if offer:
        rest = rest.rstrip()
    visible = visible.replace(MARKER, "")
    if rest:
        yield {"type": "token", "text": rest}
    if offer:
        yield {"type": "offer"}
    if panel and leans_to_verdict(visible):
        yield {"type": "note", "text": NOTE}
