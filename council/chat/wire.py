"""Just enough HTTP/1.1 for one local page: one request per connection, JSON answers and server-sent events."""
from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from dataclasses import dataclass
from urllib.parse import parse_qs, urlsplit

HEAD_LIMIT = 64 * 1024
MAX_JSON = 1024 * 1024
READ_TIMEOUT_S = 30
DRAIN_TIMEOUT_S = 30
# A panel's chairman can go minutes without an event; a comment line keeps proxies and the browser from
# taking the quiet stream for a dead one.
PING_S = 15
# Answering before reading the whole body closes the socket with bytes unread, and the reset can reach the
# client before the answer does; so an error reads on, this far, before closing.
DISCARD_MAX = 64 * 1024 * 1024
DISCARD_S = 5
REASONS = {200: "OK", 400: "Bad Request", 403: "Forbidden", 404: "Not Found", 405: "Method Not Allowed",
           408: "Request Timeout", 409: "Conflict", 411: "Length Required", 413: "Content Too Large",
           500: "Internal Server Error", 503: "Service Unavailable"}
# The page's address carries the token, so nothing it links to should learn it.
COMMON = ("Cache-Control: no-store\r\nReferrer-Policy: no-referrer\r\nX-Content-Type-Options: nosniff\r\n"
          "Connection: close\r\n")


class HttpError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


@dataclass
class Request:
    method: str
    path: str
    query: dict[str, str]
    headers: dict[str, str]
    length: int
    reader: asyncio.StreamReader
    read: bool = False

    async def body(self, limit: int, too_big: str = "That request is too big.") -> bytes:
        if self.length > limit:
            raise HttpError(413, too_big)
        async with asyncio.timeout(READ_TIMEOUT_S):
            data = await self.reader.readexactly(self.length)
        self.read = True
        return data

    async def discard(self) -> None:
        """Reads an unread body, within bounds, so an early answer isn't lost to a reset."""
        if self.read:
            return
        self.read, left = True, min(self.length, DISCARD_MAX)
        try:
            async with asyncio.timeout(DISCARD_S):
                while left > 0:
                    chunk = await self.reader.read(min(left, 1 << 16))
                    if not chunk:
                        return
                    left -= len(chunk)
        except (TimeoutError, ConnectionError):
            pass

    async def json(self) -> dict:
        try:
            data = json.loads(await self.body(MAX_JSON) or b"{}")
        except ValueError:
            raise HttpError(400, "That request wasn't JSON.") from None
        if not isinstance(data, dict):
            raise HttpError(400, "That request wasn't a JSON object.")
        return data


async def read_request(reader: asyncio.StreamReader) -> Request | None:
    """The request line, headers and body length; None when the client left before sending one."""
    try:
        async with asyncio.timeout(READ_TIMEOUT_S):
            head = await reader.readuntil(b"\r\n\r\n")
    except asyncio.IncompleteReadError:
        return None
    except asyncio.LimitOverrunError:
        raise HttpError(400, "The request's headers are too long.") from None
    lines = head.decode("latin-1").split("\r\n")
    try:
        method, target, _ = lines[0].split(" ")
    except ValueError:
        raise HttpError(400, "That isn't an HTTP request.") from None
    headers = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    if "transfer-encoding" in headers:
        raise HttpError(411, "Send the request with a Content-Length.")
    try:
        length = int(headers.get("content-length", "0"))
    except ValueError:
        length = -1
    if length < 0:
        raise HttpError(400, "The request's Content-Length isn't a number.")
    url = urlsplit(target)
    query = {k: v[0] for k, v in parse_qs(url.query, keep_blank_values=True).items()}
    return Request(method, url.path, query, headers, length, reader)


async def send(writer: asyncio.StreamWriter, status: int, body: bytes, ctype: str) -> None:
    head = (f"HTTP/1.1 {status} {REASONS.get(status, 'Error')}\r\nContent-Type: {ctype}\r\n"
            f"Content-Length: {len(body)}\r\n{COMMON}\r\n")
    writer.write(head.encode() + body)
    await writer.drain()


async def send_json(writer: asyncio.StreamWriter, status: int, obj: dict) -> None:
    await send(writer, status, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")


class Sse:
    """A server-sent event stream that outlives its reader: once the page has gone, sends become no-ops.
    While started, a quiet stream gets a comment line every ping_s, and a ping that fails marks the reader gone."""

    def __init__(self, writer: asyncio.StreamWriter, ping_s: float = PING_S):
        self.writer = writer
        self.open = True
        self.ping_s = ping_s
        self._lock = asyncio.Lock()
        self._last = 0.0
        self._pinger: asyncio.Task | None = None

    async def start(self) -> None:
        await self._write(f"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n{COMMON}\r\n".encode())
        self._pinger = asyncio.create_task(self._ping())

    def stop(self) -> None:
        if self._pinger:
            self._pinger.cancel()

    async def send(self, event: dict) -> bool:
        await self._write(f"data: {json.dumps(event, ensure_ascii=False)}\n\n".encode())
        return self.open

    async def _ping(self) -> None:
        loop = asyncio.get_running_loop()
        while self.open:
            await asyncio.sleep(max(0.0, self._last + self.ping_s - loop.time()))
            if loop.time() - self._last >= self.ping_s:
                await self._write(b": ping\n\n")

    async def _write(self, data: bytes) -> None:
        async with self._lock:
            if self.writer.is_closing():
                self.open = False
            if not self.open:
                return
            self.writer.write(data)
            self._last = asyncio.get_running_loop().time()
            try:
                async with asyncio.timeout(DRAIN_TIMEOUT_S):
                    await self.writer.drain()
            except (ConnectionError, RuntimeError, TimeoutError):
                self.open = False


class Feed:
    """A run's events so far, for a page that reloads, and a wake-up for pages that follow it live."""

    def __init__(self):
        self.events: list[dict] = []
        self.done = False
        self._cond = asyncio.Condition()

    async def add(self, event: dict) -> None:
        async with self._cond:
            self.events.append(event)
            self._cond.notify_all()

    async def finish(self) -> None:
        async with self._cond:
            self.done = True
            self._cond.notify_all()

    async def follow(self) -> AsyncIterator[dict]:
        seen = 0
        while True:
            async with self._cond:
                await self._cond.wait_for(lambda seen=seen: seen < len(self.events) or self.done)
                new, done = self.events[seen:], self.done
            seen += len(new)
            for event in new:
                yield event
            if done:
                return
