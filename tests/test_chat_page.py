import re
from html.parser import HTMLParser
from pathlib import Path

import httpx

from council import marks
from council.chat import web
from council.chat.lifecycle import LOAD_S

from .test_chat_lifecycle import make  # noqa: F401 - the fixture
from .test_chat_web import DRAFT, go, new_chat, running, stream, until_done

PAGE = web.PAGE.read_text()
SITE_FONTS = Path(__file__).resolve().parents[1] / "docs" / "assets" / "fonts"


class Tags(HTMLParser):
    def __init__(self):
        super().__init__()
        self.tags: list[tuple[str, dict]] = []

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


def tags() -> list[tuple[str, dict]]:
    p = Tags()
    p.feed(PAGE)
    return p.tags


def script() -> str:
    return "".join(re.findall(r"<script>(.*?)</script>", PAGE, re.S))


def test_the_button_is_labelled_from_api_size():
    js = script()
    assert '"/api/size"' in js
    assert re.search(r'quick:\s*"Quick panel"', js) and re.search(r'perspectives:\s*"Perspectives"', js)
    assert re.search(r'sweep:\s*"Sweep"', js) and "Full panel" not in js
    # The word limit lives in the server; the page never counts words. Font weights aren't word counts.
    js = re.sub(r"const FONTS = .*?;\n", "", js, flags=re.S)
    assert not re.search(r"\b300\b|QUICK_WORDS|\.split\(/\\s\+/\)\.length", js)


def test_no_external_urls():
    assert not re.search(r"https?:|//[a-z0-9.-]+\.[a-z]{2,}/|@import", PAGE, re.I)
    for tag, attrs in tags():
        for key in ("src", "href", "action"):
            value = attrs.get(key)
            assert value is None or value.startswith(("#", "/")) or value == "data:,", (tag, key, value)


def test_mark_buttons_carry_the_marks_keys():
    buttons = [a for tag, a in tags() if tag == "button" and "data-mark" in a]
    assert [b["data-mark"] for b in buttons] == list(marks.MARKS)
    labels = re.findall(r'<button[^>]*data-mark="[^"]+"[^>]*>([^<]+)</button>', PAGE)
    assert labels == list(marks.MARKS.values())


def test_the_quick_panel_is_never_called_eval_tested():
    assert not re.search(r"eval", PAGE, re.I)


def test_the_page_uses_only_the_sites_fonts():
    served = re.findall(r'"/fonts/([a-z]+\.woff2)"', PAGE)
    assert sorted(served) == sorted(p.name for p in SITE_FONTS.glob("*.woff2"))
    families = {f.strip().strip('"') for decl in re.findall(r"font-family:([^;}]+)", PAGE) for f in decl.split(",")}
    named = set(re.findall(r'\["(\w+)", "/fonts/', PAGE))
    assert named == {"Fraunces", "Newsreader", "Urbanist"}
    generic = {"Georgia", "serif", "system-ui", "sans-serif", "inherit"}
    assert families - generic - named - {f"var(--{v})" for v in ("serif", "display", "ui")} == set()


def test_the_server_serves_the_page_and_only_the_site_font_files(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, _, _):
            r = await client.get("/")
            assert r.status_code == 200 and r.text == PAGE
            for f in SITE_FONTS.glob("*.woff2"):
                r = await client.get(f"/fonts/{f.name}")
                assert r.status_code == 200, f.name
                assert r.content == f.read_bytes()
                assert r.headers["content-type"] == "font/woff2"
            for path in ("/fonts/fraunces-OFL.txt", "/fonts/../web.py", "/fonts/", "/fonts/other.woff2"):
                assert (await client.get(path)).status_code == 404, path
            bare = httpx.AsyncClient(base_url=f"http://127.0.0.1:{app.port}")
            # Fonts are public files, so the page loads them without the token in their address.
            assert (await bare.get("/fonts/fraunces.woff2")).status_code == 200
            await bare.aclose()
    go(body())


def test_chat_tells_the_page_the_file_cap(tmp_path):
    async def body():
        async with running(tmp_path, max_file=1234) as (app, client, _, _):
            assert (await client.get("/api/chat")).json()["max_file"] == 1234
    go(body())


def test_model_route_says_whether_it_is_ready_and_how_long_a_load_takes(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, _, model):
            model.is_ready = False
            assert (await client.get("/api/model")).json() == {"ready": False, "estimate_s": model.load_s}
            model.is_ready = True
            assert (await client.get("/api/model")).json()["ready"] is True
            assert model.ensured == 0
    go(body())


