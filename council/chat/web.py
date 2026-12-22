"""The chat's local web server: the page, the chat model, panels, follow-ups, marks and dropped files."""
from __future__ import annotations

import asyncio
import contextlib
import hmac
import re
import secrets
import signal
import sys
import traceback
import webbrowser
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from pathlib import Path

import httpx

from .. import marks, viewer
from ..cards import ROOT
from ..injection import visible
from ..inputs import InputError
from ..llm import CallError, Server, ServerError
from ..review import read_json
from .entries import (PANEL_THIS, URL, history, mode_of, now, perspectives_size, piece_of, replay, safe_name,
                      shared_at)
from .view import sections, shown_name
from .followup import ask_seat, parse_at
from .lifecycle import ModelServer, NotLoading
from .panel import MODES, estimate, read_work, run_panel, seat_points, sentence, short
from . import preflight
from .projects import Projects, key_for
from .store import ChatGone, Chats, valid
from .talk import stream_events, system_prompt
from .wire import HEAD_LIMIT, PING_S, Feed, HttpError, Request, Sse, read_request, send, send_json

RUNS = ROOT / "runs"
MAX_FILE = 25 * 1024 * 1024
IDLE_EVERY_S = 30
PAGE = Path(__file__).with_name("page.html")
# The site's own font files; the package keeps a copy because the report embeds them.
FONTS = {f"/fonts/{name}.woff2": viewer.ASSETS / "fonts" / f"{name}.woff2"
         for name in ("fraunces", "newsreader", "urbanist")}
PLACEHOLDER = b"<!DOCTYPE html><meta charset=utf-8><title>Council</title><p>The chat page isn't built yet.</p>"
WAIT = {"type": "wait", "text": "Waiting for the panel to finish."}
FORGOTTEN = "This chat was forgotten, so nothing more is saved to it."
NO_CALLS = ("A Sweep's calls are one plain reviewer asked many times, so there's no seat to ask; "
            "ask about the panel without the @ and the chat answers.")


# Where a digest's notes end and the text itself begins: text_digest's and page_digest's headings.
TEXT_MARK = r"\n\n## (?:Page )?[Tt]ext\n\n"


def latest_context(entries: list[dict], at: int) -> dict | None:
    """The settled line for the message at, as last corrected."""
    return next((e for e in reversed(entries) if e.get("type") == "context" and e.get("about") == at), None)


def quoted(line: dict, quote_of: dict[str, str]) -> dict:
    q = next((quote_of[i] for i in line["ids"] if i in quote_of), "")
    return {**line, "quote": q} if q else line


