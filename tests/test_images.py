import asyncio
import json
import struct
import zlib

import pytest

from council import picker
from council.cards import council, load_cards
from council.inputs import InputError, load
from council.llm import Server
from council.review import Progress, load_work, new_run, review

from .fake_server import FakeServer


def png(path, size=2):
    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))
    raw = b"".join(b"\x00" + b"\xff\x00\x00" * size for _ in range(size))
    path.write_bytes(b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 2, 0, 0, 0))
                     + chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))
    return path


async def count(text: str) -> int:
    return len(text) // 4


def test_a_picture_is_the_work_with_its_own_profile_whatever_its_about_line_says(tmp_path):
    f = png(tmp_path / "Poster.PNG")
    w = asyncio.run(load(str(f), 6000, count, about="a website screenshot for a software launch"))
    assert (w.image, w.digest["kind"], w.profile["name"], w.title) == (str(f.resolve()), "image", "image", "Poster.PNG")
    assert "picture Poster.PNG" in w.text and w.found is None


def test_pictures_and_profiles_must_match(tmp_path):
    f = png(tmp_path / "a.png")
    with pytest.raises(InputError, match="not for pictures"):
        asyncio.run(load(str(f), 6000, count, about="x", kind_of_work="website"))
    t = tmp_path / "a.md"
    t.write_text("words")
    with pytest.raises(InputError, match="for pictures"):
        asyncio.run(load(str(t), 6000, count, about="x", kind_of_work="image"))


def test_a_picture_over_the_limit_is_refused(tmp_path, monkeypatch):
    from council import inputs
    monkeypatch.setattr(inputs, "IMAGE_MAX_BYTES", 10)
    with pytest.raises(InputError, match="MB"):
        asyncio.run(load(str(png(tmp_path / "a.png")), 6000, count, about="x"))


def test_every_call_carries_the_picture_first_and_saved_calls_leave_its_data_out(tmp_path):
    f = png(tmp_path / "poster.png")
    w = asyncio.run(load(str(f), 6000, count, about="a gig poster, for people walking past"))
    seats, chair = council(load_cards())
    seats, _ = asyncio.run(picker.pick(seats, picker.ask_type("image")))
    fake = FakeServer(slots=4)

    async def go():
        async with Server("http://fake:8080", transport=fake.transport()) as server:
            settings = await server.connect()
            run_dir = new_run(tmp_path / "runs", w, seats, chair, settings, seed=3, budget=6000)
            meta = await review(server, run_dir, seats, chair, Progress(open("/dev/null", "w")))
            return run_dir, meta
    run_dir, meta = asyncio.run(go())
    assert meta["status"] == "done" and len(seats) == 5
    for call in fake.chats():
        first = call["messages"][1 if call["messages"][0]["role"] == "system" else 0]["content"]
        assert first[0]["type"] == "image_url" and first[0]["image_url"]["url"].startswith("data:image/png;base64,")
    assert meta["input"]["image"] == "input.png" and (run_dir / "input.png").read_bytes() == f.read_bytes()
    assert all(s.get("warm_skipped") == "picture" for k, s in meta["stages"].items() if s.get("calls", 0) > 1
               and k in ("round1", "cross"))
    saved = (run_dir / "round1").glob("*.json")
    assert not any("base64" in p.read_text() for p in saved)
    assert load_work(run_dir, json.loads((run_dir / "run.json").read_text())).image == str(run_dir / "input.png")


def test_documents_still_send_plain_text(tmp_path):
    from council import prompts
    from tests.test_review import work
    seats, _ = council(load_cards())
    assert isinstance(prompts.round1_messages(work(), seats[0])[1]["content"], str)


def test_quotes_from_a_picture_are_unchecked_but_quotes_from_a_card_are_still_caught():
    from council.checks import quote_source
    sources = [("work", "What this is: x\n[The work is the picture p.png, shown above.]"),
               ("card", "You judge whether the work meets a high standard"), ("picture", "")]
    assert quote_source("SUMMER NIGHTS live", sources) == "picture"
    assert quote_source("meets a high standard", sources) == "card"
    assert quote_source("SUMMER NIGHTS live", sources[:2]) == "missing"


