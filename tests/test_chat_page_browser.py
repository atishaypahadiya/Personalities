"""The page in a real browser against the stand-in backend; skipped where Playwright or a browser is missing."""
import asyncio
import json
import shutil
import threading
from pathlib import Path

import httpx
import pytest

from council import marks
from council.chat import web
from council.chat.view import view
from council.llm import Server

from .fake_server import grouped_map
from .test_chat_web import DRAFT, Backend, FakeModel

sync_api = pytest.importorskip("playwright.sync_api")

CALL_S = 1.5
CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


class Slow(Backend):
    """Panel calls take a while, so the page can be reloaded and talked to mid-panel."""

    async def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        if request.url.path == "/v1/chat/completions" and not body.get("stream"):
            await asyncio.sleep(CALL_S)
        return await super().handler(request)


@pytest.fixture
def served(tmp_path):
    loop = asyncio.new_event_loop()
    thread = threading.Thread(target=loop.run_forever, daemon=True)
    thread.start()

    def run(coro):
        return asyncio.run_coroutine_threadsafe(coro, loop).result(30)

    backend = Slow()
    transport = httpx.MockTransport(backend.handler)
    app = web.App(tmp_path / "runs", FakeModel(), make_server=lambda url: Server(url, transport=transport),
                  token="tok")
    run(app.start(0))
    app.backend = backend
    yield app
    run(app.close())
    loop.call_soon_threadsafe(loop.stop)
    thread.join(5)


@pytest.fixture
def page():
    with sync_api.sync_playwright() as p:
        browser = None
        for kw in ({}, {"executable_path": str(CHROME)}):
            try:
                browser = p.chromium.launch(**kw)
                break
            except Exception:  # noqa: BLE001 - any launch failure means this machine can't run the check
                continue
        if browser is None:
            pytest.skip("no browser Playwright can launch")
        pg = browser.new_page(viewport={"width": 390, "height": 844})
        errors: list[str] = []
        pg.on("pageerror", lambda e: errors.append(str(e)))
        pg.on("console", lambda m: errors.append(m.text) if m.type == "error" else None)
        pg.errors = errors
        yield pg
        browser.close()


def test_the_page_panels_unsent_text_survives_a_reload_and_queues_a_say(served, page):
    page.goto(f"http://127.0.0.1:{served.port}/?t=tok")
    assert "t=" not in page.url
    page.fill("#input", DRAFT)
    assert page.is_enabled("#panel")
    start_panel(page)

    page.wait_for_selector(".panel details[data-seat]", timeout=30000)
    assert page.locator(".owner .text").first.text_content() == DRAFT
    assert "A plan to open a small bakery" in page.inner_text(".panel h2")
    assert page.input_value("#input") == ""

    page.reload()
    page.wait_for_selector(".panel details[data-seat]", timeout=30000)
    assert page.is_disabled("#panel")
    page.fill("#input", "hello")
    page.click("#send")
    page.wait_for_selector(".status:has-text('Waiting for the panel to finish.')", timeout=10000)

    page.wait_for_selector(".panel .concl .who", timeout=60000)
    assert "Finished in" in page.inner_text(".panel .progress")
    page.wait_for_selector(".model .text:has-text('Nice idea.')", timeout=30000)

    page.fill("#input", "")
    page.type("#input", "@")
    page.wait_for_selector("#seats li", timeout=5000)
    assert page.locator("#seats li").count() == 5
    assert page.errors == []


def test_a_cut_draft_shows_the_cut_note_under_the_panel_heading(served, page):
    page.goto(f"http://127.0.0.1:{served.port}/?t=tok")
    page.fill("#input", "A plan to open a small bakery.\n\n" + "We bake bread at dawn and sell it by nine.\n" * 1500)
    start_panel(page)
    page.wait_for_selector(".panel .note:has-text('The work was cut to fit: about')", timeout=30000)
    assert "isn't shown to the seats." in page.inner_text(".panel .note")
    assert page.errors == []


