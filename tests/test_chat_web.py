import asyncio
import contextlib
import json
import re
import sys

import httpx
import pytest

from council.chat import app as chat_app
from council.chat import web
from council.chat.lifecycle import ModelServer, NotLoading
from council.chat.preflight import SLOTS
from council.llm import Server

from .fake_server import Backend, FakeModel, FakeServer, grouped_map, sse  # noqa: F401
from .test_chat_lifecycle import FAKE, free_port

DRAFT = "A plan to open a small bakery.\n\n" + "We bake bread at dawn and sell it by nine. " * 12
REFUSAL = "The model needs 20.0 GB and 9.1 GB is free, so it isn't loading."


@contextlib.asynccontextmanager
async def running(tmp_path, backend=None, model=None, **kw):
    backend = backend or Backend()
    model = model or FakeModel()
    transport = httpx.MockTransport(backend.handler)
    app = web.App(tmp_path / "runs", model, make_server=lambda url: Server(url, transport=transport),
                  token="tok", **kw)
    await app.start(0)
    client = httpx.AsyncClient(base_url=f"http://127.0.0.1:{app.port}", headers={"X-Token": "tok"}, timeout=30)
    try:
        yield app, client, backend, model
    finally:
        await client.aclose()
        await app.close()


async def stream(client, method, path, **kw) -> list[dict]:
    out = []
    async with client.stream(method, path, **kw) as r:
        assert r.status_code == 200, await r.aread()
        async for line in r.aiter_lines():
            if line.startswith("data: "):
                out.append(json.loads(line[6:]))
    return out


def new_chat(app, *texts: str) -> str:
    cid = app.chats.new()
    for t in texts:
        app.chats.append(cid, {"role": "owner", "text": t, "at": "2026-12-14T10:00:00+00:00"})
    return cid


def types(events):
    return [e["type"] for e in events]


async def until_done(client, run) -> list[dict]:
    return await asyncio.wait_for(stream(client, "GET", "/api/events", params={"run": run}), 30)


def go(coro):
    return asyncio.run(asyncio.wait_for(coro, 60))


def test_every_data_route_needs_the_token(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, _, _):
            bare = httpx.AsyncClient(base_url=f"http://127.0.0.1:{app.port}")
            for method, path in [("POST", "/api/say"), ("POST", "/api/panel"), ("GET", "/api/events"),
                                 ("POST", "/api/ask"), ("POST", "/api/mark"), ("GET", "/api/chat"),
                                 ("POST", "/api/size"), ("POST", "/api/file"), ("GET", "/api/model"),
                                 ("GET", "/api/run"), ("GET", "/report"), ("GET", "/api/chats")]:
                assert (await bare.request(method, path)).status_code == 403, path
                assert (await bare.request(method, path, headers={"X-Token": "nope"})).status_code == 403, path
                # The token only counts as a header, so a copied address never carries a working one.
                assert (await bare.request(method, path, params={"t": "tok"})).status_code == 403, path
            assert (await bare.get("/", params={"t": "tok"})).status_code == 200
            assert (await client.get("/")).headers["content-type"].startswith("text/html")
            await bare.aclose()
    go(body())


def test_a_foreign_host_header_is_refused(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, _, _):
            assert (await client.get("/", headers={"Host": f"evil.example:{app.port}"})).status_code == 403
            assert (await client.get("/", headers={"Host": "127.0.0.1:1"})).status_code == 403
            assert (await client.get("/", headers={"Host": f"localhost:{app.port}"})).status_code == 200
            r = await client.get("/")
            assert not any(h.lower().startswith("access-control") for h in r.headers)
    go(body())


def test_it_listens_on_loopback_only(tmp_path):
    async def body():
        async with running(tmp_path) as (app, _, _, _):
            assert {s.getsockname()[0] for s in app.server.sockets} == {"127.0.0.1"}
    go(body())


def test_with_no_want_short_text_is_quick_long_text_perspectives_and_a_link_a_sweep(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, _, _):
            words = " ".join(["word"] * 120)
            cid = new_chat(app, words)
            r = (await client.post("/api/size", json={"chat": cid})).json()
            assert r == {"size": "quick", "why": "Short typed text gets the quick panel.", "perspectives": "quick"}
            app.chats.append(cid, {"role": "owner", "text": "https://example.com/post", "at": "x"})
            r = (await client.post("/api/size", json={"chat": cid})).json()
            assert r == {"size": "sweep", "why": "Links and files get Sweep.", "perspectives": "perspectives"}
            # "panel this" and @-follow-ups are not shared pieces: the link stays the latest one.
            app.chats.append(cid, {"role": "owner", "text": "Panel this", "at": "x"})
            app.chats.append(cid, {"role": "owner", "text": "@skeptic why?", "at": "x"})
            assert (await client.post("/api/size", json={"chat": cid})).json()["size"] == "sweep"
            long = new_chat(app, " ".join(["word"] * 400))
            assert (await client.post("/api/size", json={"chat": long})).json()["size"] == "perspectives"
            empty = new_chat(app)
            assert (await client.post("/api/size", json={"chat": empty})).json()["size"] is None
    go(body())


def test_a_say_streams_tokens_then_end_and_is_saved(tmp_path):
    async def body():
        backend = Backend(reply=["Nice ", "idea.", "\n[[panel]]"])
        async with running(tmp_path, backend) as (app, client, _, model):
            cid = new_chat(app)
            events = await stream(client, "POST", "/api/say", json={"chat": cid, "text": "I want to open a bakery"})
            assert types(events) == ["token", "token", "offer", "end"]
            assert "".join(e["text"] for e in events if e["type"] == "token") == "Nice idea."
            entries = app.chats.load(cid)
            assert [(e["role"], e["text"]) for e in entries] == [("owner", "I want to open a bakery"),
                                                                ("model", "Nice idea.")]
            assert entries[1]["offer"] is True
            (call,) = backend.streams
            assert call["messages"][0]["role"] == "system" and "Never recommend" in call["messages"][0]["content"]
            assert call["messages"][-1] == {"role": "user", "content": "I want to open a bakery"}
            assert model.ensured == 1 and model.touched >= 1
    go(body())