def test_a_load_is_timed_for_the_next_estimate(make):  # noqa: F811
    async def body():
        srv = make()
        assert srv.load_s == LOAD_S
        assert await srv.ready() is False
        await srv.ensure()
        assert await srv.ready() is True
        assert 0 <= srv.load_s < LOAD_S
        await srv.close()
    go(body())


def test_run_route_gives_title_size_seats_and_marks(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, _, _):
            cid = new_chat(app, DRAFT)
            run = (await client.post("/api/panel", json={"chat": cid})).json()["run"]
            done = await until_done(client, run)
            pid = next(e for e in done if e["type"] == "seat")["points"][0]["id"]
            await client.post("/api/mark", json={"run": run, "id": pid, "mark": "knew"})
            r = (await client.get("/api/run", params={"run": run})).json()
            assert r["id"] == run and r["title"] == "A plan to open a small bakery."
            assert r["size"] == "quick" and len(r["seats"]) == 5
            assert {"id", "name"} <= set(r["seats"][0])
            assert r["marks"] == {pid: "knew"}
            await client.post("/api/mark", json={"run": run, "id": pid, "mark": None})
            assert (await client.get("/api/run", params={"run": run})).json()["marks"] == {}
            assert (await client.get("/api/run", params={"run": "../x"})).status_code == 404
    go(body())


def test_useful_route_counts_each_marked_run_and_no_prompt_sees_them(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, backend, _):
            first = (await client.post("/api/panel", json={"chat": new_chat(app, DRAFT)})).json()["run"]
            view = next(e for e in await until_done(client, first) if e["type"] == "map")["view"]
            lone, shared = view["lone"][0]["ids"][0], view["raised"][0]["ids"][0]
            cid = new_chat(app, DRAFT)
            second = (await client.post("/api/panel", json={"chat": cid})).json()["run"]
            await until_done(client, second)
            assert (await client.get("/api/useful")).json() == {"runs": {}}
            await stream(client, "POST", "/api/say", json={"chat": cid, "text": "hello"})

            for run in (first, second):
                for pid, mark in ((lone, "useful"), (shared, "wrong")):
                    await client.post("/api/mark", json={"run": run, "id": pid, "mark": mark})
            await client.post("/api/mark", json={"run": second, "id": shared, "mark": None})
            assert (await client.get("/api/useful")).json() == {"runs": {
                first: {"lone": [1, 1], "shared": [0, 1], "mode": "perspectives"},
                second: {"lone": [1, 1], "shared": [0, 0], "mode": "perspectives"}}}

            await stream(client, "POST", "/api/say", json={"chat": cid, "text": "hello"})
            before, after = backend.streams[-2]["messages"][0], backend.streams[-1]["messages"][0]
            assert before == after
    go(body())


def test_report_route_renders_the_report_with_the_current_marks(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, _, _):
            cid = new_chat(app, DRAFT)
            run = (await client.post("/api/panel", json={"chat": cid})).json()["run"]
            done = await until_done(client, run)
            pid = next(e for e in done if e["type"] == "seat")["points"][0]["id"]
            # Saved behind the chat's back, so report.html on disk doesn't have it.
            marks.merge(app.runs / run, {"run": run, "marks": {pid: {"mark": "wrong", "at": "2026-12-15T10:00:00+00:00"}}},
                        {pid})
            assert '"mark": "wrong"' not in (app.runs / run / "report.html").read_text()
            r = await client.get("/report", params={"run": run})
            assert r.status_code == 200 and r.headers["content-type"].startswith("text/html")
            assert f'"{pid}": {{"mark": "wrong"' in r.text
            (app.runs / run / "angle-map.json").unlink()
            assert (await client.get("/report", params={"run": run})).status_code == 404
            assert (await client.get("/report", params={"run": "chats"})).status_code == 404
    go(body())


def test_the_page_itself_needs_no_token_but_everything_else_does(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, _, _):
            bare = httpx.AsyncClient(base_url=f"http://127.0.0.1:{app.port}")
            assert (await bare.get("/")).text == PAGE
            assert (await bare.get("/", headers={"Host": "evil.example"})).status_code == 403
            assert (await bare.get("/api/chat")).status_code == 403
            await bare.aclose()
    go(body())


def test_the_page_drops_the_token_from_the_address_and_keeps_it_in_the_tab():
    js = script()
    assert "sessionStorage" in js and "history.replaceState" in js