def test_a_review_of_a_picture_counts_its_quotes_as_read_off_the_picture(tmp_path):
    f = png(tmp_path / "poster.png")
    w = asyncio.run(load(str(f), 6000, count, about="a gig poster"))
    seats, chair = council(load_cards())
    seats, _ = asyncio.run(picker.pick(seats, "image"))
    from tests.fake_server import fill

    def answer(body):
        schema = body["response_format"]["json_schema"]["schema"]
        content = fill(schema)
        if "missed" in content and content["missed"]:
            # A cross note quoting the picture directly, which no round-one answer quoted.
            content["missed"][0]["quote"] = "SUMMER NIGHTS live"
        return content
    fake = FakeServer(slots=2, answer=answer)

    async def go():
        async with Server("http://fake:8080", transport=fake.transport()) as server:
            settings = await server.connect()
            run_dir = new_run(tmp_path / "runs", w, seats, chair, settings, seed=3, budget=6000)
            return run_dir, await review(server, run_dir, seats, chair, Progress(open("/dev/null", "w")))
    run_dir, meta = asyncio.run(go())
    sources = {s for c in meta["checks"]["round1"].values() for s in c["quotes"].values()}
    assert sources == {"picture"}
    cross = {s for c in meta["checks"]["cross"].values() for q in c["quotes"].values() for s in q}
    assert cross == {"answers", "unmatched"}
    from council import report
    text = report.render(run_dir)
    assert "(not in the answers; if read off the picture, not checked)" in text
    assert "read off the picture, not checked;" in text


def test_a_cross_quote_of_another_seats_words_is_checked_against_the_answers():
    from council.checks import check_cross
    from council.cards import load_cards
    card = load_cards()[0]
    sources = [("work", "[The work is the picture p.png, shown above.]"),
               ("answers", "A: weakness (on: \"Closed Sundays\") the hours contradict"),
               ("card", "You judge whether the work meets a high standard"), ("unmatched", "")]
    notes = {"wrong": [{"label": "A", "quote": "Closed Sundays", "point": "x"},
                       {"label": "A", "quote": "the hours are a lie", "point": "y"},
                       {"label": "A", "quote": "meets a high standard", "point": "z"}]}
    assert check_cross(notes, card, sources, 400)["quotes"]["wrong"] == ["answers", "unmatched", "card"]


def test_webp_is_refused_with_what_to_do(tmp_path):
    f = tmp_path / "a.webp"
    f.write_bytes(b"RIFF0000WEBP")
    with pytest.raises(InputError, match="PNG or JPEG"):
        asyncio.run(load(str(f), 6000, count, about="x"))


def test_report_html_shows_the_picture_inline_with_the_about_line_as_alt(tmp_path):
    import re
    from council import viewer
    f = png(tmp_path / "poster.png")
    w = asyncio.run(load(str(f), 6000, count, about='a gig poster, for "people" walking past'))
    seats, chair = council(load_cards())
    seats, _ = asyncio.run(picker.pick(seats, "image"))
    fake = FakeServer(slots=2, n_ctx=2 * 60000)

    async def go():
        async with Server("http://fake:8080", transport=fake.transport()) as server:
            settings = await server.connect()
            run_dir = new_run(tmp_path / "runs", w, seats, chair, settings, seed=3, budget=6000)
            await review(server, run_dir, seats, chair, Progress(open("/dev/null", "w")))
            return run_dir
    page = viewer.write(asyncio.run(go())).read_text()
    imgs = re.findall(r"<img [^>]*>", page)
    assert len(imgs) == 1
    assert imgs[0].startswith('<img class="picture" src="data:image/png;base64,')
    assert imgs[0].endswith('alt="a gig poster, for &quot;people&quot; walking past">')
    assert "Not quoted from the work" not in page and "shown above" not in page
    assert re.search(r"\.picture\{display:block;max-width:100%;height:auto\}", page)