def test_panel_this_in_say_starts_a_panel(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, backend, _):
            cid = new_chat(app, DRAFT)
            events = await stream(client, "POST", "/api/say", json={"chat": cid, "text": "  Panel this "})
            assert types(events) == ["panel", "end"]
            run = events[0]["run"]
            done = await until_done(client, run)
            assert done[-1]["type"] == "done"
            assert len([e for e in done if e["type"] == "seat"]) == 5
            meta = json.loads((app.runs / run / "run.json").read_text())
            assert meta["chat_panel"] == "quick" and meta["source"] == "text"
            assert {"type": "panel", "run": run, "about": 0} == {k: v for k, v in app.chats.load(cid)[-1].items() if k != "at"}
            assert backend.streams == []
    go(body())


def test_the_panel_button_runs_in_the_mode_the_owner_chose(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, _, _):
            cid = new_chat(app, DRAFT)
            assert (await client.post("/api/panel", json={"chat": cid, "size": "huge"})).status_code == 400
            # "full" is what a page from before the modes sends for the full panel.
            r = (await client.post("/api/panel", json={"chat": cid, "size": "full"})).json()
            done = await until_done(client, r["run"])
            assert done[-1]["type"] == "done"
            assert json.loads((app.runs / r["run"] / "run.json").read_text())["chat_panel"] == "perspectives"
            assert (await client.post("/api/panel", json={"chat": new_chat(app)})).status_code == 400
    go(body())


def test_a_reloaded_page_replays_landed_seats_then_continues(tmp_path):
    async def body():
        backend = Backend(hold_after=2)
        async with running(tmp_path, backend) as (app, client, _, _):
            cid = new_chat(app, DRAFT)
            run = (await client.post("/api/panel", json={"chat": cid})).json()["run"]
            await asyncio.wait_for(backend.held.wait(), 10)
            first = []
            async with client.stream("GET", "/api/events", params={"run": run}) as r:
                async for line in r.aiter_lines():
                    if line.startswith("data: "):
                        first.append(json.loads(line[6:]))
                        if len([e for e in first if e["type"] == "seat"]) == 2:
                            break
            # The page went away mid-panel; a fresh one gets what landed, then the rest live.
            reload = asyncio.create_task(until_done(client, run))
            await asyncio.sleep(0.2)
            assert not reload.done()
            backend.gate.set()
            again = await reload
            assert again[: len(first)] == first
            assert [e for e in again if e["type"] == "seat"][:2] == [e for e in first if e["type"] == "seat"]
            assert len([e for e in again if e["type"] == "seat"]) == 5
            assert types(again)[-2:] == ["map", "done"]
            assert json.loads((app.runs / run / "run.json").read_text())["status"] == "done"
    go(body())


def test_a_say_during_a_panel_waits_for_it(tmp_path):
    async def body():
        backend = Backend(hold_after=2)
        async with running(tmp_path, backend) as (app, client, _, _):
            cid = new_chat(app, DRAFT)
            run = (await client.post("/api/panel", json={"chat": cid})).json()["run"]
            await asyncio.wait_for(backend.held.wait(), 10)
            ask = {"chat": cid, "text": "what should I do?"}
            say = asyncio.create_task(stream(client, "POST", "/api/say", json=ask))
            await asyncio.sleep(0.3)
            assert not say.done() and backend.streams == []
            backend.gate.set()
            events = await say
            assert events[0] == {"type": "wait", "text": "Waiting for the panel to finish."}
            assert types(events)[-1] == "end" and "error" not in types(events)
            # The chat's call came after every panel call, and it saw the finished panel.
            assert backend.order[-1] == "chat" and backend.order.count("chat") == 1
            system = backend.streams[0]["messages"][0]["content"]
            assert "Panel on: A plan to open a small bakery." in system and "Map:" in system
            names = {e["name"] for e in (await until_done(client, run)) if e["type"] == "seat"}
            assert all(n in system for n in names)
    go(body())


def test_a_second_panel_while_one_runs_is_refused(tmp_path):
    async def body():
        backend = Backend(hold_after=0)
        async with running(tmp_path, backend) as (app, client, _, _):
            cid = new_chat(app, DRAFT)
            run = (await client.post("/api/panel", json={"chat": cid})).json()["run"]
            r = await client.post("/api/panel", json={"chat": cid})
            assert r.status_code == 409 and "already running" in r.json()["error"]
            events = await stream(client, "POST", "/api/say", json={"chat": cid, "text": "panel this"})
            assert types(events) == ["error", "end"]
            backend.gate.set()
            await until_done(client, run)
            assert (await client.post("/api/panel", json={"chat": cid})).status_code == 200
    go(body())


def test_a_mark_lands_in_marks_json(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, _, _):
            cid = new_chat(app, DRAFT)
            run = (await client.post("/api/panel", json={"chat": cid})).json()["run"]
            done = await until_done(client, run)
            pid = next(e for e in done if e["type"] == "seat")["points"][0]["id"]
            r = await client.post("/api/mark", json={"run": run, "id": pid, "mark": "useful"})
            assert r.status_code == 200
            marks = json.loads((app.runs / run / "marks.json").read_text())
            assert marks["run"] == run and marks["marks"][pid]["mark"] == "useful"
            # The report page shows the marks it was written with, so it is written again.
            assert f'"{pid}": {{"mark": "useful"' in (app.runs / run / "report.html").read_text()
            await client.post("/api/mark", json={"run": run, "id": pid, "mark": None})
            assert json.loads((app.runs / run / "marks.json").read_text())["marks"][pid]["mark"] is None
            assert (await client.post("/api/mark", json={"run": run, "id": pid, "mark": "great"})).status_code == 400
            assert (await client.post("/api/mark", json={"run": run, "id": "Z-9", "mark": "wrong"})).status_code == 404
            assert (await client.post("/api/mark", json={"run": "../x", "id": pid, "mark": "wrong"})).status_code == 404
    go(body())