def test_convene_under_an_offer_panels_that_message_and_leaves_the_composer_alone(served, page):
    served.backend.reply = ["Nice idea.", "\n[[panel]]"]
    page.goto(f"http://127.0.0.1:{served.port}/?t=tok")
    page.fill("#input", "A walking club for new parents")
    page.click("#send")
    page.wait_for_selector(".offer button", timeout=30000)
    page.fill("#input", "half-typed thought")
    page.click(".offer button")
    page.wait_for_selector(".panel h2", timeout=30000)
    assert "A walking club for new parents" in page.inner_text(".panel h2")
    assert page.input_value("#input") == "half-typed thought"
    assert page.locator(".owner .text").count() == 1
    assert page.errors == []


def test_a_reply_saved_before_offers_named_their_message_convenes_on_the_one_before_it(served, page):
    cid = served.chats.new()
    served.chats.append(cid, {"role": "owner", "text": "A walking club for new parents", "at": "x"})
    served.chats.append(cid, {"role": "model", "text": "Nice idea.", "at": "x", "offer": True})
    page.goto(f"http://127.0.0.1:{served.port}/?t=tok")
    page.click(".offer button")
    page.wait_for_selector(".panel h2", timeout=30000)
    assert "A walking club for new parents" in page.inner_text(".panel h2")
    assert page.errors == []


def test_the_full_report_opens_without_the_token_in_any_address(served, page):
    seen = []
    page.context.on("request", lambda r: seen.append(r.url))
    page.goto(f"http://127.0.0.1:{served.port}/?t=tok")
    page.fill("#input", DRAFT)
    start_panel(page)
    page.wait_for_selector(".panel .concl .who", timeout=60000)
    page.click(".panel summary:has-text('How it ran')")
    with page.context.expect_page() as opened:
        page.click(".panel .ranbtns .link")
    report = opened.value
    errors = []
    report.on("pageerror", lambda e: errors.append(str(e)))
    report.wait_for_url("blob:**", timeout=30000)
    report.wait_for_load_state()
    assert report.url.startswith("blob:http://127.0.0.1:")
    assert "A plan to open a small bakery" in report.title() + report.inner_text("h1")
    assert report.evaluate("sessionStorage.getItem('council-token')") is None
    report.click("[data-nav=notes]")
    # Only the launch link may carry the token: fonts, the API and the report all go without it.
    assert [u for u in seen if "tok" in u] == [seen[0]]
    assert errors == [] and page.errors == []


def start_panel(page):
    """The composer's button reads the line first; the size it chose is focused, ready to start."""
    page.click("#panel")
    page.wait_for_selector(".preflight .ctx .part", timeout=30000)
    page.keyboard.press("Enter")


def finished_panel(served, page, text=DRAFT):
    page.goto(f"http://127.0.0.1:{served.port}/?t=tok")
    page.fill("#input", text)
    start_panel(page)
    page.wait_for_selector(".panel .concl .who", timeout=60000)
    page.wait_for_selector(".panel .progress:has-text('Finished in')", timeout=30000)


def test_a_done_panel_leads_with_the_conclusion_and_folds_every_row(served, page):
    finished_panel(served, page)
    heads = [h.strip() for h in page.locator(".panel .concl > p > .who:first-child").all_inner_texts()]
    assert heads[0] == "Raised by several." and "To settle it." in heads
    rows = page.locator(".panel details.drawer")
    assert rows.count() >= 7 and not any(rows.nth(i).get_attribute("open") is not None for i in range(rows.count()))
    summaries = page.locator(".panel details.drawer > summary").all_inner_texts()
    assert any(t.startswith("Your work") for t in summaries) and summaries[-1].startswith("How it ran")
    # A map link opens the seat's row and lands on the point.
    link = page.locator(".panel .concl .ids a").first
    target = link.get_attribute("href")[1:]
    link.click()
    assert page.locator(f"[id='{target}']").is_visible()
    assert page.errors == []


def test_a_follow_up_threads_under_its_seat_and_survives_a_reload(served, page):
    finished_panel(served, page)
    page.click(".panel details[data-seat] > summary >> nth=0")
    page.click(".panel details[data-seat] .ask >> nth=0")
    assert page.input_value("#input").startswith("@")
    page.type("#input", "why so?")
    page.click("#send")
    page.wait_for_selector(".replied .link", timeout=30000)
    thread = page.locator(".panel details[data-seat] .thread").first
    thread.locator(".text:not(:empty)").wait_for(timeout=30000)
    asked = thread.locator(".q").first.inner_text()
    assert asked.endswith(": why so?") and asked.count("@") == 0
    assert page.locator(".owner .text:has-text('why so?')").count() == 0

    page.reload()
    page.wait_for_selector(".replied .link", timeout=30000)
    page.wait_for_selector(".panel details[data-seat] .thread:not([hidden])", state="attached", timeout=30000)
    assert page.locator(".owner .text:has-text('why so?')").count() == 0
    page.click(".replied .link")
    assert page.locator(".panel details[data-seat] .thread:not([hidden])").first.is_visible()
    assert page.errors == []


