import asyncio
import json

import pytest

from council import report
from council.cards import council, load_cards
from council.inputs import Work
from council.llm import Server
from council.review import Progress, StageError, new_run, review

from .fake_server import FakeServer


def work() -> Work:
    text = "A plan.\n\n" + "Some detail about the plan. " * 50
    return Work(title="A plan", source="text", text=text, tokens=len(text) // 4,
                original_tokens=len(text) // 4, cut=False)


async def run_review(tmp_path, fake: FakeServer, seat_ids=None):
    seats, chair = council(load_cards(), seat_ids)
    async with Server("http://fake:8080", transport=fake.transport()) as server:
        settings = await server.connect()
        run_dir = new_run(tmp_path, work(), seats, chair, settings, seed=7, budget=6000)
        meta = await review(server, run_dir, seats, chair, Progress(open("/dev/null", "w")))
    return run_dir, meta, seats


def test_full_review_writes_every_stage_and_a_report(tmp_path):
    fake = FakeServer(slots=4)
    run_dir, meta, seats = asyncio.run(run_review(tmp_path, fake))
    assert meta["status"] == "done"
    assert len(list((run_dir / "round1").glob("*.json"))) == 11
    assert len(list((run_dir / "cross").glob("*.json"))) == 11
    assert (run_dir / "chairman.json").exists()
    assert len(fake.chats()) == 23
    text = report.render(run_dir)
    assert "## Where seats clashed" in text and "## Questions to sit with" in text
    assert "Launch flags unknown" in text  # fake server has no launch record


def test_every_call_is_pinned_to_a_real_slot(tmp_path):
    fake = FakeServer(slots=3)
    asyncio.run(run_review(tmp_path, fake))
    assert {b["id_slot"] for b in fake.chats()} <= {0, 1, 2}


def test_cross_review_is_anonymous_and_shares_one_block(tmp_path):
    def answer(body):
        schema = body["response_format"]["json_schema"]["schema"]
        if "strength" in schema["properties"]:
            # A seat that names itself and a neighbour, which must not leak.
            return {f: "As the Attacker I think the Technical Skeptic is wrong." for f in schema["properties"]}
        from .fake_server import fill
        return fill(schema)

    fake = FakeServer(slots=2, answer=answer)
    run_dir, meta, seats = asyncio.run(run_review(tmp_path, fake))
    crosses = [b for b in fake.chats() if "missed" in b["response_format"]["json_schema"]["schema"]["properties"]]
    assert len(crosses) == 11
    names = [s.name for s in seats]
    blocks = set()
    for b in crosses:
        user = b["messages"][1]["content"]
        block = user[user.index("<answers>"): user.index("</answers>")]
        blocks.add(block)
        assert not any(n.lower() in block.lower() for n in names), "seat name leaked into answers"
        assert "attacker" not in block.lower()
        # the reviewing seat's own label is excluded from what it may point at
        enum = b["response_format"]["json_schema"]["schema"]["properties"]["missed"]["items"]["properties"]["label"]["enum"]
        own = user.split("Your own round-one answer is ")[1][0]
        assert own not in enum and len(enum) == 10
    assert len(blocks) == 1, "every seat should see the identical answer block"
    assert meta["stages"]["cross"]["names_scrubbed"] > 0


def test_warm_up_runs_before_parallel_stages(tmp_path):
    fake = FakeServer(slots=2)
    asyncio.run(run_review(tmp_path, fake))
    paths = [p for p, _ in fake.requests]
    first_chat = paths.index("/v1/chat/completions")
    assert "/completion" in paths[:first_chat]
    warm_bodies = [b for p, b in fake.requests if p == "/completion"]
    assert {b["id_slot"] for b in warm_bodies} == {0, 1}


def test_resume_skips_finished_calls(tmp_path):
    fake = FakeServer(slots=2)
    run_dir, _, seats = asyncio.run(run_review(tmp_path, fake, ["attacker", "advocate", "realist"]))
    (run_dir / "cross" / "realist.json").unlink()
    (run_dir / "chairman.json").unlink()

    fake2 = FakeServer(slots=2)
    seats, chair = council(load_cards(), ["attacker", "advocate", "realist"])

    async def again():
        async with Server("http://fake:8080", transport=fake2.transport()) as server:
            await server.connect()
            return await review(server, run_dir, seats, chair, Progress(open("/dev/null", "w")))

    meta = asyncio.run(again())
    assert meta["status"] == "done"
    assert len(fake2.chats()) == 2  # one cross-review + chairman
    assert meta["stages"]["round1"]["skipped"] == 3


def test_prompt_too_long_fails_before_any_call(tmp_path):
    fake = FakeServer(slots=2, n_ctx=1000)
    with pytest.raises(StageError, match="too long"):
        asyncio.run(run_review(tmp_path, fake, ["attacker", "advocate"]))
    assert fake.chats() == []
    meta = json.loads(next(tmp_path.glob("*/run.json")).read_text())
    assert meta["status"] == "incomplete"


def test_warmed_slots_are_handed_out_first():
    fake = FakeServer(slots=4)

    async def go():
        async with Server("http://fake:8080", transport=fake.transport()) as server:
            await server.connect()
            await server._free.get()          # slot 0 busy elsewhere
            await server.warm("prefix", 2)    # warms 1 and 2
            return [server._free.get_nowait() for _ in range(3)]

    order = asyncio.run(go())
    assert order[:2] == [1, 2] and order[2] == 3