def test_at_a_seat_with_no_panel_yet_is_a_plain_reply(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, backend, model):
            cid = new_chat(app)
            events = await stream(client, "POST", "/api/say", json={"chat": cid, "text": "@skeptic is this wise?"})
            assert types(events) == ["token", "end"] and "no panel" in events[0]["text"]
            assert backend.streams == [] and model.ensured == 0
            assert app.chats.load(cid)[-1]["role"] == "model"
    go(body())


def test_at_a_seat_not_on_the_quick_panel_lists_who_sat(tmp_path):
    async def body():
        async with running(tmp_path, Backend(reply=["Because ", "dawn."])) as (app, client, backend, _):
            cid = new_chat(app, DRAFT)
            run = (await client.post("/api/panel", json={"chat": cid})).json()["run"]
            await until_done(client, run)
            events = await stream(client, "POST", "/api/say", json={"chat": cid, "text": "@taste is it pretty?"})
            assert types(events) == ["token", "end"]
            meta = json.loads((app.runs / run / "run.json").read_text())
            assert len(meta["seats"]) == 5 and all(s["name"] in events[0]["text"] for s in meta["seats"])
            assert backend.streams == []

            events = await stream(client, "POST", "/api/ask",
                                  json={"chat": cid, "run": run, "text": "@skeptic why bake at dawn?"})
            assert events[0]["type"] == "from" and events[0]["seat"] == "skeptic"
            assert "".join(e["text"] for e in events if e["type"] == "token") == "Because dawn."
            assert types(events)[-1] == "end"
            last = app.chats.load(cid)[-1]
            assert last["role"] == "seat" and last["seat"] == "skeptic" and last["text"] == "Because dawn."
            asked = app.chats.load(cid)[-2]
            assert asked["role"] == "owner" and asked["text"] == "@skeptic why bake at dawn?"
            assert (app.runs / run / "followups.jsonl").exists()
            # Through /api/say as well: an @ to a seat that sat goes to that seat.
            again = {"chat": cid, "text": "@Technical Skeptic and then?"}
            events = await stream(client, "POST", "/api/say", json=again)
            assert events[0]["type"] == "from" and len(backend.streams) == 2
    go(body())


def test_a_model_that_wont_load_is_one_plain_error(tmp_path):
    async def body():
        async with running(tmp_path, model=FakeModel(fail=REFUSAL)) as (app, client, backend, _):
            cid = new_chat(app, DRAFT)
            events = await stream(client, "POST", "/api/say", json={"chat": cid, "text": "hello"})
            assert events == [{"type": "error", "message": REFUSAL}, {"type": "end"}]
            r = await client.post("/api/panel", json={"chat": cid})
            assert r.json() == {"error": REFUSAL} and "run" not in r.json()
            # The failed panel doesn't block the next one.
            assert app.panel is None
    go(body())


def test_a_port_held_by_another_program_is_an_error_and_never_stopped(tmp_path):
    async def answer(reader, writer):
        await reader.readuntil(b"\r\n\r\n")
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: close\r\n\r\n{}")
        await writer.drain()
        writer.close()

    async def body():
        port = free_port()
        other = await asyncio.start_server(answer, "127.0.0.1", port)
        model = ModelServer(f"http://127.0.0.1:{port}", ["/nonexistent/serve.sh"])
        async with running(tmp_path, model=model) as (app, client, _, _):
            cid = new_chat(app)
            events = await asyncio.wait_for(
                stream(client, "POST", "/api/say", json={"chat": cid, "text": "hello"}), 15)
            assert types(events) == ["error", "end"] and f"Port {port} is in use" in events[0]["message"]
        assert other.is_serving() and not model.started_by_us
        async with httpx.AsyncClient() as c:
            assert (await c.get(f"http://127.0.0.1:{port}/health")).status_code == 200
        other.close()
    go(body())


def test_a_serve_script_that_exits_is_an_error(tmp_path):
    async def body():
        script = tmp_path / "fake_serve.py"
        script.write_text(FAKE)
        (tmp_path / "fake_serve.py.mode").write_text("die")
        model = ModelServer(f"http://127.0.0.1:{free_port()}", [sys.executable, str(script)],
                            room=lambda *a: None, poll_s=0.05)
        async with running(tmp_path, model=model) as (app, client, _, _):
            events = await asyncio.wait_for(
                stream(client, "POST", "/api/say", json={"chat": new_chat(app), "text": "hello"}), 15)
            assert types(events) == ["error", "end"]
            assert "stopped while starting: error: model file is corrupt" in events[0]["message"]
    go(body())


def test_a_forgotten_chat_gets_an_error_and_is_not_recreated(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, backend, _):
            cid = new_chat(app)
            path = app.chats.dir / f"{cid}.json"
            path.unlink()
            r = await client.post("/api/say", json={"chat": cid, "text": "hello"})
            assert r.status_code == 404 and "forgotten" in r.json()["error"]
            # Forgotten between the check and the save: the stream says so and the chat stays gone.
            real = app.chats.append

            def gone(chat_id, entry):
                path.unlink(missing_ok=True)
                return real(chat_id, entry)
            path.write_text(json.dumps({"id": cid, "created": "x", "entries": []}))
            app.chats.append = gone
            events = await stream(client, "POST", "/api/say", json={"chat": cid, "text": "hello"})
            assert types(events) == ["error", "end"] and "forgotten" in events[0]["message"]
            assert not path.exists() and backend.streams == []
    go(body())


