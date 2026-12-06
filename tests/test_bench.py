import asyncio

import pytest

from council import prompts, report
from council.cards import CardError, bench, council, load_cards
from council.cli import pick_bench
from council.llm import Server
from council.review import Progress, new_run, review

from .fake_server import FakeServer
from .test_review import work


def test_bench_cards_load_with_voice_sections():
    cards = load_cards()
    voices = bench(cards, ["investor", "recruiter", "recruiter"])
    assert [c.id for c in voices] == ["recruiter", "investor"]
    assert all(c.kind == "bench" and len(c.banned) >= 3 for c in voices)
    with pytest.raises(CardError, match="unknown bench voices: landlord"):
        bench(cards, ["landlord"])


async def run_with_bench(tmp_path, fake, ids):
    cards = load_cards()
    seats, chair = council(cards)
    seats += bench(cards, ids)
    async with Server("http://fake:8080", transport=fake.transport()) as server:
        settings = await server.connect()
        run_dir = new_run(tmp_path, work(), seats, chair, settings, seed=7, budget=6000, leads=False)
        meta = await review(server, run_dir, seats, chair, Progress(open("/dev/null", "w")))
    return run_dir, meta


def test_bench_takes_part_in_both_rounds_and_is_marked(tmp_path):
    fake = FakeServer(slots=4)
    run_dir, meta = asyncio.run(run_with_bench(tmp_path, fake, ["recruiter", "aunt", "commuter"]))
    assert sorted(meta["labels"]) == [chr(65 + i) for i in range(14)]
    assert len(list((run_dir / "round1").glob("*.json"))) == 14
    assert len(list((run_dir / "cross").glob("*.json"))) == 14
    chair_call = fake.chats()[-1]["messages"][1]["content"]
    assert "The Smart Aunt (audience voice)" in chair_call
    schema = fake.chats()[-1]["response_format"]["json_schema"]["schema"]
    seat = schema["properties"]["singletons"]["items"]["properties"]["seat"]
    assert seat["enum"] == [chr(65 + i) for i in range(14)], "the chairman writes labels, not names"
    assert "The Commuter" not in chair_call.split("</key>")[1], "notes are addressed by label"
    text = report.render(run_dir)
    assert "### The Recruiter (audience)" in text and "### The Ruthless Prioritizer\n" in text


def test_scrub_hides_bench_names():
    cards = load_cards()
    seats, _ = council(cards)
    pats = prompts.name_patterns(seats + bench(cards, ["aunt", "recruiter", "engineer"]))
    text, n = prompts.scrub("The smart aunt and the Recruiter agree; the Peer doesn't. A recruiter would.", pats)
    assert n == 3 and "aunt" not in text.lower() and text.endswith("A recruiter would.")


async def pick(flag, fake=None):
    fake = fake or FakeServer(slots=1)
    cards = load_cards()
    async with Server("http://fake:8080", transport=fake.transport()) as server:
        await server.connect()
        return await pick_bench(server, cards, work(), flag, seed=1), fake


def test_bench_flag_none_and_suggestion():
    (voices, how), fake = asyncio.run(pick("aunt, investor"))
    assert [c.id for c in voices] == ["aunt", "investor"] and not fake.chats()
    (voices, how), _ = asyncio.run(pick("none"))
    assert voices == [] and how == "none"
    fake = FakeServer(slots=1, answer=lambda body: {"voices": ["engineer", "commuter"]})
    (voices, how), fake = asyncio.run(pick(None, fake))
    assert [c.id for c in voices] == ["commuter", "engineer"] and "suggested" in how
    msg = fake.chats()[0]["messages"][0]["content"]
    assert "What this is: a build plan, for me" in msg and "- investor:" in msg