def test_the_chat_list_switches_chats_and_is_a_sheet_on_a_phone(served, page):
    finished_panel(served, page)
    other = served.chats.new()
    served.chats.append(other, {"role": "owner", "text": "An older idea", "at": "2000-01-01T09:00:00+00:00"})
    # The chat last looked at reopens, though a newer one now exists.
    page.reload()
    page.wait_for_selector(".panel .concl .who", timeout=30000)
    assert not page.is_visible("#side")
    page.click("#menu")
    titles = page.locator("#chatlist .t").all_inner_texts()
    assert titles[0].startswith("A plan to open a small bakery") and "An older idea" in titles
    assert "1 panel" in page.inner_text("#chatlist li >> nth=0")
    page.click("#chatlist .t:has-text('An older idea')")
    assert not page.is_visible("#side")
    page.wait_for_selector(".owner .text:has-text('An older idea')")
    assert page.locator(".panel").count() == 0
    page.reload()
    page.wait_for_selector(".owner .text:has-text('An older idea')")
    page.set_viewport_size({"width": 1280, "height": 800})
    assert page.is_visible("#side") and not page.is_visible("#menu")
    assert page.errors == []


def test_panel_again_runs_the_same_message_once_more(served, page):
    finished_panel(served, page)
    page.click(".panel summary:has-text('How it ran')")
    page.click(".panel [data-again]")
    page.wait_for_selector(".panel >> nth=1", timeout=30000)
    page.locator(".panel >> nth=1").locator(".concl .who").first.wait_for(timeout=60000)
    assert "A plan to open a small bakery" in page.locator(".panel h2 >> nth=1").inner_text()
    assert page.errors == []


def test_after_a_reload_every_panel_that_knows_its_message_offers_panel_again(served, page):
    finished_panel(served, page)
    page.click(".panel summary:has-text('How it ran')")
    page.click(".panel [data-again]")
    page.locator(".panel >> nth=1").locator(".progress:has-text('Finished in')").wait_for(timeout=60000)

    def offered():
        page.reload()
        # Each panel builds its rows when its own map arrives, so both must have How it ran before counting.
        for i in range(2):
            page.locator(".panel").nth(i).locator("summary:has-text('How it ran')").wait_for(timeout=30000)
        return [page.locator(".panel").nth(i).locator("[data-again]").count() for i in range(2)]

    assert offered() == [1, 1]
    cid = served.chats.latest()
    path = served.chats.dir / f"{cid}.json"
    data = json.loads(path.read_text())
    first = next(e for e in data["entries"] if e.get("type") == "panel")
    del first["about"]
    path.write_text(json.dumps(data))
    assert offered() == [0, 1]
    assert page.errors == []


def test_the_panel_button_waits_for_something_to_review(served, page):
    page.goto(f"http://127.0.0.1:{served.port}/?t=tok")
    assert not page.is_visible("#panel")
    page.fill("#input", "an idea")
    assert page.is_visible("#panel")
    assert page.errors == []


def test_the_line_comes_first_a_tap_corrects_it_and_the_panel_pins_it(served, page):
    page.goto(f"http://127.0.0.1:{served.port}/?t=tok")
    page.fill("#input", DRAFT)
    page.click("#panel")
    page.wait_for_selector(".preflight .ctx .part", timeout=30000)
    assert page.inner_text(".preflight .ctx").startswith("For people in the neighbourhood (guessed)")
    assert page.locator(".preflight .asks [data-ask]").count() == 3
    page.click(".preflight .ctx [data-slot=stage]")
    page.fill(".preflight .ctx input", "napkin")
    page.keyboard.press("Enter")
    page.wait_for_selector(".preflight .ctx [data-slot=stage]:has-text('Stage: napkin')")
    assert page.locator(".preflight .asks [data-ask=stage]").count() == 0
    page.click(".preflight .asks [data-ask=for_whom] button:has-text('commuters')")
    page.wait_for_selector(".preflight .ctx [data-slot=for_whom]:has-text('For commuters')")
    page.reload()
    page.wait_for_selector(".preflight .ctx [data-slot=stage]:has-text('Stage: napkin')", timeout=30000)
    page.click(".preflight button[data-size=quick]")
    page.wait_for_selector(".panel .pinned:has-text('Stage: napkin')", timeout=60000)
    assert "For commuters" in page.inner_text(".panel .pinned")
    assert page.locator(".preflight").count() == 0
    assert page.errors == []