def test_a_dropped_file_is_saved_and_becomes_the_shared_piece(tmp_path):
    async def body():
        async with running(tmp_path, max_file=1000) as (app, client, _, _):
            cid = new_chat(app, "short typed thing")
            r = await client.post("/api/file", params={"chat": cid, "name": "../../notes/draft.md"},
                                  content=b"# Draft\n\nSome words.")
            assert r.status_code == 200
            saved = app.chats.dir / f"{cid}.files" / "draft.md"
            assert saved.read_bytes() == b"# Draft\n\nSome words." and r.json()["file"] == str(saved)
            last = app.chats.load(cid)[-1]
            assert last["role"] == "owner" and last["file"] == str(saved) and last["text"] == "draft.md"
            assert (await client.post("/api/size", json={"chat": cid})).json()["size"] == "sweep"
            again = await client.post("/api/file", params={"chat": cid, "name": "draft.md"}, content=b"two")
            assert again.json()["name"] == "draft-2.md" and saved.read_bytes() == b"# Draft\n\nSome words."
            assert app.chats.load(cid)[-1]["text"] == "draft-2.md"

            big = await client.post("/api/file", params={"chat": cid, "name": "big.bin"}, content=b"x" * 1001)
            assert big.status_code == 413 and "too big" in big.json()["error"]
            assert not (app.chats.dir / f"{cid}.files" / "big.bin").exists()

            gone = new_chat(app)
            (app.chats.dir / f"{gone}.json").unlink()
            r = await client.post("/api/file", params={"chat": gone, "name": "a.txt"}, content=b"a")
            assert r.status_code == 404 and not (app.chats.dir / f"{gone}.files").exists()
    go(body())


def test_the_file_cap_is_25_mb():
    assert web.MAX_FILE == 25 * 1024 * 1024


def test_chats_are_listed_made_and_read(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, _, _):
            # With no panel run yet, the page's offer times come from the measured defaults.
            assert (await client.get("/api/chat")).json() == {"id": None, "entries": [], "panel": None,
                                                               "max_file": web.MAX_FILE,
                                                               "estimates": {"perspectives": 356, "quick": 113,
                                                                             "sweep": 250}}
            cid = (await client.post("/api/chat")).json()["id"]
            app.chats.append(cid, {"role": "owner", "text": "hi", "at": "x"})
            got = (await client.get("/api/chat", params={"id": cid})).json()
            assert got["id"] == cid and got["entries"][0]["text"] == "hi"
            assert (await client.get("/api/chat")).json()["id"] == cid
            assert (await client.get("/api/chat", params={"id": "nope"})).status_code == 404
            assert (await client.get("/api/events", params={"run": "nope"})).status_code == 404
    go(body())


def test_the_idle_task_asks_the_model_server_to_stop(tmp_path):
    async def body():
        async with running(tmp_path) as (app, _, _, model):
            task = asyncio.create_task(app.idle(0.01))
            await asyncio.sleep(0.1)
            task.cancel()
            assert model.idle_checks >= 2
    go(body())


