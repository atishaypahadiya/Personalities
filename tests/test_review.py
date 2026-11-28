import asyncio
import json

import pytest

from council import report
from council.cards import council, load_cards
from council.inputs import Work
from council.llm import Server
from council.review import MAX_TOKENS, Progress, StageError, new_run, review

from .fake_server import FakeServer


def work() -> Work:
    text = "A plan.\n\n" + "Some detail about the plan. " * 50
    return Work(title="A plan", source="text", text=text, tokens=len(text) // 4,
                original_tokens=len(text) // 4, cut=False, about="a build plan, for me")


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


def test_advocate_shape_quotes_and_report_order(tmp_path):
    def answer(body):
        from .fake_server import fill
        schema = body["response_format"]["json_schema"]["schema"]
        out = fill(schema)
        if "strength" in schema["properties"]:
            # Half the quotes are real, half invented; one stock phrase.
            for i, f in enumerate(out):
                out[f] = {"quote": "Some detail about the plan" if i % 2 == 0 else "eleven independent models",
                          "point": "The only part that matters." if f == "strength" else "A point."}
        return out

    fake = FakeServer(slots=2, answer=answer)
    run_dir, meta, seats = asyncio.run(run_review(tmp_path, fake))
    adv = [b for b in fake.chats() if "double_down" in b["response_format"]["json_schema"]["schema"]["properties"]]
    assert len(adv) == 1 and "weakness" not in adv[0]["response_format"]["json_schema"]["schema"]["properties"]
    r1 = meta["checks"]["round1"]
    assert all(list(c["quotes"].values()) == ["work", "missing"] * 2 for c in r1.values())
    assert all(c["banned"] == ["the only part that"] for c in r1.values())
    assert set(meta["checks"]["cross"]) == {s.id for s in seats}
    cross = [b for b in fake.chats() if "missed" in b["response_format"]["json_schema"]["schema"]["properties"]]
    item = cross[0]["response_format"]["json_schema"]["schema"]["properties"]["missed"]["items"]
    assert item["required"] == ["label", "quote", "point"]
    assert item["properties"]["point"]["maxLength"] == 500
    assert meta["about"] == "a build plan, for me"
    assert all("What this is: a build plan, for me" in b["messages"][1]["content"] for b in fake.chats())
    text = report.render(run_dir)
    assert text.index("## Raised by one seat only") < text.index("## Where seats clashed")
    assert "**Double down.**" in text and "**Missing.**" in text
    assert "(not found anywhere)" in text
    assert "Round one checks: 22 of 44 quotes found; 22 not found anywhere; 0 points cut" in text
    assert "Cross-review checks:" in text
    # The fake writes "quote text" into every cross note, so the chairman's fake quote is found.
    ch = meta["checks"]["chairman"]
    assert (ch["singletons"], ch["clashes"]) == (["ok"], [["ok", "ok"]])
    assert ch["lone"] == {"first_map": 0, "repaired": False, "removed": []}


def test_every_call_is_pinned_to_a_real_slot(tmp_path):
    fake = FakeServer(slots=3)
    asyncio.run(run_review(tmp_path, fake))
    assert {b["id_slot"] for b in fake.chats()} <= {0, 1, 2}


def test_cross_review_is_anonymous_and_shares_one_block(tmp_path):
    def answer(body):
        schema = body["response_format"]["json_schema"]["schema"]
        if "strength" in schema["properties"]:
            # A seat that names itself and a neighbour, which must not leak.
            return {f: {"quote": "the Attacker", "point": "As the Attacker I think the Technical Skeptic is wrong."}
                    for f in schema["properties"]}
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
    ends = [b["prompt"].rstrip()[-30:] for b in warm_bodies]
    # round one: through the work, then through its rules; cross-review: through
    # the work, through the answer block, then through its rules. One slot each.
    assert len(warm_bodies) == 5
    assert ends[0].endswith("</work>") and ends[2].endswith("</work>") and ends[3].endswith("</answers>")
    assert len({b["id_slot"] for b in warm_bodies[:2]}) == 1 and len({b["id_slot"] for b in warm_bodies[2:]}) == 1
    assert "/slots/0" in paths[:first_chat] and "/slots/1" in paths[:first_chat]


def warm_with(fake: FakeServer, n: int) -> tuple[dict, list[str]]:
    async def go():
        async with Server("http://fake:8080", transport=fake.transport()) as server:
            await server.connect()
            return await server.warm("prefix " * 100, n)
    info = asyncio.run(go())
    return info, [p for p, _ in fake.requests if p == "/completion" or p.startswith("/slots/")]


def test_warm_reads_once_and_restores_into_the_rest():
    info, calls = warm_with(FakeServer(slots=4), 4)
    assert info["method"] == "restore" and len(info["restore_s"]) == 3
    assert calls == ["/completion", "/slots/0", "/slots/1", "/slots/2", "/slots/3"]


def test_warm_falls_back_when_server_cannot_save_slots():
    info, calls = warm_with(FakeServer(slots=4, slot_save=False), 4)
    assert info["method"] == "process" and "slot-save-path" in info["fallback"]
    assert calls.count("/completion") == 4


def test_warm_reprocesses_slots_after_a_short_restore():
    info, calls = warm_with(FakeServer(slots=4, short_restore_on=2), 4)
    assert info["method"] == "mixed" and "slot 2 restored" in info["fallback"]
    # slot 1 restored fine; slots 2 and 3 read the prefix themselves
    assert calls.count("/completion") == 3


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
    assert meta["stages"]["round1"]["calls"] == 3, "a fully skipped stage keeps its first timing"
    assert meta["stages"]["cross"]["calls"] == 1 and meta["stages"]["cross"]["earlier"]["calls"] == 3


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


def chair_inputs(seats, words: int):
    long = "word " * words
    answers = {s.id: {f: {"quote": "Line 1", "point": long} for f in ("strength", "weakness", "delete", "question")}
               for s in seats}
    crosses = {s.id: {"missed": [{"label": "A", "point": long}], "wrong": []} for s in seats}
    labels = {chr(65 + i): s.id for i, s in enumerate(seats)}
    from council import prompts
    block = prompts.answers_block(sorted(labels.items()), answers)
    return block, crosses, labels


def big_work() -> Work:
    text = "\n".join(f"Line {i} of a long plan with plenty of detail in it." for i in range(800))
    return Work(title="Big", source="text", text=text, tokens=len(text) // 4,
                original_tokens=len(text) // 4, cut=False)


async def fit_chair(n_ctx: int, words: int):
    from council.review import fit_chairman
    seats, chair = council(load_cards())
    fake = FakeServer(slots=1, n_ctx=n_ctx)
    async with Server("http://fake:8080", transport=fake.transport()) as server:
        await server.connect()
        block, crosses, labels = chair_inputs(seats, words)
        w, stats = await fit_chairman(server, big_work(), chair, seats, block, crosses, labels)
        from council import prompts
        size = await server.count(await server.render(
            prompts.chair_messages(w, chair, seats, block, crosses, labels)))
        return w, stats, size


def test_chairman_keeps_the_work_whole_when_it_fits():
    w, stats, _ = asyncio.run(fit_chair(n_ctx=40000, words=20))
    assert not stats["work_cut"] and w.text == big_work().text


def test_chairman_trims_only_the_work_to_fit():
    w, stats, size = asyncio.run(fit_chair(n_ctx=14000, words=60))
    assert stats["work_cut"] and "The work was cut here" in w.text
    assert size + MAX_TOKENS["chairman"] <= 14000
    assert w.text.startswith("Line 0 of a long plan")


def test_chairman_refuses_when_answers_alone_overflow():
    with pytest.raises(StageError, match="answers alone"):
        asyncio.run(fit_chair(n_ctx=9000, words=120))


@pytest.mark.parametrize("failure, expect, status", [
    ("timeout", "ReadTimeout", None),
    ("http500", "HTTP 500: slot 3: failed to decode", 500),
])
def test_failed_calls_say_what_happened(tmp_path, failure, expect, status):
    fake = FakeServer(slots=2, chat_failure=failure)
    with pytest.raises(StageError) as err:
        asyncio.run(run_review(tmp_path, fake, ["attacker", "advocate"]))
    assert expect in str(err.value)
    run_dir = next(tmp_path.glob("*/"))
    errors = sorted((run_dir / "errors").glob("round1-*.json"))
    assert [e.name for e in errors] == ["round1-advocate.json", "round1-attacker.json"]
    rec = json.loads(errors[0].read_text())
    assert rec["message"] and expect in rec["message"] and rec["status"] == status
    meta = json.loads((run_dir / "run.json").read_text())
    assert meta["status"] == "incomplete"
    assert all(f["message"] for f in meta["stages"]["round1"]["failed"])


def test_stages_share_prefixes_so_later_stages_run_from_cache(tmp_path):
    import os

    fake = FakeServer(slots=2)
    asyncio.run(run_review(tmp_path, fake, ["attacker", "advocate", "realist"]))

    def render(body):
        return "".join(f"<|{m['role']}|>\n{m['content']}\n" for m in body["messages"])

    def kind(body):
        props = body["response_format"]["json_schema"]["schema"]["properties"]
        return "round1" if "strength" in props else "cross" if "missed" in props else "chair"

    by = {}
    for b in fake.chats():
        by.setdefault(kind(b), []).append(render(b))
    chair = by["chair"][0]
    for cross in by["cross"]:
        common = os.path.commonprefix([cross, chair])
        assert common.rstrip().endswith("</answers>"), "chairman must start with the cross-review's shared part"
    for r1 in by["round1"]:
        common = os.path.commonprefix([r1, by["cross"][0]])
        assert common.rstrip().endswith("</work>"), "cross-review must start with round one's shared part"
    # the key that de-anonymizes labels appears only after the shared block
    assert chair.index("<key>") > chair.index("</answers>")
    assert all("<key>" not in c for c in by["cross"])


def chair_answer(first_points, repaired_points):
    """A fake whose chairman writes first_points, and repaired_points when asked to fix them."""
    from .fake_server import fill

    def answer(body):
        schema = body["response_format"]["json_schema"]["schema"]
        out = fill(schema)
        if "singletons" in schema["properties"]:
            fixing = "## Fix the map" in body["messages"][-1]["content"]
            pts = repaired_points if fixing else first_points
            out["singletons"] = [{"seat": "A", "quote": "quote text", "point": p} for p in pts]
        return out
    return answer


def test_singletons_that_mention_other_seats_get_one_fix_call(tmp_path):
    fake = FakeServer(slots=2, answer=chair_answer(
        ["Seat A says the cache is fragile, whereas other seats trust it.", "The cut note hides scope."],
        ["The cache depends on one flag that nothing checks.", "The cut note hides scope."]))
    run_dir, meta, seats = asyncio.run(run_review(tmp_path, fake))
    chair_calls = [b for b in fake.chats() if "singletons" in b["response_format"]["json_schema"]["schema"]["properties"]]
    assert len(chair_calls) == 2
    fix = chair_calls[1]
    assert fix["messages"][:2] == chair_calls[0]["messages"], "the fix extends the first call, for the cache"
    assert fix["id_slot"] == json.loads((run_dir / "chairman.json").read_text())["result"]["slot"]
    assert "whereas" in fix["messages"][-1]["content"]
    final = json.loads((run_dir / "angle-map.json").read_text())
    assert [s["point"] for s in final["singletons"]][0] == "The cache depends on one flag that nothing checks."
    assert meta["checks"]["chairman"]["lone"] == {"first_map": 1, "repaired": True, "removed": []}
    text = report.render(run_dir)
    assert "The cache depends on one flag" in text and "whereas other seats" not in text
    assert "first map had 1 singletons that referred to other seats; a second call fixed 1." in text


def test_singletons_still_mentioning_other_seats_are_left_out(tmp_path):
    bad = "Unlike other seats, this one wants the bench gone."
    fake = FakeServer(slots=2, answer=chair_answer([bad, "Folders skip secrets."], [bad, "Folders skip secrets."]))
    run_dir, meta, _ = asyncio.run(run_review(tmp_path, fake))
    final = json.loads((run_dir / "angle-map.json").read_text())
    assert [s["point"] for s in final["singletons"]] == ["Folders skip secrets."]
    assert meta["checks"]["chairman"]["lone"]["removed"][0]["point"] == bad
    text = report.render(run_dir)
    assert bad not in text.split("## Round one")[0]
    assert "1 more was left out because it referred to other seats" in text