def test_an_answer_typed_but_not_sent_is_kept_when_the_panel_starts(served, page):
    page.goto(f"http://127.0.0.1:{served.port}/?t=tok")
    page.fill("#input", DRAFT)
    page.click("#panel")
    page.wait_for_selector(".preflight .asks [data-ask=for_whom] input", timeout=30000)
    page.fill(".preflight .asks [data-ask=for_whom] input", "people walking to work")
    page.click(".preflight button[data-size=quick]")
    page.wait_for_selector(".panel .pinned:has-text('For people walking to work')", timeout=60000)
    assert page.errors == []


def test_an_edit_box_comes_back_into_view_when_the_keyboard_shrinks_the_page(served, page):
    page.goto(f"http://127.0.0.1:{served.port}/?t=tok")
    page.fill("#input", DRAFT)
    page.click("#panel")
    page.wait_for_selector(".preflight .ctx .part", timeout=30000)
    page.click(".preflight .ctx [data-slot=scale]")
    # A phone keyboard is the page losing its bottom half after the box has focus.
    page.set_viewport_size({"width": 390, "height": 420})
    page.wait_for_function("""() => {
        const box = document.querySelector('.preflight .ctx input').getBoundingClientRect();
        return box.top >= 0 && box.bottom <= document.querySelector('#composer').getBoundingClientRect().top;
    }""", timeout=5000)
    assert page.errors == []


def test_the_three_modes_lead_with_the_pick_and_wrap_inside_a_phone(served, page):
    page.goto(f"http://127.0.0.1:{served.port}/?t=tok")
    page.fill("#input", DRAFT)
    page.click("#panel")
    page.wait_for_selector(".preflight .ctx .part", timeout=30000)
    buttons = page.locator(".preflight .offer button")
    assert [buttons.nth(i).get_attribute("data-size") for i in range(3)] == ["quick", "sweep", "perspectives"]
    assert buttons.nth(0).get_attribute("class") == "second" and buttons.nth(0).inner_text() == "Quick, about 2 min"
    assert [buttons.nth(i).inner_text() for i in (1, 2)] == ["Sweep, about 4 min", "Perspectives, about 6 min"]
    for width in (390, 360, 320):
        page.set_viewport_size({"width": width, "height": 844})
        for i in range(3):
            box = buttons.nth(i).bounding_box()
            assert box["x"] >= 0 and box["x"] + box["width"] <= width, (width, i)
    assert page.errors == []


def open_all(page):
    page.evaluate("document.querySelectorAll('.panel details').forEach((d) => d.open = true)")


def mark(page, pid, key, panel=0):
    page.locator(".panel").nth(panel).locator(
        f"details[data-seat] .marks[data-pid='{pid}'] button[data-mark={key}]").click()


def useful_line(page, panel=0):
    return page.locator(".panel").nth(panel).locator(".fold .small:has-text('Your marks')")