@pytest.mark.parametrize("open_browser", [True, False])
def test_main_prints_the_link_opens_it_and_closes_the_model(tmp_path, monkeypatch, capsys, open_browser):
    opened, models = [], []

    class Made(FakeModel):
        def __init__(self, url, *a, **k):
            super().__init__()
            self.url = url
            models.append(self)

    monkeypatch.setattr(web, "ModelServer", Made)
    monkeypatch.setattr(web, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(web.webbrowser, "open", lambda url: opened.append(url))

    async def body():
        stop = asyncio.Event()
        task = asyncio.create_task(web.serve(0, open_browser, "http://localhost:8080", stop=stop))
        out = ""
        for _ in range(200):
            out += capsys.readouterr().out
            if "?t=" in out:
                break
            await asyncio.sleep(0.02)
        stop.set()
        return await task, out

    code, out = go(body())
    assert code == 0 and len(out.strip().splitlines()) == 1
    assert "http://127.0.0.1:" in out and "/?t=" in out
    assert models and models[0].closed and models[0].url == "http://localhost:8080"
    if open_browser:
        (url,) = opened
        assert url.startswith("http://127.0.0.1:") and "/?t=" in url
    else:
        assert opened == []


def test_app_main_runs_the_server(monkeypatch):
    seen = []

    async def serve(port, open_browser, url, **kw):
        seen.append((port, open_browser, url))
        return 0
    monkeypatch.setattr(web, "serve", serve)
    assert chat_app.main(9999, False, "http://x:1") == 0
    assert seen == [(9999, False, "http://x:1")]


def test_app_main_hands_the_runs_folder_to_the_server(monkeypatch, tmp_path):
    seen = []

    async def serve(port, open_browser, url, **kw):
        seen.append(kw.get("runs"))
        return 0
    monkeypatch.setattr(web, "serve", serve)
    assert chat_app.main(9999, False, "http://x:1", runs=tmp_path) == 0
    assert seen == [tmp_path]


async def started_link(capsys) -> str:
    out = ""
    for _ in range(250):
        out += capsys.readouterr().out
        if "?t=" in out:
            return out.split("Council chat: ")[1].split()[0]
        await asyncio.sleep(0.02)
    raise AssertionError("the chat never printed its link")


def test_serve_keeps_runs_and_chats_in_the_folder_given(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(web, "ModelServer", lambda url: FakeModel())
    monkeypatch.setattr(web, "RUNS", tmp_path / "default")

    async def body():
        stop = asyncio.Event()
        task = asyncio.create_task(web.serve(0, False, "http://x:1", stop=stop, runs=tmp_path / "main-runs"))
        link = await started_link(capsys)
        token = link.split("?t=")[1]
        async with httpx.AsyncClient(headers={"X-Token": token}) as c:
            cid = (await c.post(link.split("?")[0] + "api/chat")).json()["id"]
        stop.set()
        assert await task == 0
        return cid

    cid = go(body())
    assert (tmp_path / "main-runs" / "chats" / f"{cid}.json").is_file()
    assert not (tmp_path / "default").exists()


@pytest.mark.parametrize("sig", ["SIGTERM", "SIGHUP"])
def test_a_term_or_hangup_stops_the_chat_and_its_model_server(tmp_path, monkeypatch, capsys, sig):
    import os
    import signal
    models = []

    def made(url):
        models.append(FakeModel())
        return models[-1]
    monkeypatch.setattr(web, "ModelServer", made)
    before = signal.getsignal(getattr(signal, sig))

    async def body():
        task = asyncio.create_task(web.serve(0, False, "http://x:1", runs=tmp_path))
        await started_link(capsys)
        os.kill(os.getpid(), getattr(signal, sig))
        return await asyncio.wait_for(task, 10)

    assert go(body()) == 0
    assert models[0].closed
    assert signal.getsignal(getattr(signal, sig)) == before


async def raw(port: int, head: str, body: bytes = b"") -> bytes:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(head.encode() + body)
    with contextlib.suppress(ConnectionError):
        await writer.drain()
    data = await asyncio.wait_for(reader.read(), 10)
    writer.close()
    return data


def test_an_oversize_file_gets_a_413_not_a_reset(tmp_path):
    async def body():
        async with running(tmp_path, max_file=1000) as (app, client, _, _):
            cid = new_chat(app)
            r = await client.post("/api/file", params={"chat": cid, "name": "big.bin"}, content=b"x" * (8 << 20))
            assert r.status_code == 413 and "too big" in r.json()["error"]
            assert not (app.chats.dir / f"{cid}.files").exists()
    go(body())


def test_a_file_needs_a_length_and_some_bytes(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, _, _):
            cid = new_chat(app)
            head = (f"POST /api/file?chat={cid}&name=a.txt HTTP/1.1\r\nHost: 127.0.0.1:{app.port}\r\n"
                    "X-Token: tok\r\nConnection: close\r\n\r\n")
            assert (await raw(app.port, head)).startswith(b"HTTP/1.1 411")
            r = await client.post("/api/file", params={"chat": cid, "name": "a.txt"}, content=b"")
            assert r.status_code == 400 and not (app.chats.dir / f"{cid}.files").exists()
    go(body())


def test_a_client_that_stalls_is_dropped(tmp_path, monkeypatch):
    from council.chat import wire
    monkeypatch.setattr(wire, "READ_TIMEOUT_S", 0.2)

    async def body():
        async with running(tmp_path) as (app, _, _, _):
            head = (f"POST /api/size HTTP/1.1\r\nHost: 127.0.0.1:{app.port}\r\nX-Token: tok\r\n"
                    "Content-Length: 50\r\n\r\n")
            assert (await raw(app.port, head, b"{")).startswith(b"HTTP/1.1 408")
            assert (await raw(app.port, "GET / HTTP/1.1\r\n")).startswith(b"HTTP/1.1 408")
    go(body())


def test_a_stuck_page_counts_as_gone(monkeypatch):
    from council.chat import wire
    monkeypatch.setattr(wire, "DRAIN_TIMEOUT_S", 0.05)

    class Stuck:
        def is_closing(self):
            return False

        def write(self, data):
            pass

        async def drain(self):
            await asyncio.sleep(10)

    async def body():
        s = wire.Sse(Stuck())
        assert await s.send({"type": "token"}) is False and s.open is False
    go(body())


def test_panel_this_reviews_the_latest_message_and_convene_the_one_it_offered_on(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, _, _):
            cid = new_chat(app, DRAFT, "or a cafe instead?")
            events = await stream(client, "POST", "/api/say", json={"chat": cid, "text": "panel this"})
            (run,) = [e["run"] for e in events if e["type"] == "panel"]
            await until_done(client, run)
            assert "cafe" in json.loads((app.runs / run / "run.json").read_text())["title"]
            run = (await client.post("/api/panel", json={"chat": cid, "about": 0})).json()["run"]
            await until_done(client, run)
            assert "bakery" in json.loads((app.runs / run / "run.json").read_text())["title"]
            for bad in (-1, 99, True, "0"):
                r = await client.post("/api/panel", json={"chat": cid, "about": bad})
                assert r.status_code == 400
            reply = app.chats.append(cid, {"role": "model", "text": "ok", "at": "x"})
            r = await client.post("/api/panel", json={"chat": cid, "about": reply})
            assert r.status_code == 400
    go(body())


def test_an_offer_names_the_message_it_answers(tmp_path):
    async def body():
        backend = Backend(reply=["Nice.", "\n[[panel]]"])
        async with running(tmp_path, backend) as (app, client, _, _):
            cid = new_chat(app, "an older idea")
            events = await stream(client, "POST", "/api/say", json={"chat": cid, "text": "I want to open a bakery"})
            (offer,) = [e for e in events if e["type"] == "offer"]
            assert offer["about"] == 1
            assert app.chats.load(cid)[2]["about"] == 1
    go(body())


def test_a_restarted_server_replays_a_finished_panel_from_its_folder(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, _, _):
            cid = new_chat(app, DRAFT)
            run = (await client.post("/api/panel", json={"chat": cid})).json()["run"]
            before = await until_done(client, run)
        backend = Backend(reply=["Sure."])
        async with running(tmp_path, backend) as (fresh, client, _, _):
            after = await until_done(client, run)
            def seats(events):
                return sorted(({k: e[k] for k in ("seat", "name", "points")} for e in events if e["type"] == "seat"),
                              key=lambda e: e["seat"])
            assert seats(after) == seats(before) and len(seats(after)) == 5
            (m1,) = [e for e in before if e["type"] == "map"]
            (m2,) = [e for e in after if e["type"] == "map"]
            assert m2["view"] == m1["view"] and after[-1]["type"] == "done"
            await stream(client, "POST", "/api/say", json={"chat": cid, "text": "what should I do?"})
            system = backend.streams[0]["messages"][0]["content"]
            assert "Panel on: A plan to open a small bakery." in system and "Map:" in system
    go(body())


def test_a_panel_that_never_finished_replays_its_seats_and_says_so(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, _, _):
            cid = new_chat(app, DRAFT)
            run = (await client.post("/api/panel", json={"chat": cid})).json()["run"]
            await until_done(client, run)
        (tmp_path / "runs" / run / "angle-map.json").unlink()
        async with running(tmp_path) as (fresh, client, _, _):
            after = await until_done(client, run)
            assert types(after) == ["seat"] * 5 + ["error"] and "didn't finish" in after[-1]["message"]
    go(body())


def test_at_a_seat_with_no_points_is_a_plain_reply(tmp_path, monkeypatch):
    async def body():
        async with running(tmp_path) as (app, client, backend, _):
            cid = new_chat(app, DRAFT)
            run = (await client.post("/api/panel", json={"chat": cid})).json()["run"]
            await until_done(client, run)
            monkeypatch.setattr(web, "seat_points", lambda *a: [])
            events = await stream(client, "POST", "/api/say", json={"chat": cid, "text": "@skeptic why?"})
            assert types(events) == ["token", "end"] and "no points" in events[0]["text"]
            assert backend.streams == []
    go(body())


class ErrorBackend(Backend):
    """llama-server refusing the chat call, as it does when a request outgrows the context."""

    def __init__(self, status=400, mid_stream=False):
        super().__init__()
        self.status, self.mid_stream = status, mid_stream

    async def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        if request.url.path == "/v1/chat/completions" and body.get("stream"):
            err = {"error": {"code": self.status, "message": "the request exceeds the available context size"}}
            if self.mid_stream:
                return httpx.Response(200, content=f"data: {json.dumps(err)}\n\n".encode(),
                                      headers={"content-type": "text/event-stream"})
            return httpx.Response(self.status, json=err)
        return await super().handler(request)


@pytest.mark.parametrize("mid_stream", [False, True])
def test_a_llama_server_error_shows_its_sentence_and_saves_no_reply(tmp_path, mid_stream):
    async def body():
        async with running(tmp_path, ErrorBackend(mid_stream=mid_stream)) as (app, client, _, _):
            cid = new_chat(app)
            events = await stream(client, "POST", "/api/say", json={"chat": cid, "text": "hello"})
            assert types(events) == ["error", "end"]
            assert "the request exceeds the available context size" in events[0]["message"]
            assert [e["role"] for e in app.chats.load(cid)] == ["owner"]
    go(body())


def test_the_verdict_note_needs_a_panel_in_context(tmp_path):
    async def body():
        backend = Backend(reply=["I recommend ", "option B."])
        async with running(tmp_path, backend) as (app, client, _, _):
            cid = new_chat(app)
            events = await stream(client, "POST", "/api/say", json={"chat": cid, "text": "hi"})
            assert "note" not in types(events)
            app.chats.append(cid, {"role": "owner", "text": DRAFT, "at": "x"})
            run = (await client.post("/api/panel", json={"chat": cid})).json()["run"]
            await until_done(client, run)
            events = await stream(client, "POST", "/api/say", json={"chat": cid, "text": "so?"})
            assert events[-2] == {"type": "note", "text": "This reply leans toward a verdict."}
    go(body())


def test_a_pasted_20k_word_draft_is_cut_in_the_chat_history(tmp_path):
    from council.chat.entries import CUT_NOTE, HISTORY_CHARS, TEXT_CHARS

    async def body():
        backend = Backend()
        async with running(tmp_path, backend) as (app, client, _, _):
            cid = new_chat(app)
            draft = "We bake bread at dawn and sell it by nine. " * 2000
            assert len(draft.split()) >= 20000
            await stream(client, "POST", "/api/say", json={"chat": cid, "text": draft})
            events = await stream(client, "POST", "/api/say", json={"chat": cid, "text": "what do you think?"})
            assert types(events)[-1] == "end" and "error" not in types(events)
            turns = backend.streams[-1]["messages"][1:]
            assert sum(len(m["content"]) for m in turns) <= HISTORY_CHARS
            pasted = next(m["content"] for m in turns if m["role"] == "user")
            assert pasted.endswith(CUT_NOTE) and len(pasted) < TEXT_CHARS + len(CUT_NOTE) + 2
            assert turns[-1] == {"role": "user", "content": "what do you think?"}
            assert app.chats.load(cid)[0]["text"] == draft
    go(body())


def test_a_cut_draft_is_announced_live_and_in_the_replay(tmp_path):
    async def body():
        long = "A plan to open a small bakery.\n\n" + "We bake bread at dawn and sell it by nine.\n" * 1500
        async with running(tmp_path) as (app, client, _, _):
            cid = new_chat(app, long)
            run = (await client.post("/api/panel", json={"chat": cid})).json()["run"]
            live = await until_done(client, run)
            notes = [e for e in live if e["type"] == "note"]
            pct = json.loads((app.runs / run / "run.json").read_text())["input"]["cut_pct"]
            assert pct > 0
            assert [n["text"] for n in notes] == [f"The work was cut to fit: about {pct}% of it isn't shown to the seats."]
            assert types(live).index("note") < types(live).index("seat")
        async with running(tmp_path) as (_, client, _, _):
            replayed = await until_done(client, run)
            assert [e for e in replayed if e["type"] == "note"] == [{"type": "note", "text": notes[0]["text"]}]
        async with running(tmp_path / "short") as (app, client, _, _):
            run = (await client.post("/api/panel", json={"chat": new_chat(app, DRAFT)})).json()["run"]
            assert "note" not in types(await until_done(client, run))
    go(body())


def test_an_idle_stream_pings_and_a_failed_ping_marks_the_reader_gone():
    from council.chat import wire

    class Writer:
        def __init__(self):
            self.data, self.drains = [], 0

        def is_closing(self):
            return False

        def write(self, data):
            self.data.append(data)

        async def drain(self):
            self.drains += 1
            if self.drains > 2:
                raise ConnectionResetError("gone")

    async def body():
        w = Writer()
        s = wire.Sse(w, ping_s=0.05)
        await s.start()
        try:
            for _ in range(100):
                if not s.open:
                    break
                await asyncio.sleep(0.02)
            assert s.open is False
            assert w.data[1:] == [b": ping\n\n", b": ping\n\n"]
            assert await s.send({"type": "token"}) is False
        finally:
            s.stop()
    go(body())


async def raw_lines(client, method, path, until: str, **kw) -> list[str]:
    seen = []
    async with client.stream(method, path, **kw) as r:
        async for line in r.aiter_lines():
            seen.append(line)
            if line == until:
                return seen
    return seen


def test_streams_waiting_on_a_panel_are_kept_alive(tmp_path):
    async def body():
        backend = Backend(hold_after=2)
        async with running(tmp_path, backend, ping_s=0.1) as (app, client, _, _):
            cid = new_chat(app, DRAFT)
            run = (await client.post("/api/panel", json={"chat": cid})).json()["run"]
            await asyncio.wait_for(backend.held.wait(), 10)
            events = raw_lines(client, "GET", "/api/events", ": ping", params={"run": run})
            say = raw_lines(client, "POST", "/api/say", ": ping", json={"chat": cid, "text": "and now?"})
            got = await asyncio.wait_for(asyncio.gather(events, say), 10)
            assert all(lines[-1] == ": ping" for lines in got)
            backend.gate.set()
            assert (await until_done(client, run))[-1]["type"] == "done"
    go(body())


def test_a_panel_reads_only_files_dropped_into_its_chat(tmp_path):
    async def body():
        secret = tmp_path / "secret.txt"
        secret.write_text("the secret words")
        async with running(tmp_path) as (app, client, _, _):
            cid = new_chat(app, str(secret))
            run = (await client.post("/api/panel", json={"chat": cid})).json()["run"]
            await until_done(client, run)
            read = (app.runs / run / "input.md").read_text()
            assert str(secret) in read and "the secret words" not in read

            other = new_chat(app)
            await client.post("/api/file", params={"chat": other, "name": "a.md"}, content=b"other chat")
            forged = new_chat(app)
            (app.chats.dir / f"{forged}.files").mkdir()
            link = app.chats.dir / f"{forged}.files" / "link.md"
            link.symlink_to(secret)
            # Even another chat's drop, or a link inside this chat's own drop folder, is refused.
            for elsewhere in (str(secret), str(app.chats.dir / f"{other}.files" / "a.md"), str(link), 123, ["x"]):
                app.chats.append(forged, {"role": "owner", "file": elsewhere, "text": "a.md", "at": "x"})
                r = await client.post("/api/panel", json={"chat": forged})
                assert r.status_code == 400 and "dropped into this chat" in r.json()["error"], elsewhere

            dropped = await client.post("/api/file", params={"chat": cid, "name": "plan.md"},
                                        content=b"# Plan\n\nWords.")
            run = (await client.post("/api/panel", json={"chat": cid})).json()["run"]
            await until_done(client, run)
            assert "Words." in (app.runs / run / "input.md").read_text() and dropped.status_code == 200
    go(body())


def test_the_chat_list_comes_from_the_store(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, _, _):
            cid = new_chat(app, "A plan")
            new_chat(app)
            r = (await client.get("/api/chats")).json()
            assert [c["id"] for c in r["chats"]] == [cid] and r["chats"][0]["title"] == "A plan"
    go(body())


def test_panel_again_repeats_the_message_and_size_and_compares_with_the_first(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, _, _):
            cid = new_chat(app, DRAFT)
            first = (await client.post("/api/panel", json={"chat": cid, "size": "quick"})).json()["run"]
            await until_done(client, first)
            app.chats.append(cid, {"role": "owner", "text": "something else entirely", "at": "x"})
            entry = next(e for e in app.chats.load(cid) if e.get("type") == "panel")
            assert entry["about"] == 0
            again = (await client.post("/api/panel", json={"chat": cid, "again": first})).json()["run"]
            await until_done(client, again)
            meta = json.loads((app.runs / again / "run.json").read_text())
            assert meta["since"] == first and meta["chat_panel"] == "quick"
            assert DRAFT.splitlines()[0] in (app.runs / again / "input.md").read_text()
            assert json.loads((app.runs / first / "run.json").read_text())["since"] is None

            r = await client.post("/api/panel", json={"chat": new_chat(app, DRAFT), "again": first})
            assert r.status_code == 400 and "isn't in this chat" in r.json()["error"]
            old = new_chat(app, DRAFT)
            app.chats.append(old, {"type": "panel", "run": first, "at": "x"})
            r = await client.post("/api/panel", json={"chat": old, "again": first})
            assert r.status_code == 400 and "before Panel again" in r.json()["error"]
    go(body())


def test_a_follow_up_that_fails_is_saved_with_its_error(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, backend, _):
            cid = new_chat(app, DRAFT)
            run = (await client.post("/api/panel", json={"chat": cid, "size": "quick"})).json()["run"]
            await until_done(client, run)
            seat = json.loads((app.runs / run / "run.json").read_text())["seats"][0]
            backend.fail_stream = True
            events = await stream(client, "POST", "/api/ask",
                                  json={"chat": cid, "run": run, "text": f"@{seat['name']} why?"})
            assert types(events)[0] == "from" and "error" in types(events)
            saved = app.chats.load(cid)[-1]
            assert saved["role"] == "seat" and saved["run"] == run and saved["error"]
    go(body())


def grouped() -> Backend:
    backend = Backend(reply=["Here is the map.", "\n[[panel]]"])
    backend.fake.answer = grouped_map
    return backend


def test_a_sweep_runs_end_to_end_names_no_call_and_takes_no_follow_ups(tmp_path):
    async def body():
        async with running(tmp_path, grouped()) as (app, client, backend, _):
            cid = new_chat(app, DRAFT)
            run = (await client.post("/api/panel", json={"chat": cid, "size": "sweep"})).json()["run"]
            done = await until_done(client, run)
            meta = json.loads((app.runs / run / "run.json").read_text())
            assert meta["chat_panel"] == "sweep" and meta["leads"]["on"] is False
            seats = [e for e in done if e["type"] == "seat"]
            assert len(seats) == 11 and {e["name"] for e in seats} == {""}
            v = next(e for e in done if e["type"] == "map")["view"]
            assert v["mode"] == "sweep" and [e["calls"] for e in v["raised"]] == [4, 2]
            info = (await client.get("/api/run", params={"run": run})).json()
            assert info["size"] == "sweep" and {s["name"] for s in info["seats"]} == {""}

            for ask in (stream(client, "POST", "/api/ask", json={"chat": cid, "run": run, "text": "@Reviewer 1 why?"}),
                        stream(client, "POST", "/api/say", json={"chat": cid, "text": "@Call 1 why?"})):
                events = await ask
                assert types(events) == ["token", "end"] and events[0]["text"] == web.NO_CALLS
            last = app.chats.load(cid)[-1]
            assert (last["role"], last["text"]) == ("model", web.NO_CALLS)

            await stream(client, "POST", "/api/say", json={"chat": cid, "text": "What came up most?"})
            prompt = backend.streams[-1]["messages"][0]["content"]
            # Each point once with its count and quote: no call is listed, so the chat model has none to name.
            assert "This panel was a Sweep" in prompt and "how many calls raised a point" in prompt
            assert "Reviewer" not in prompt and "Call " not in prompt and "Raised once" in prompt
            assert '- Opening hours miss the commute. (4 calls) ("quote text") [' in prompt
            assert "- Unsold bread has no plan. (1 call)" in prompt

            again = (await client.post("/api/panel", json={"chat": cid, "again": run})).json()["run"]
            await until_done(client, again)
            assert json.loads((app.runs / again / "run.json").read_text())["chat_panel"] == "sweep"
    go(body())


def test_a_sweep_point_is_marked_under_its_first_id_and_counts_by_how_many_calls_raised_it(tmp_path):
    async def body():
        async with running(tmp_path, grouped()) as (app, client, _, _):
            sweep = (await client.post("/api/panel", json={"chat": new_chat(app, DRAFT), "size": "sweep"})).json()
            v = next(e for e in await until_done(client, sweep["run"]) if e["type"] == "map")["view"]
            several, once = v["raised"][0]["ids"][0], v["lone"][0]["ids"][0]
            # A mark the report put on another of the entry's points is the entry's, until a later one replaces it.
            other = v["raised"][0]["ids"][1]
            assert (await client.post("/api/mark", json={"run": sweep["run"], "id": other, "mark": "wrong"})).is_success
            info = (await client.get("/api/run", params={"run": sweep["run"]})).json()
            assert info["marks"] == {several: "wrong"}
            for pid, mark in ((several, "useful"), (once, "wrong")):
                r = await client.post("/api/mark", json={"run": sweep["run"], "id": pid, "mark": mark})
                assert r.status_code == 200
            info = (await client.get("/api/run", params={"run": sweep["run"]})).json()
            assert info["marks"] == {several: "useful", once: "wrong"}
            quick = (await client.post("/api/panel", json={"chat": new_chat(app, DRAFT), "size": "quick"})).json()
            q = next(e for e in await until_done(client, quick["run"]) if e["type"] == "map")["view"]
            await client.post("/api/mark", json={"run": quick["run"], "id": q["lone"][0]["ids"][0], "mark": "useful"})
            assert (await client.get("/api/useful")).json()["runs"] == {
                sweep["run"]: {"lone": [0, 1], "shared": [1, 1], "mode": "sweep"},
                quick["run"]: {"lone": [1, 1], "shared": [0, 0], "mode": "perspectives"}}
    go(body())


def context(app, cid, at, want):
    slots = {name: {"value": "", "basis": "unknown"} for name in SLOTS} | {"want": {"value": want, "basis": "you"}}
    app.chats.append(cid, {"type": "context", "about": at, "key": f"chat-{cid}", "at": "x", "kind": "other",
                           "own": False, "slots": slots})


def test_the_want_on_the_latest_line_picks_the_mode_and_a_change_picks_again(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, _, _):
            async def mode(cid):
                return (await client.post("/api/size", json={"chat": cid})).json()

            cid = new_chat(app, DRAFT)
            assert (await mode(cid))["size"] == "quick"
            context(app, cid, 0, "a stress test")
            assert await mode(cid) == {"size": "sweep", "why": "A stress test gets Sweep.", "perspectives": "quick"}
            context(app, cid, 0, "deciding")
            assert (await mode(cid))["size"] == "quick"
            context(app, cid, 0, "critique")
            r = (await client.post("/api/panel", json={"chat": cid})).json()
            await until_done(client, r["run"])
            assert json.loads((app.runs / r["run"] / "run.json").read_text())["chat_panel"] == "sweep"

            link = new_chat(app, "https://example.com/readme")
            assert (await mode(link))["size"] == "sweep"
            context(app, link, 0, "encouragement")
            assert await mode(link) == {"size": "perspectives", "why": "Encouragement gets Perspectives.",
                                        "perspectives": "perspectives"}

            # The line's own routes carry the pick, so the offer refills as the owner changes Want.
            fresh = new_chat(app, DRAFT)
            first = (await client.post("/api/context", json={"chat": fresh})).json()
            assert first["size"] == "quick" and first["why"]
            r = (await client.post("/api/context/set", json={"chat": fresh, "about": 0, "slot": "want",
                                                              "value": "a stress test"})).json()
            assert (r["size"], r["why"]) == ("sweep", "A stress test gets Sweep.")
            r = (await client.post("/api/context/set", json={"chat": fresh, "about": 0, "slot": "want",
                                                              "value": "exploring the idea"})).json()
            assert r["size"] == "quick"
    go(body())


def test_the_chat_model_reads_a_sweep_with_no_call_named(tmp_path):
    from .fake_server import named_map

    async def body():
        backend = Backend(reply=["Here is the map.", "\n[[panel]]"])
        backend.fake.answer = named_map
        async with running(tmp_path, backend) as (app, client, backend, _):
            cid = new_chat(app, DRAFT)
            run = (await client.post("/api/panel", json={"chat": cid, "size": "sweep"})).json()["run"]
            await until_done(client, run)
            await stream(client, "POST", "/api/say", json={"chat": cid, "text": "What came up most?"})
            prompt = backend.streams[-1]["messages"][0]["content"]
            assert "As a call, opening hours miss the commute" in prompt
            # A quote is the work's words and stays as written; the rest names no call.
            assert '("Reviewer 3 said so")' in prompt
            assert not re.search(r"Reviewer|plain-\d|\([A-Z]{1,2}-point", prompt.replace("Reviewer 3 said so", ""))
    go(body())