class App:
    def __init__(self, runs: Path, model, *, make_server: Callable[[str], Server] = Server,
                 token: str | None = None, max_file: int = MAX_FILE, ping_s: float = PING_S):
        self.runs = Path(runs)
        self.chats = Chats(self.runs)
        self.projects = Projects(self.runs)
        self.filling: dict[tuple[str, int], asyncio.Task] = {}
        self.model = model
        self.make_server = make_server
        self.token = token or secrets.token_urlsafe(32)
        self.max_file = max_file
        self._estimates: dict[str, int] | None = None
        self.ping_s = ping_s
        self.port: int | None = None
        self.server: asyncio.Server | None = None
        # The panel holds this for its whole run, so its slots are never shared with a chat reply.
        self.slots = asyncio.Lock()
        self.feeds: dict[str, Feed] = {}
        self.panel: str | None = None
        self.panel_task: asyncio.Task | None = None
        self.routes = {("GET", "/"): self.page, ("POST", "/api/say"): self.say,
                       ("POST", "/api/panel"): self.post_panel, ("GET", "/api/events"): self.events,
                       ("POST", "/api/ask"): self.ask, ("POST", "/api/mark"): self.mark,
                       ("GET", "/api/chat"): self.chat, ("POST", "/api/chat"): self.new_chat,
                       ("GET", "/api/chats"): self.chat_list,
                       ("POST", "/api/context"): self.preflight, ("POST", "/api/context/set"): self.correct,
                       ("POST", "/api/size"): self.size, ("POST", "/api/file"): self.file,
                       ("GET", "/api/model"): self.model_state, ("GET", "/api/run"): self.run_info,
                       ("GET", "/api/useful"): self.useful,
                       ("GET", "/report"): self.report,
                       **{("GET", path): self.font for path in FONTS}}

    async def start(self, port: int) -> None:
        self.server = await asyncio.start_server(self.handle, "127.0.0.1", port, limit=HEAD_LIMIT)
        self.port = self.server.sockets[0].getsockname()[1]

    async def close(self) -> None:
        if self.server:
            self.server.close()
            self.server.close_clients()
        if self.panel_task and not self.panel_task.done():
            self.panel_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self.panel_task
        await self.model.close()

    async def idle(self, every: float = IDLE_EVERY_S) -> None:
        while True:
            await asyncio.sleep(every)
            try:
                await self.model.stop_if_idle()
            except Exception:  # noqa: BLE001 - a failed check mustn't end the checks that follow
                traceback.print_exc()

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        req = None
        try:
            req = await read_request(reader)
            if req is None:
                return
            self.guard(req)
            route = self.routes.get((req.method, req.path))
            if route is None:
                known = any(path == req.path for _, path in self.routes)
                raise HttpError(405 if known else 404, "There's nothing here.")
            await route(req, writer)
        except HttpError as e:
            await self.refuse(writer, req, e.status, e.message)
        except TimeoutError:
            # A stalled client won't send the rest, so there's nothing worth waiting to discard.
            await self.refuse(writer, None, 408, "The request took too long to arrive.")
        except (ConnectionError, asyncio.IncompleteReadError):
            pass
        except Exception as e:  # noqa: BLE001 - one bad request mustn't take the page down
            traceback.print_exc()
            with contextlib.suppress(ConnectionError, RuntimeError):
                await send_json(writer, 500, {"error": sentence("Something went wrong in the chat", short(e))})
        finally:
            writer.close()

    @staticmethod
    async def refuse(writer: asyncio.StreamWriter, req: Request | None, status: int, message: str) -> None:
        with contextlib.suppress(ConnectionError, RuntimeError):
            await send_json(writer, status, {"error": message})
            if req is not None:
                await req.discard()

    def guard(self, req: Request) -> None:
        # A page on another site can reach 127.0.0.1 through a rebound DNS name; its Host header gives it away.
        if req.headers.get("host") not in (f"127.0.0.1:{self.port}", f"localhost:{self.port}"):
            raise HttpError(403, "This chat only answers on its own address.")
        # The page and its fonts are the same static files for everyone and hold no data. The page keeps the token in
        # the tab and sends it only as a header, so no address it opens or links to ever carries it.
        if req.method == "GET" and (req.path == "/" or req.path in FONTS):
            return
        given = req.headers.get("x-token") or ""
        if not hmac.compare_digest(given.encode(), self.token.encode()):
            raise HttpError(403, "Open the chat from the link the council chat command printed.")

    def chat_id(self, value) -> str:
        if not isinstance(value, str) or not valid(value) or not (self.chats.dir / f"{value}.json").is_file():
            raise HttpError(404, "There's no such chat; it may have been forgotten.")
        return value

    def run_dir(self, value) -> Path:
        d = self.runs / value if isinstance(value, str) and valid(value) and value != "chats" else None
        if d is None or not (d / "run.json").is_file():
            raise HttpError(404, "There's no such panel.")
        return d

    @contextlib.asynccontextmanager
    async def llm(self) -> AsyncIterator[Server]:
        """A client made after ensure() and closed after use, since llm.Server pins the server it first met."""
        await self.model.ensure()
        async with self.model.using(), self.make_server(self.model.url) as server:
            self.model.touch()
            yield server

    async def page(self, req: Request, writer) -> None:
        await send(writer, 200, PAGE.read_bytes() if PAGE.is_file() else PLACEHOLDER, "text/html; charset=utf-8")

    async def font(self, req: Request, writer) -> None:
        await send(writer, 200, FONTS[req.path].read_bytes(), "font/woff2")

    async def chat(self, req: Request, writer) -> None:
        cid = self.chat_id(req.query["id"]) if "id" in req.query else self.chats.latest()
        entries = self.chats.load(cid) if cid else []
        await send_json(writer, 200, {"id": cid, "entries": entries, "panel": self.panel,
                                      "max_file": self.max_file,
                                      "estimates": self.estimates()})

    def estimates(self) -> dict[str, int]:
        """Each mode's expected time, read once per finished panel: the page polls this route while a panel runs."""
        if self._estimates is None:
            self._estimates = {k: estimate(self.runs, k) for k in MODES}
        return self._estimates

    async def chat_list(self, req: Request, writer) -> None:
        await send_json(writer, 200, {"chats": self.chats.summaries()})

    async def model_state(self, req: Request, writer) -> None:
        await send_json(writer, 200, {"ready": await self.model.ready(), "estimate_s": self.model.load_s})

    async def run_info(self, req: Request, writer) -> None:
        """A panel's title, mode, seats and the owner's marks, for the page; marks never reach a prompt."""
        run_dir = self.run_dir(req.query.get("run"))
        meta = read_json(run_dir / "run.json")
        await send_json(writer, 200, {
            "id": run_dir.name, "title": meta.get("title", ""), "size": viewer.panel_mode(meta),
            "context": meta.get("context"),
            "seats": [{"id": s["id"], "name": shown_name(s["id"], s["name"])} for s in meta["seats"]],
            "marks": {pid: m["mark"] for pid, m in self.marks_of(run_dir, meta).items() if m.get("mark")}})

    @staticmethod
    def marks_of(run_dir: Path, meta: dict) -> dict[str, dict]:
        """The owner's marks as the page shows them: a Sweep's one per entry, under its first point."""
        if viewer.panel_mode(meta) != "sweep":
            return marks.read(run_dir)
        return marks.by_entry(marks.kept(run_dir), viewer.sweep_groups(viewer.load(run_dir)))

    async def useful(self, req: Request, writer) -> None:
        """Each marked run's Useful counts on lone and shared points, for the page only; no prompt sees them."""
        # Off the loop: a first page open reads every marked run's map, and a running panel mustn't wait on it.
        await send_json(writer, 200, {"runs": await asyncio.to_thread(marks.useful_by_run, self.runs)})

    async def report(self, req: Request, writer) -> None:
        """The run's report rendered now, so it carries marks made in the chat since it was written."""
        run_dir = self.run_dir(req.query.get("run"))
        if self.panel == run_dir.name or not (run_dir / "angle-map.json").is_file():
            raise HttpError(404, "This panel has no report yet.")
        await send(writer, 200, viewer.render(run_dir).encode(), "text/html; charset=utf-8")

    async def new_chat(self, req: Request, writer) -> None:
        await send_json(writer, 200, {"id": self.chats.new()})

    async def size(self, req: Request, writer) -> None:
        """The mode the chat's latest piece gets, why, and the size Perspectives would take for it."""
        entries = self.chats.load(self.chat_id((await req.json()).get("chat")))
        at = shared_at(entries)
        if at is None:
            await send_json(writer, 200, {"size": None, "why": "Nothing has been shared in this chat yet."})
            return
        await send_json(writer, 200, self.pick(entries, at))

    @staticmethod
    def pick(entries: list[dict], at: int) -> dict:
        """The default mode for the message at, from the Want on its latest line and what it shares."""
        piece = piece_of(entries[at])
        ctx = latest_context(entries, at)
        mode, why = mode_of(piece, preflight.want(ctx) if ctx else "")
        return {"size": mode, "why": why, "perspectives": perspectives_size(piece)}

    async def post_panel(self, req: Request, writer) -> None:
        data = await req.json()
        size, about, again = data.get("size"), data.get("about"), data.get("again")
        # A page open from before the modes still asks for the full panel, which is Perspectives.
        size = "perspectives" if size == "full" else size
        if size is not None and size not in MODES:
            raise HttpError(400, "A panel is a sweep, perspectives or quick.")
        if about is not None and (type(about) is not int or about < 0):
            raise HttpError(400, "That message isn't in this chat.")
        cid = self.chat_id(data.get("chat"))
        if again is not None:
            about, size = self.again(cid, again)
        run = await self.convene(cid, size, about, since=again)
        await send_json(writer, 200, {"run": run, "about": self.about_of(cid, run)})

    def about_of(self, cid: str, run: str) -> int | None:
        """The message a panel in this chat reviewed, which the page needs to offer Panel again."""
        return next((e.get("about") for e in reversed(self.chats.load(cid))
                     if e.get("type") == "panel" and e.get("run") == run), None)

    def again(self, cid: str, run: object) -> tuple[int, str | None]:
        """The message and mode an earlier panel in this chat reviewed, so Panel again repeats it."""
        entry = next((e for e in self.chats.load(cid) if e.get("type") == "panel" and e.get("run") == run), None)
        if entry is None:
            raise HttpError(400, "That panel isn't in this chat.")
        if type(entry.get("about")) is not int:
            raise HttpError(400, "This panel was run before Panel again existed; send the message again to panel it.")
        try:
            mode = viewer.panel_mode(read_json(self.run_dir(run) / "run.json"))
        except (OSError, ValueError):
            mode = None
        return entry["about"], mode if mode in MODES else None

    async def convene(self, cid: str, size: str | None = None, about: int | None = None,
                      since: str | None = None) -> str:
        """Starts a panel on the owner's message at about, else the latest, and returns its run id."""
        if self.panel is not None:
            raise HttpError(409, "A panel is already running; it has to finish before another starts.")
        entries = self.chats.load(cid)
        at, piece = self.piece(cid, entries, about)
        ctx = latest_context(entries, at)
        if ctx is None:
            # A panel never runs on an unread guess: "panel this" and old offers get the line filled first.
            try:
                ctx = await self.fill(cid, at)
            except (InputError, NotLoading, httpx.HTTPError, ServerError, CallError):
                # The panel's own read reports these in its block, where the owner is looking.
                ctx = None
            if self.panel is not None:
                raise HttpError(409, "A panel is already running; it has to finish before another starts.")
        pinned = ctx and {"line": preflight.seat_line(ctx), "want": preflight.want(ctx), "title": preflight.title(ctx),
                          "parts": preflight.parts(ctx)}
        self.panel = "starting"
        feed, made = Feed(), asyncio.get_running_loop().create_future()
        mode = size or mode_of(piece, preflight.want(ctx) if ctx else "")[0]
        self.panel_task = asyncio.create_task(self._panel(*piece, mode, feed, made, since, pinned))
        run_dir = await made
        if run_dir is None:
            raise HttpError(503, next((e["message"] for e in reversed(feed.events) if e["type"] == "error"),
                                      "The panel couldn't start."))
        try:
            self.chats.append(cid, {"type": "panel", "run": run_dir.name, "about": at, "at": now()})
        except ChatGone:
            raise HttpError(404, FORGOTTEN) from None
        return run_dir.name

    def piece(self, cid: str, entries: list[dict], about: int | None) -> tuple[int, tuple[str, bool]]:
        """The message a panel or a fill reads, at about or the latest, with a dropped file's checked path."""
        if about is not None and (about >= len(entries) or entries[about].get("role") != "owner"):
            raise HttpError(400, "That message isn't in this chat.")
        at = shared_at(entries, about)
        if at is None:
            raise HttpError(400, "There's nothing in this chat to panel yet.")
        piece = piece_of(entries[at])
        if not piece[1] and not (isinstance(piece[0], str) and URL.fullmatch(piece[0])):
            # The panel reads the path that was checked, not the string, so nothing can change between the two.
            checked = self.dropped(cid, piece[0])
            if checked is None:
                raise HttpError(400, "That file wasn't dropped into this chat, so the panel won't read it; "
                                     "drop it in again.")
            piece = (str(checked), False)
        return at, piece

    async def fill(self, cid: str, at: int) -> dict:
        """The line for one message; a second ask while it's being read waits for the same read."""
        task = self.filling.get((cid, at))
        if task is None:
            task = asyncio.create_task(self._fill(cid, at))
            self.filling[(cid, at)] = task
            task.add_done_callback(lambda _: self.filling.pop((cid, at), None))
        return await asyncio.shield(task)

    async def _fill(self, cid: str, at: int) -> dict:
        """One call to the chat model fills the slots; the owner's remembered answers fill what it can't."""
        entries = self.chats.load(cid)
        if (done := latest_context(entries, at)) is not None:
            return done
        at, (text, typed) = self.piece(cid, entries, at)
        key = key_for(text, typed, cid)
        source = "your message" if typed else key if key != f"chat-{cid}" else Path(text).name
        lines = [e["text"] for i, e in enumerate(entries)
                 if i != at and e.get("role") == "owner" and not e.get("file") and isinstance(e.get("text"), str)
                 and not e["text"].lstrip().startswith("@")][-10:]
        async with self.slots:
            async with self.llm() as server:
                await server.connect()
                work = await read_work(server, text, typed)
                # The owner's own words, not the evidence notes a digest puts above them, which aren't theirs.
                words = visible(text) if typed else re.split(TEXT_MARK, work.text, maxsplit=1)[-1]
                model = await preflight.ask_model(server, words, lines)
        ctx = preflight.merge(model, words, lines, source, self.projects.read(key))
        entry = {"type": "context", "about": at, "key": key, **ctx, "at": now()}
        try:
            self.chats.append(cid, entry)
        except ChatGone:
            raise HttpError(404, FORGOTTEN) from None
        return entry

    def shown(self, cid: str, entry: dict) -> dict:
        entries = self.chats.load(cid)
        pick = self.pick(entries, entry["about"]) if entry["about"] < len(entries) else {}
        return {"about": entry["about"], "parts": preflight.parts(entry), "questions": preflight.questions(entry),
                "want": preflight.want(entry), **pick}

    async def preflight(self, req: Request, writer) -> None:
        data = await req.json()
        cid, about = self.chat_id(data.get("chat")), data.get("about")
        if about is not None and (type(about) is not int or about < 0):
            raise HttpError(400, "That message isn't in this chat.")
        entries = self.chats.load(cid)
        at, _ = self.piece(cid, entries, about)
        entry = latest_context(entries, at)
        if entry is None and self.panel is not None:
            # The panel holds the model for minutes; the page asks again when it ends.
            raise HttpError(409, "The line is read once the panel finishes.")
        if entry is None:
            try:
                entry = await self.fill(cid, at)
            except (InputError, NotLoading, httpx.HTTPError, ServerError, CallError) as e:
                msg = (str(e) if isinstance(e, (InputError, NotLoading))
                       else sentence("The context couldn't be read", short(e)))
                raise HttpError(503, msg) from None
        await send_json(writer, 200, self.shown(cid, entry))

    async def correct(self, req: Request, writer) -> None:
        """The owner sets, answers, guesses or forgets one slot; their own values are kept for the project."""
        data = await req.json()
        cid, about, slot = self.chat_id(data.get("chat")), data.get("about"), data.get("slot")
        action, value = data.get("action", "set"), data.get("value", "")
        if slot not in preflight.SLOTS or action not in ("set", "guess", "forget") or not isinstance(value, str):
            raise HttpError(400, "That isn't a part of the line.")
        if type(about) is not int:
            raise HttpError(400, "That message isn't in this chat.")
        entry = latest_context(self.chats.load(cid), about)
        if entry is None:
            raise HttpError(400, "This message has no line yet.")
        old = entry["slots"].get(slot, {})
        if action == "guess":
            # Taking the guess answers the question, so it's remembered like any answer and not asked again.
            action, value = "set", old.get("guess") or old.get("value", "")
            if not value:
                await send_json(writer, 200, self.shown(cid, entry))
                return
        ctx = preflight.set_slot(entry, slot, value if action == "set" else "")
        if action == "set" and value.strip():
            kept = ctx["slots"][slot]["value"]
            work_said = old.get("value", "") if old.get("basis") == "conflict" else ""
            over = work_said if work_said and not preflight.same(work_said, kept) else ""
            self.projects.remember(entry["key"], slot, kept, over)
        else:
            self.projects.forget(entry["key"], slot)
        new = {**ctx, "at": now()}
        try:
            self.chats.append(cid, new)
        except ChatGone:
            raise HttpError(404, FORGOTTEN) from None
        await send_json(writer, 200, self.shown(cid, new))

    def dropped(self, cid: str, path: object) -> Path | None:
        """The file a drop into this chat saved at path, else None, so a chat file edited by hand can't point elsewhere."""
        if not isinstance(path, str):
            return None
        folder = (self.chats.dir / f"{cid}.files").resolve()
        try:
            target = Path(path).resolve()
        except (OSError, ValueError):
            return None
        return target if target.parent == folder and target.is_file() else None

    async def _panel(self, text: str, typed: bool, size: str, feed: Feed, made: asyncio.Future,
                     since: str | None = None, pinned: dict | None = None) -> None:
        def started(run_dir: Path) -> None:
            # Set here, not after the await in convene: a panel that ends at once must not stay marked running.
            self.feeds[run_dir.name] = feed
            self.panel = run_dir.name
            made.set_result(run_dir)

        try:
            async with self.slots:
                try:
                    async with self.llm() as server:
                        await run_panel(server, text, size, feed.add, self.runs, typed=typed, started=started,
                                        since=since, pinned=pinned)
                except NotLoading as e:
                    await feed.add({"type": "error", "message": str(e)})
        except Exception as e:  # noqa: BLE001 - run_panel reports its own failures; this is a bug's last stop
            traceback.print_exc()
            await feed.add({"type": "error", "message": sentence("The panel stopped", short(e))})
        finally:
            self.panel = None
            self._estimates = None
            if not made.done():
                made.set_result(None)
            await feed.finish()

    def feed(self, rid: str | None) -> Feed | None:
        """A run's events: from memory, else rebuilt from its folder, as after a restart."""
        if rid in self.feeds or not rid:
            return self.feeds.get(rid) if rid else None
        try:
            run_dir = self.run_dir(rid)
        except HttpError:
            return None
        feed = Feed()
        feed.events, finished = replay(run_dir)
        feed.done = True
        # An unfinished run may still be written by another process, so only a finished one is kept.
        if finished:
            self.feeds[rid] = feed
        return feed

    async def events(self, req: Request, writer) -> None:
        feed = self.feed(req.query.get("run", ""))
        if feed is None:
            raise HttpError(404, "There's no such panel.")
        sse = Sse(writer, self.ping_s)
        await sse.start()
        try:
            async for event in feed.follow():
                if not await sse.send(event):
                    return
        finally:
            sse.stop()

    def latest_panel(self, entries: list[dict]) -> str | None:
        return next((e["run"] for e in reversed(entries) if e.get("type") == "panel"), None)

    def context(self, entries: list[dict]) -> dict | None:
        """The chat's latest panel for the chat model, built from its seat and map events only."""
        rid = self.latest_panel(entries)
        feed = self.feed(rid)
        if feed is None:
            return None
        seats = [{"seat": e["seat"], "name": e["name"],
                  "points": [{"id": p["id"], "text": p["text"], "quote": p["quote"]} for p in e["points"]]}
                 for e in feed.events if e["type"] == "seat"]
        maps = [sections(e["view"]) for e in feed.events if e["type"] == "map"]
        if not seats and not maps:
            return None
        try:
            meta = read_json(self.runs / rid / "run.json")
        except (OSError, ValueError):
            meta = {}
        sweep = viewer.panel_mode(meta) == "sweep"
        if sweep:
            # Each point once, with its count and its first call's quote: no call is listed, so none can be named.
            quote_of = {p["id"]: p["quote"] for s in seats for p in s["points"] if p["quote"]}
            seats = []
            maps = [[{**sec, "lines": [quoted(ln, quote_of) for ln in sec["lines"]]} for sec in m] for m in maps]
        return {"title": meta.get("title", ""), "seats": seats, "map": {"sections": maps[-1] if maps else []},
                **({"sweep": True} if sweep else {})}

    async def streamed(self, req: Request, writer, body: Callable[[Sse], object]) -> None:
        sse = Sse(writer, self.ping_s)
        await sse.start()
        try:
            await self._guarded(sse, body)
            await sse.send({"type": "end"})
        finally:
            sse.stop()

    @staticmethod
    async def _guarded(sse: Sse, body: Callable[[Sse], object]) -> None:
        try:
            await body(sse)
        except ChatGone:
            await sse.send({"type": "error", "message": FORGOTTEN})
        except NotLoading as e:
            await sse.send({"type": "error", "message": str(e)})
        except (httpx.HTTPError, ServerError, CallError) as e:
            await sse.send({"type": "error", "message": sentence("The model stopped answering", short(e))})
        except Exception as e:  # noqa: BLE001 - the page gets one plain line, never a hung stream
            traceback.print_exc()
            await sse.send({"type": "error", "message": sentence("Something went wrong in the chat", short(e))})

    async def wait_for_panel(self, sse: Sse) -> None:
        if self.panel is not None:
            await sse.send(WAIT)

    async def say(self, req: Request, writer) -> None:
        data = await req.json()
        cid, text = self.chat_id(data.get("chat")), data.get("text")
        if not isinstance(text, str) or not text.strip():
            raise HttpError(400, "There's nothing to send.")
        await self.streamed(req, writer, lambda sse: self._say(cid, text, sse))

    async def _say(self, cid: str, text: str, sse: Sse) -> None:
        about = self.chats.append(cid, {"role": "owner", "text": text, "at": now()})
        if text.strip().lower() == PANEL_THIS:
            try:
                run = await self.convene(cid)
                await sse.send({"type": "panel", "run": run, "about": self.about_of(cid, run)})
            except HttpError as e:
                await sse.send({"type": "error", "message": e.message})
            return
        if text.lstrip().startswith("@"):
            await self._ask(cid, self.latest_panel(self.chats.load(cid)), text.strip(), sse)
            return
        await self.wait_for_panel(sse)
        async with self.slots:
            entries = self.chats.load(cid)
            panel = self.context(entries)
            messages = [{"role": "system", "content": system_prompt(panel)}, *history(entries)]
            reply, offered = "", False
            async with self.llm() as server:
                async for event in stream_events(server, messages, panel=panel is not None):
                    reply += event.get("text", "") if event["type"] == "token" else ""
                    if event["type"] == "offer":
                        offered, event = True, {**event, "about": about}
                    await sse.send(event)
        self.chats.append(cid, {"role": "model", "text": reply, "at": now(),
                                **({"offer": True, "about": about} if offered else {})})

    async def plain(self, cid: str, sse: Sse, text: str) -> None:
        """A reply from the chat itself, with no model call."""
        await sse.send({"type": "token", "text": text})
        self.chats.append(cid, {"role": "model", "text": text, "at": now()})

    async def ask(self, req: Request, writer) -> None:
        data = await req.json()
        cid, text = self.chat_id(data.get("chat")), data.get("text")
        rid = self.run_dir(data.get("run")).name
        if not isinstance(text, str) or not text.strip():
            raise HttpError(400, "There's nothing to ask.")

        async def body(sse: Sse) -> None:
            self.chats.append(cid, {"role": "owner", "text": text, "at": now()})
            await self._ask(cid, rid, text.strip(), sse)
        await self.streamed(req, writer, body)

    async def _ask(self, cid: str, rid: str | None, text: str, sse: Sse) -> None:
        if rid is None:
            await self.plain(cid, sse, "There's no panel in this chat yet, so there's no seat to ask.")
            return
        run_dir = self.runs / rid
        meta = read_json(run_dir / "run.json")
        if viewer.panel_mode(meta) == "sweep":
            await self.plain(cid, sse, NO_CALLS)
            return
        seats = {s["id"]: s["name"] for s in meta["seats"]}
        hit = parse_at(text, seats)
        if hit is None:
            await self.plain(cid, sse, "Ask one of this panel's seats with @name and your question: "
                                       f"{', '.join(seats.values())}.")
            return
        sid, question = hit
        await self.wait_for_panel(sse)
        async with self.slots:
            label = next((lab for lab, s in meta["labels"].items() if s == sid), None)
            try:
                points = seat_points(run_dir, sid, label) if label else []
            except (KeyError, OSError, ValueError):
                points = []
            if not points:
                await self.plain(cid, sse, f"{seats[sid]} has no points in this panel, so it can't answer a follow-up.")
                return
            await sse.send({"type": "from", "seat": sid, "name": seats[sid]})
            answer = ""
            try:
                async with self.llm() as server:
                    async for chunk in ask_seat(server, run_dir, sid, question):
                        answer += chunk
                        await sse.send({"type": "token", "text": chunk})
            except (NotLoading, httpx.HTTPError, ServerError, CallError) as e:
                # Saved with the question, so a reload shows the failed follow-up where the live page did.
                msg = str(e) if isinstance(e, NotLoading) else sentence("The model stopped answering", short(e))
                self.chats.append(cid, {"role": "seat", "seat": sid, "name": seats[sid], "run": rid, "text": answer,
                                        "error": msg, "at": now()})
                await sse.send({"type": "error", "message": msg})
                return
        self.chats.append(cid, {"role": "seat", "seat": sid, "name": seats[sid], "run": rid, "text": answer,
                                "at": now()})

    async def mark(self, req: Request, writer) -> None:
        data = await req.json()
        run_dir = self.run_dir(data.get("run"))
        pid, mark = data.get("id"), data.get("mark")
        if mark is not None and mark not in marks.MARKS:
            raise HttpError(400, f"A mark is one of {', '.join(marks.MARKS)}, or null to clear it.")
        meta = read_json(run_dir / "run.json")
        ids = set()
        for label, sid in meta["labels"].items():
            if (run_dir / "round1" / f"{sid}.json").exists():
                ids.update(p["id"] for p in seat_points(run_dir, sid, label))
        if pid not in ids:
            raise HttpError(404, "That point isn't in this panel.")
        try:
            marks.merge(run_dir, {"run": meta["id"], "marks": {pid: {
                "mark": mark, "at": datetime.now(UTC).isoformat()}}}, ids)
        except marks.MarksError as e:
            raise HttpError(400, sentence("The mark wasn't saved", str(e))) from None
        if self.panel != run_dir.name and (run_dir / "report.html").exists():
            # The report page shows the marks it was written with.
            try:
                viewer.write(run_dir)
            except Exception:  # noqa: BLE001 - the mark is saved; a stale page is the lesser problem
                traceback.print_exc()
        await send_json(writer, 200, {"run": run_dir.name, "id": pid, "mark": mark})

    async def file(self, req: Request, writer) -> None:
        cid = self.chat_id(req.query.get("chat"))
        if "content-length" not in req.headers:
            raise HttpError(411, "Send the file with a Content-Length.")
        if req.length == 0:
            raise HttpError(400, "That file is empty.")
        body = await req.body(self.max_file, f"That file is too big to add; the limit is "
                                             f"{self.max_file / 1024 / 1024:g} MB.")
        folder = self.chats.dir / f"{cid}.files"
        folder.mkdir(exist_ok=True)
        name = safe_name(req.query.get("name") or "file")
        dest, n = folder / name, 1
        while dest.exists():
            n += 1
            dest = folder / f"{Path(name).stem}-{n}{Path(name).suffix}"
        dest.write_bytes(body)
        try:
            self.chats.append(cid, {"role": "owner", "file": str(dest), "text": dest.name, "at": now()})
        except ChatGone:
            dest.unlink(missing_ok=True)
            with contextlib.suppress(OSError):
                folder.rmdir()
            raise HttpError(404, FORGOTTEN) from None
        await send_json(writer, 200, {"file": str(dest), "name": dest.name})


async def serve(port: int, open_browser: bool, url: str, *, runs: Path | None = None,
                stop: asyncio.Event | None = None, app: App | None = None) -> int:
    app = app or App(runs or RUNS, ModelServer(url))
    try:
        await app.start(port)
    except OSError as e:
        print(f"The chat couldn't use port {port}: {e.strerror or e}.", file=sys.stderr)
        return 1
    link = f"http://127.0.0.1:{app.port}/?t={app.token}"
    print(f"Council chat: {link}", flush=True)
    if open_browser:
        webbrowser.open(link)
    stop = stop or asyncio.Event()
    # A kill or a closed terminal ends the chat like Ctrl-C does, so a model server it started is stopped too.
    loop, caught = asyncio.get_running_loop(), {}
    for sig in (signal.SIGTERM, signal.SIGHUP):
        with contextlib.suppress(ValueError, RuntimeError, NotImplementedError):
            before = signal.getsignal(sig)
            loop.add_signal_handler(sig, stop.set)
            caught[sig] = before
    idle = asyncio.create_task(app.idle())
    try:
        await stop.wait()
    finally:
        idle.cancel()
        for sig, before in caught.items():
            loop.remove_signal_handler(sig)
            signal.signal(sig, before)
        await app.close()
    return 0