def test_how_it_ran_counts_useful_marks_on_lone_and_shared_points_as_they_change(served, page):
    finished_panel(served, page)
    run = next(d for d in served.runs.iterdir() if (d / "run.json").is_file())
    v = view(run)
    lone, shared = v["lone"][0]["ids"][0], v["raised"][0]["ids"][0]
    split = v["splits"][0]["sides"][0]["ids"][0]
    line = useful_line(page)
    open_all(page)
    assert line.count() == 0
    mark(page, split, "useful")
    assert line.count() == 0
    mark(page, lone, "useful")
    assert line.inner_text() == "Your marks: Useful on 1 of 1 lone point."
    mark(page, shared, "wrong")
    assert line.inner_text() == "Your marks: Useful on 1 of 1 lone point and 0 of 1 shared."
    mark(page, lone, "useful")
    assert line.inner_text() == "Your marks: Useful on 0 of 1 shared point."

    # The page counts a mark before its save returns; copy the run only once the saves have landed.
    for _ in range(100):
        if {pid: m["mark"] for pid, m in marks.read(run).items()} == {split: "useful", shared: "wrong"}:
            break
        page.wait_for_timeout(50)
    other = served.runs / f"{run.name}-again"
    shutil.copytree(run, other)
    (other / "marks.json").write_text(json.dumps({"run": other.name, "marks": {
        lone: {"mark": "useful", "at": "2026-12-14T10:00:00+00:00"},
        shared: {"mark": "useful", "at": "2026-12-14T10:00:00+00:00"}}}))
    page.reload()
    page.wait_for_selector(".panel .progress:has-text('Finished in')", timeout=30000)
    open_all(page)
    want = "Your marks: Useful on 0 of 1 shared point. All panels: Perspectives 1 of 1 lone and 1 of 2 shared."
    page.wait_for_function(f"""() => [...document.querySelectorAll('.panel .fold .small')]
        .some((p) => p.textContent === {json.dumps(want)})""", timeout=10000)
    mark(page, shared, "wrong")
    assert line.inner_text() == "Your marks on all panels: Useful on Perspectives 1 of 1 lone and 1 of 1 shared."
    assert page.errors == []


def test_a_mark_that_isnt_saved_takes_its_count_back(served, page):
    finished_panel(served, page)
    run = next(d for d in served.runs.iterdir() if (d / "run.json").is_file())
    lone = view(run)["lone"][0]["ids"][0]
    open_all(page)
    held = []
    page.route("**/api/mark", lambda route: held.append(route))
    mark(page, lone, "useful")
    assert useful_line(page).inner_text() == "Your marks: Useful on 1 of 1 lone point."
    while not held:
        page.wait_for_timeout(50)
    held[0].fulfill(status=500, json={"error": "The mark wasn't saved: the disk is full."})
    page.wait_for_selector(".panel .marks button[aria-pressed=true]", state="detached", timeout=5000)
    assert useful_line(page).count() == 0
    assert "disk is full" in page.inner_text("#hint")
    assert all("500" in e for e in page.errors)


def test_two_panels_on_a_page_agree_on_every_mark(served, page):
    finished_panel(served, page)
    page.click(".panel summary:has-text('How it ran')")
    page.click(".panel [data-again]")
    page.locator(".panel").nth(1).locator(".progress:has-text('Finished in')").wait_for(timeout=60000)
    open_all(page)
    runs = [page.locator(".panel").nth(i).locator("[data-again]").get_attribute("data-again") for i in range(2)]
    views = [view(served.runs / r) for r in runs]
    mark(page, views[0]["lone"][0]["ids"][0], "useful", panel=0)
    assert useful_line(page, 0).inner_text() == "Your marks: Useful on 1 of 1 lone point."
    assert useful_line(page, 1).inner_text() == "Your marks on all panels: Useful on Perspectives 1 of 1 lone."
    mark(page, views[1]["raised"][0]["ids"][0], "wrong", panel=1)
    assert useful_line(page, 0).inner_text() == (
        "Your marks: Useful on 1 of 1 lone point. All panels: Perspectives 1 of 1 lone and 0 of 1 shared.")
    assert useful_line(page, 1).inner_text() == (
        "Your marks: Useful on 0 of 1 shared point. All panels: Perspectives 1 of 1 lone and 0 of 1 shared.")
    assert page.errors == []


def want(page, value):
    """Sets the line's Want, as a tap on it and a few words do."""
    page.click(".preflight .ctx [data-slot=want]")
    page.fill(".preflight .ctx input", value)
    page.keyboard.press("Enter")
    page.wait_for_selector(f".preflight .ctx [data-slot=want]:has-text('Want: {value}')", timeout=30000)


def test_a_stress_test_picks_sweep_and_the_switch_goes_between_the_two_modes(served, page):
    page.goto(f"http://127.0.0.1:{served.port}/?t=tok")
    page.fill("#input", DRAFT)
    page.click("#panel")
    page.wait_for_selector(".preflight .ctx .part", timeout=30000)
    assert page.inner_text("#panel") == "Quick panel" and page.inner_text("#switch") == "Sweep instead"
    want(page, "a stress test")
    first = page.locator(".preflight .offer button").first
    page.wait_for_function("document.querySelector('.preflight .offer button').dataset.size === 'sweep'")
    assert first.get_attribute("class") == "second" and first.get_attribute("title") == "A stress test gets Sweep."
    page.wait_for_function("document.querySelector('#panel').textContent === 'Sweep'")
    assert page.inner_text("#switch") == "Perspectives instead"
    page.click("#switch")
    assert page.inner_text("#panel") == "Quick panel" and page.inner_text("#switch") == "Sweep instead"
    page.click("#switch")
    assert page.inner_text("#panel") == "Sweep"
    want(page, "deciding")
    page.wait_for_function("document.querySelector('.preflight .offer button').dataset.size === 'quick'")
    page.wait_for_function("document.querySelector('#panel').textContent === 'Quick panel'")
    assert page.errors == []


def finished_sweep(served, page):
    served.backend.fake.answer = grouped_map
    page.goto(f"http://127.0.0.1:{served.port}/?t=tok")
    page.fill("#input", DRAFT)
    page.click("#panel")
    page.wait_for_selector(".preflight .ctx .part", timeout=30000)
    page.click(".preflight button[data-size=sweep]")
    page.wait_for_selector(".panel .progress:has-text('Finished in')", timeout=60000)
    return next(d for d in served.runs.iterdir() if (d / "run.json").is_file())


def test_a_sweep_shows_each_point_once_ranked_by_its_calls_with_no_rows_and_no_seat_to_ask(served, page):
    run = finished_sweep(served, page)
    panel = page.locator(".panel")
    assert panel.locator(".progress").inner_text().startswith("Sweep · Finished in ")
    assert panel.locator("details[data-seat]").count() == 0 and panel.locator(".marks .ask").count() == 0
    raised = panel.locator(".concl > .point")
    assert raised.count() == 2
    assert raised.nth(0).locator(".text").inner_text().startswith("Raised by several. Opening hours miss the commute.")
    assert [raised.nth(i).locator(".calls").inner_text() for i in range(2)] == ["4 calls", "2 calls"]
    assert raised.nth(0).locator(".quote").count() == 1
    split = panel.locator(".concl > p:has-text('Biggest split')").inner_text()
    assert split.endswith("Nine is too early. 1 call / Nine is fine. 1 call")
    once = panel.locator("details.drawer:has(summary:has-text('Raised once'))")
    assert once.locator("summary .count").inner_text().strip().startswith("2")
    open_all(page)
    assert once.locator(".point .calls").all_inner_texts() == ["1 call", "1 call"]
    assert panel.locator(".point .marks").count() == 4
    text = panel.inner_text()
    assert "Reviewer" not in text and "Call " not in text and "Lone points" not in text
    assert "Sweep: eleven plain calls of nine points, no facts check, " in text

    # Marks go on each point, under the first point id behind it.
    v = view(run)
    panel.locator(".concl > .point").nth(0).locator("button[data-mark=useful]").click()
    once.locator(".point").nth(0).locator("button[data-mark=wrong]").click()
    assert useful_line(page).inner_text() == "Your marks: Useful on 0 of 1 lone point and 1 of 1 shared."
    for _ in range(100):
        if {p: m["mark"] for p, m in marks.read(run).items()} == {v["raised"][0]["ids"][0]: "useful",
                                                                   v["lone"][0]["ids"][0]: "wrong"}:
            break
        page.wait_for_timeout(50)
    else:
        raise AssertionError(marks.read(run))

    page.reload()
    page.wait_for_selector(".panel .progress:has-text('Finished in')", timeout=30000)
    assert page.locator(".panel .concl > .point").nth(0).locator("button[data-mark=useful]").get_attribute(
        "aria-pressed") == "true"
    page.fill("#input", "")
    page.type("#input", "@")
    page.wait_for_timeout(300)
    assert page.is_hidden("#seats")
    assert page.errors == []


def test_the_marks_line_counts_each_mode_on_its_own(served, page):
    run = finished_sweep(served, page)
    page.locator(".panel .concl > .point").nth(0).locator("button[data-mark=useful]").click()
    page.evaluate("convene(undefined, undefined, 'quick', undefined, true)")
    second = page.locator(".panel").nth(1)
    second.locator(".progress:has-text('Finished in')").wait_for(timeout=60000)
    assert second.locator(".progress").inner_text().startswith("Quick panel · Finished in ")
    quick = next(d for d in served.runs.iterdir() if d != run and (d / "run.json").is_file())
    open_all(page)
    mark(page, view(quick)["lone"][0]["ids"][0], "useful", panel=1)
    every = "All panels: Perspectives 1 of 1 lone; Sweep 1 of 1 shared."
    assert useful_line(page, 0).inner_text() == f"Your marks: Useful on 1 of 1 shared point. {every}"
    assert useful_line(page, 1).inner_text() == f"Your marks: Useful on 1 of 1 lone point. {every}"
    page.locator(".panel .concl > .point").nth(0).locator("button[data-mark=useful]").click()
    assert useful_line(page, 0).inner_text() == "Your marks on all panels: Useful on Perspectives 1 of 1 lone."
    assert page.errors == []


def test_the_composers_switch_holds_in_the_line_it_opens(served, page):
    page.goto(f"http://127.0.0.1:{served.port}/?t=tok")
    page.fill("#input", DRAFT)
    page.click("#panel")
    page.wait_for_selector(".preflight .ctx .part", timeout=30000)
    assert page.inner_text("#panel") == "Quick panel"
    page.click("#switch")
    assert page.inner_text("#panel") == "Sweep"
    page.click("#panel")
    page.wait_for_selector(".preflight .ctx .part", timeout=30000)
    page.wait_for_function("document.querySelector('.preflight .offer .second')")
    first = page.locator(".preflight .offer button").first
    assert first.get_attribute("data-size") == "sweep" and first.get_attribute("class") == "second"
    assert page.evaluate("document.activeElement.dataset.size") == "sweep"
    page.keyboard.press("Enter")
    page.wait_for_selector(".panel .progress:has-text('Finished in')", timeout=60000)
    run = next(d for d in served.runs.iterdir() if (d / "run.json").is_file())
    assert json.loads((run / "run.json").read_text())["chat_panel"] == "sweep"
    assert page.errors == []


def test_a_new_want_ends_the_composers_switch(served, page):
    page.goto(f"http://127.0.0.1:{served.port}/?t=tok")
    page.fill("#input", DRAFT)
    page.click("#panel")
    page.wait_for_selector(".preflight .ctx .part", timeout=30000)
    page.click("#switch")
    page.click("#panel")
    page.wait_for_selector(".preflight .ctx .part", timeout=30000)
    page.wait_for_function("document.querySelector('.preflight .offer button').dataset.size === 'sweep'")
    want(page, "deciding")
    page.wait_for_function("document.querySelector('.preflight .offer button').dataset.size === 'quick'")
    assert page.errors == []


def test_a_sweep_lays_out_as_one_even_when_its_run_cant_be_read(served, page):
    page.route("**/api/run?*", lambda route: route.fulfill(status=500, json={"error": "No."}))
    finished_sweep(served, page)
    panel = page.locator(".panel")
    assert panel.locator("details[data-seat]").count() == 0 and panel.locator(".ask").count() == 0
    assert panel.locator(".progress").inner_text().startswith("Sweep · Finished in ")
    assert panel.locator(".concl > .point").count() == 2
    assert all("500" in e for e in page.errors)


def test_a_late_size_reply_cant_put_back_an_older_pick(served, page):
    page.goto(f"http://127.0.0.1:{served.port}/?t=tok")
    page.fill("#input", DRAFT)
    page.click("#panel")
    page.wait_for_selector(".preflight .ctx .part", timeout=30000)
    page.wait_for_function("document.querySelector('#panel').textContent === 'Quick panel'")
    held = []
    page.route("**/api/size", lambda route: held.append(route))
    # Not awaited: both asks stay open until the test answers them.
    page.evaluate("() => { refreshSize(); refreshSize(); }")
    for _ in range(200):
        if len(held) >= 2:
            break
        page.wait_for_timeout(50)
    assert len(held) == 2
    held[1].fulfill(json={"size": "sweep", "why": "Newer.", "perspectives": "quick"})
    page.wait_for_function("document.querySelector('#panel').textContent === 'Sweep'")
    held[0].fulfill(json={"size": "quick", "why": "Older.", "perspectives": "quick"})
    page.wait_for_timeout(300)
    assert page.inner_text("#panel") == "Sweep" and page.evaluate("S.why") == "Newer."
    assert page.errors == []
