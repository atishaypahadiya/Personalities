import re
import asyncio
import json

import httpx
import pytest

from council import llm, report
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
        # These tests count the round, cross and chairman calls; the facts check has its own tests.
        run_dir = new_run(tmp_path, work(), seats, chair, settings, seed=7, budget=6000, leads=False)
        meta = await review(server, run_dir, seats, chair, Progress(open("/dev/null", "w")))
    return run_dir, meta, seats


def test_the_facts_check_is_on_by_default(tmp_path):
    seats, chair = council(load_cards(), None)
    run_dir = new_run(tmp_path, work(), seats, chair, {}, seed=7, budget=6000)
    assert json.loads((run_dir / "run.json").read_text())["leads"] == {"on": True}
    for kind in ("question", "decision"):
        ask = Work("Q", "text", "Should I sign it?", 5, 5, False, about="", digest={"kind": kind, "version": 1})
        run_dir = new_run(tmp_path / kind, ask, seats, chair, {}, seed=7, budget=6000)
        assert json.loads((run_dir / "run.json").read_text())["leads"] == {"on": False}
    run_dir = new_run(tmp_path / "forced", ask, seats, chair, {}, seed=7, budget=6000, leads=True)
    assert json.loads((run_dir / "run.json").read_text())["leads"] == {"on": True}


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
    assert set(meta["checks"]["chairman"]["rules"]) == {"verdict", "agreed_few", "singleton_shared",
                                                        "clash_one_seat", "refs"}
    stored = meta["checks"]["chairman"]["rules"]
    assert ("Map checks: none broken." in text) == (not any(stored.values()))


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
            ids = schema["properties"]["dropped"]["items"]["properties"]["ids"]["items"]["enum"]
            out["singletons"] = [{"seat": "A", "quote": "quote text", "point": p, "ids": [ids[-1 - k]]}
                                 for k, p in enumerate(pts)]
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


def ids_answer(left_out_first, left_out_after_fix):
    """A fake chairman that puts every ID under dropped except the ones the
    given function picks out, before and after a fix call."""
    from .fake_server import fill

    def answer(body):
        schema = body["response_format"]["json_schema"]["schema"]
        out = fill(schema)
        if "dropped" in schema["properties"]:
            ids = schema["properties"]["dropped"]["items"]["properties"]["ids"]["items"]["enum"]
            fixing = "## Fix the map" in body["messages"][-1]["content"]
            gone = (left_out_after_fix if fixing else left_out_first)(ids)
            out.update(singletons=[], agreed=[], clashes=[],
                       dropped=[{"ids": [i for i in ids if i not in gone], "reason": "duplicate of another point"}])
        return out
    return answer


def test_every_point_has_an_id_the_chairman_sees(tmp_path):
    fake = FakeServer(slots=2)
    run_dir, meta, seats = asyncio.run(run_review(tmp_path, fake, ["attacker", "advocate", "realist"]))
    chair = next(b for b in fake.chats() if "dropped" in b["response_format"]["json_schema"]["schema"]["properties"])
    ids = chair["response_format"]["json_schema"]["schema"]["properties"]["dropped"]["items"]["properties"]["ids"]["items"]["enum"]
    advocate = next(lab for lab, sid in meta["labels"].items() if sid == "advocate")
    assert f"{advocate}-double-down" in ids and f"{advocate}-weakness" not in ids
    assert len([i for i in ids if "-n" not in i]) == 12  # four parts for each of three seats
    notes = [i for i in ids if "-n" in i]
    text = chair["messages"][-1]["content"]
    assert notes and all(f"[{i}]" in text for i in notes)
    crosses = [b for b in fake.chats() if "missed" in b["response_format"]["json_schema"]["schema"]["properties"]]
    assert not any("[A-n1]" in b["messages"][-1]["content"] for b in crosses), "cross-review prompts are unchanged"
    assert meta["checks"]["chairman"]["ids"]["missing"] == []
    assert len(fake.chats()) == 7  # no fix call when everything is placed


def is_map(body):
    return "dropped" in body["response_format"]["json_schema"]["schema"]["properties"]


def is_placement(body):
    return "placements" in body["response_format"]["json_schema"]["schema"]["properties"]


def test_points_left_out_get_one_placement_call(tmp_path):
    fake = FakeServer(slots=2, answer=ids_answer(lambda ids: ids[:3], lambda ids: []))
    run_dir, meta, _ = asyncio.run(run_review(tmp_path, fake, ["attacker", "advocate", "realist"]))
    maps, places = [b for b in fake.chats() if is_map(b)], [b for b in fake.chats() if is_placement(b)]
    assert len(maps) == 1 and len(places) == 1, "no whole-map fix call; one placement call"
    first3 = maps[0]["response_format"]["json_schema"]["schema"]["properties"]["dropped"]["items"]["properties"]["ids"]["items"]["enum"][:3]
    assert ", ".join(first3) in places[0]["messages"][-1]["content"]
    assert places[0]["messages"][:2] == maps[0]["messages"], "the placement call extends the cached first call"
    asked = places[0]["response_format"]["json_schema"]["schema"]["properties"]["placements"]["items"]["properties"]
    assert asked["id"]["enum"] == first3 and "dropped: fits no entry" in asked["to"]["enum"]
    ids = meta["checks"]["chairman"]["ids"]
    assert ids["missing_first"] == first3 and ids["missing"] == [] and ids["repaired"]
    assert ids["placement"]["asked"] == 3 and ids["placement"]["dropped"] == {"duplicate of another point": 3}
    text = report.render(run_dir)
    assert f"left 3 of {ids['total']} points in no section; after the fix call, 0 still were." in text
    assert "## Left out of the map" in text and "- Duplicate of another point: " in text


def test_points_the_placement_call_skips_are_recorded(tmp_path):
    from .fake_server import fill
    gaps = ids_answer(lambda ids: ids[:3], lambda ids: [])

    def answer(body):
        if is_placement(body):
            out = fill(body["response_format"]["json_schema"]["schema"])
            out["placements"][1]["id"] = out["placements"][0]["id"]  # one ID twice, one never
            return out
        return gaps(body)
    fake = FakeServer(slots=2, answer=answer)
    run_dir, meta, _ = asyncio.run(run_review(tmp_path, fake, ["attacker", "advocate", "realist"]))
    ids = meta["checks"]["chairman"]["ids"]
    assert len(ids["missing"]) == 1 and len(ids["placement"]["ignored"]) == 1
    assert sum(is_placement(b) for b in fake.chats()) == 1, "never more than one placement call"


def test_lone_points_get_a_fix_call_and_points_still_missing_a_placement_call(tmp_path):
    lone = chair_answer(["Seat B says the cache is fragile."], ["The cache is fragile."])
    gaps = ids_answer(lambda ids: ids[:2], lambda ids: ids[:1])

    def answer(body):
        out = gaps(body)
        if is_map(body):
            out["singletons"] = lone(body)["singletons"]
        return out
    fake = FakeServer(slots=2, answer=answer)
    run_dir, meta, _ = asyncio.run(run_review(tmp_path, fake, ["attacker", "advocate", "realist"]))
    maps = [b for b in fake.chats() if is_map(b)]
    assert len(maps) == 2 and sum(is_placement(b) for b in fake.chats()) == 1
    fix = maps[1]["messages"][-1]["content"]
    assert "refer to other seats" in fix and "appear nowhere" not in fix
    ch = meta["checks"]["chairman"]
    assert ch["lone"]["repaired"] and ch["ids"]["repaired"] and ch["ids"]["missing"] == []


def test_a_fix_that_forgets_dropped_groups_keeps_the_first_maps_groups(tmp_path):
    """The chairman, fixing a lone singleton, returned its whole map again and lost most of its dropped list."""
    from .fake_server import fill
    lone = chair_answer(["Seat B says the cache is fragile."], ["The cache is fragile."])

    def answer(body):
        schema = body["response_format"]["json_schema"]["schema"]
        out = fill(schema)
        if "dropped" in schema["properties"]:
            ids = schema["properties"]["dropped"]["items"]["properties"]["ids"]["items"]["enum"]
            out.update(singletons=[], agreed=[], clashes=[])
            if "## Fix the map" in body["messages"][-1]["content"]:
                out["dropped"] = [{"ids": ids[:2], "reason": "placed at last"}]
            else:
                out["singletons"] = lone(body)["singletons"]
                out["dropped"] = [{"ids": ids[2:], "reason": "set aside first"}]
        return out
    fake = FakeServer(slots=2, answer=answer)
    run_dir, meta, _ = asyncio.run(run_review(tmp_path, fake, ["attacker", "advocate", "realist"]))
    ids = meta["checks"]["chairman"]["ids"]
    assert ids["missing_first"] and ids["missing"] == []
    assert ids["carried_over"] == ids["total"] - 2
    final = json.loads((run_dir / "angle-map.json").read_text())
    assert [d["reason"] for d in final["dropped"]] == ["placed at last", "set aside first"]


def test_placements_merge_only_missing_ids_each_once_into_real_targets():
    from council.review import merge_placements
    m = {"singletons": [], "questions": [],
         "agreed": [{"point": "p", "ids": ["A-weakness"]}],
         "clashes": [{"about": "t", "sides": [{"seat": "A", "ids": ["A-delete"]}, {"seat": "B", "ids": ["B-delete"]}]}],
         "dropped": [{"ids": ["C-n1"], "reason": "duplicate of another point"}]}
    out, rec = merge_placements(m, [
        {"id": "B-weakness", "to": "agreed 1"},
        {"id": "C-weakness", "to": "clash 1, side 2"},
        {"id": "D-weakness", "to": "dropped: fits no entry"},
        {"id": "E-weakness", "to": "dropped: duplicate of another point"},
        {"id": "B-weakness", "to": "dropped: fits no entry"},   # placed already: first wins
        {"id": "A-weakness", "to": "agreed 1"},                  # wasn't missing
        {"id": "F-weakness", "to": "agreed 7"},                  # no such entry
    ], ["B-weakness", "C-weakness", "D-weakness", "E-weakness", "F-weakness"])
    assert out["agreed"][0]["ids"] == ["A-weakness", "B-weakness"]
    assert out["clashes"][0]["sides"][1]["ids"] == ["B-delete", "C-weakness"]
    assert {d["reason"]: d["ids"] for d in out["dropped"]} == {
        "duplicate of another point": ["C-n1", "E-weakness"], "fits no entry": ["D-weakness"]}
    assert rec["to_entry"] == 2 and rec["dropped"] == {"fits no entry": 1, "duplicate of another point": 1}
    assert len(rec["ignored"]) == 3
    assert m["agreed"][0]["ids"] == ["A-weakness"], "the map passed in is left as it was"


def test_each_point_is_kept_in_one_place_clash_then_agreed_then_singleton_then_dropped():
    from council.review import place_once, repeated
    m = {"clashes": [{"thing": "t", "sides": [{"seat": "A", "ids": ["A-weakness", "A-weakness"]},
                                                {"seat": "B", "ids": ["B-strength"]}]},
                     {"thing": "u", "sides": [{"seat": "C", "ids": ["A-weakness"]},   # already in a clash
                                              {"seat": "D", "ids": ["D-delete"]}]}],
         "agreed": [{"point": "p", "ids": ["B-strength", "C-weakness"]}, {"point": "q", "ids": ["C-weakness"]}],
         "singletons": [{"seat": "D", "point": "s", "ids": ["D-delete", "D-question"]},
                        {"seat": "E", "point": "only a repeat", "ids": ["C-weakness"]}],
         "questions": ["?"] * 3,
         "dropped": [{"ids": ["D-question", "E-n1"], "reason": "duplicate of another point"}]}
    out, moved = place_once(m)
    assert repeated(out) == []
    # the second clash lost a side, so it goes, and D-delete is free for the singleton below
    assert [c["thing"] for c in out["clashes"]] == ["t"]
    assert out["clashes"][0]["sides"][0]["ids"] == ["A-weakness"]
    assert [a["ids"] for a in out["agreed"]] == [["C-weakness"]]
    assert [s["ids"] for s in out["singletons"]] == [["D-delete", "D-question"]]
    assert out["dropped"] == [{"ids": ["E-n1"], "reason": "duplicate of another point"}]
    assert {(r["id"], r["from"]) for r in moved} >= {("B-strength", "agreed"), ("C-weakness", "singleton"),
                                                      ("D-question", "dropped")}


def test_unplaced_seat_points_and_cross_notes_are_recorded_apart():
    from council.review import split_missing
    all_ids = ["A-weakness", "A-question", "B-weakness", "A-n1", "B-n1", "B-n2"]
    d = split_missing(["A-question", "B-n2"], all_ids)
    assert d == {"seat_points": 3, "missing_seat": ["A-question"], "cross_notes": 3, "missing_cross": ["B-n2"]}


def test_endorsing_is_off_by_default(tmp_path):
    fake = FakeServer(slots=2)
    run_dir, meta, _ = asyncio.run(run_review(tmp_path, fake, ["attacker", "advocate", "realist"]))
    cross = [b for b in fake.chats() if "missed" in b["response_format"]["json_schema"]["schema"]["properties"]]
    assert cross and all("endorse" not in b["response_format"]["json_schema"]["schema"]["properties"] for b in cross)
    assert meta["endorse"] is False


def test_endorsements_name_other_seats_points_and_reach_the_chair_as_counts(tmp_path, monkeypatch):
    import council.review as rv
    monkeypatch.setattr(rv, "review_settings", lambda: {"endorse": True})
    fake = FakeServer(slots=2)
    run_dir, meta, seats = asyncio.run(run_review(tmp_path, fake, ["attacker", "advocate", "realist"]))
    assert meta["endorse"] is True
    labels = meta["labels"]
    for b in fake.chats():
        props = b["response_format"]["json_schema"]["schema"]["properties"]
        if "missed" not in props:
            continue
        own = next(lab for lab in labels if f"Your own round-one answer is {lab}." in b["messages"][-1]["content"])
        ids = props["endorse"]["items"]["enum"]
        assert ids and not any(i.startswith(f"{own}-") for i in ids), "never your own points"
        assert "endorse up to four points" in b["messages"][-1]["content"]
    chair = next(b for b in fake.chats() if "dropped" in b["response_format"]["json_schema"]["schema"]["properties"])
    text = chair["messages"][-1]["content"]
    block = text[text.index("<endorsements>"):text.index("</endorsements>")]
    assert re.search(r"\n[A-Z]-[a-z-]+: \d", block)
    assert not any(c.name in block for c in seats), "counts only, never who endorsed"


def test_missed_notes_dropped_as_overturned_go_back_to_be_placed():
    from council.review import unoverturn
    m = {"agreed": [], "clashes": [], "singletons": [],
         "dropped": [{"ids": ["A-n1", "B-weakness"], "reason": "overturned in cross-review"},
                     {"ids": ["C-n2"], "reason": "duplicate of another point"}]}
    out, taken = unoverturn(m, frozenset({"A-n1", "C-n2"}))
    assert taken == ["A-n1"]
    assert out["dropped"] == [{"ids": ["B-weakness"], "reason": "overturned in cross-review"},
                              {"ids": ["C-n2"], "reason": "duplicate of another point"}]
    assert m["dropped"][0]["ids"] == ["A-n1", "B-weakness"], "the map passed in is unchanged"


def test_placement_refuses_overturned_for_a_missed_note():
    from council.review import merge_placements
    m = {"agreed": [{"point": "x", "ids": ["A-weakness"]}], "clashes": [], "singletons": [], "dropped": []}
    placements = [{"id": "A-n1", "to": "dropped: overturned in cross-review"},
                  {"id": "B-n1", "to": "dropped: overturned in cross-review"},
                  {"id": "C-n1", "to": "agreed 1"}]
    out, rec = merge_placements(m, placements, ["A-n1", "B-n1", "C-n1"], frozenset({"A-n1", "C-n1"}))
    assert rec["ignored"] == [placements[0]] and rec["to_entry"] == 1
    assert out["dropped"] == [{"ids": ["B-n1"], "reason": "overturned in cross-review"}]
    assert out["agreed"][0]["ids"] == ["A-weakness", "C-n1"]


def test_the_placement_prompt_names_new_finds_only_when_there_are_some():
    from council import prompts
    cur = {"agreed": [], "clashes": [], "singletons": [], "dropped": []}
    with_new = prompts.place_messages([], cur, ["A-n1", "B-delete"], ["A-n1"])[-1]["content"]
    assert 'so "overturned in cross-review" is never true of them: A-n1.' in with_new
    assert "never true of them" not in prompts.place_messages([], cur, ["B-delete"])[-1]["content"]


def test_report_counts_the_seats_behind_agreed_points_and_lists_map_breaks(tmp_path):
    run_dir, meta, _ = asyncio.run(run_review(tmp_path, FakeServer(slots=4)))
    amap = json.loads((run_dir / "angle-map.json").read_text())
    labels = sorted(meta["labels"])
    amap["agreed"] = [{"point": "On balance the plan is thin.", "ids": [f"{labels[0]}-weakness", f"{labels[1]}-n1"]},
                      {"point": "The schedule slips.", "ids": [f"{lab}-weakness" for lab in labels[:6]]}]
    (run_dir / "angle-map.json").write_text(json.dumps(amap))
    # A run from before the checks were stored: the report counts them from the map.
    del meta["checks"]["chairman"]["rules"]
    (run_dir / "run.json").write_text(json.dumps(meta))
    text = report.render(run_dir)
    assert "; 2 of 11 seats)" in text and "; 6 of 11 seats)" in text
    assert "1 of these comes from half the seats or fewer" in text
    assert "lines with verdict wording: 1" in text and "agreed points from half the seats or fewer: 1" in text


def _warm(url, handler):
    async def go():
        async with Server(url, transport=httpx.MockTransport(handler)) as server:
            await server.connect()
            return await server.warm("x" * 4000, 3)
    return asyncio.run(go())


@pytest.mark.parametrize("url, kept", [("http://127.0.0.1:8080", False), ("http://[::1]:8080", False),
                                       ("http://0.0.0.0:8080", False), ("http://gpu-box:8080", True)])
def test_the_saved_prefix_is_deleted_only_after_every_restore_and_only_on_this_machine(tmp_path, monkeypatch,
                                                                                        url, kept):
    monkeypatch.setattr(llm, "STATE_DIR", tmp_path)
    saved = llm.slot_file(8080)
    saved.parent.mkdir(parents=True)
    saved.write_bytes(b"the work under review")
    fake, seen = FakeServer(slots=3), []

    def handler(request):
        if "action=restore" in str(request.url):
            seen.append(saved.exists())
        return fake.handler(request)
    w = _warm(url, handler)
    assert w["method"] == "restore" and seen == [True, True] and saved.exists() == kept


def test_the_saved_prefix_is_deleted_after_a_fallback_too(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "STATE_DIR", tmp_path)
    saved = llm.slot_file(8080)
    saved.parent.mkdir(parents=True)
    saved.write_bytes(b"the work under review")
    w = _warm("http://127.0.0.1:8080", FakeServer(slots=3, short_restore_on=2).handler)
    assert w["method"] == "mixed" and not saved.exists()


def test_a_prefix_that_cant_be_deleted_doesnt_fail_the_warm_up(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "STATE_DIR", tmp_path)

    tried = []

    def refuse(self, missing_ok=False):
        tried.append(self)
        raise PermissionError("owned by another user")
    monkeypatch.setattr(llm.Path, "unlink", refuse)
    assert _warm("http://127.0.0.1:8080", FakeServer(slots=3).handler)["method"] == "restore"
    assert tried == [llm.slot_file(8080)]


def test_a_verified_launch_says_which_folder_holds_the_saved_prefix(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "STATE_DIR", tmp_path)
    monkeypatch.setattr(llm, "listening_pids", lambda port: {1})
    first, last = tmp_path / "a", tmp_path / "b"
    for d in (first, last):
        d.mkdir()
        (d / llm.SLOT_FILE).write_bytes(b"the work under review")
    # serve.sh passes its own folder; one given after "--" comes later and is the one the server uses.
    llm.launch_record_path(8080).write_text(json.dumps(
        {"pid": 1, "argv": ["llama-server", "--slot-save-path", f"{first}/", "--slot-save-path", f"{last}/"]}))
    _warm("http://127.0.0.1:8080", FakeServer(slots=3).handler)
    assert (first / llm.SLOT_FILE).exists() and not (last / llm.SLOT_FILE).exists()


@pytest.mark.parametrize("host, local", [("localhost", True), ("127.0.0.2", True), ("::1", True),
                                         ("0.0.0.0", True), ("::", True), ("::ffff:127.0.0.1", True),
                                         ("192.168.1.5", False), ("gpu-box", False), (None, False)])
def test_which_hosts_count_as_this_machine(host, local):
    assert llm.is_local(host) == local


def test_the_server_is_sent_the_key_serve_sh_made_for_it(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "STATE_DIR", tmp_path)
    monkeypatch.delenv("COUNCIL_API_KEY", raising=False)
    fake, seen = FakeServer(slots=2), []

    def handler(request):
        seen.append(request.headers.get("authorization"))
        return fake.handler(request)

    async def go():
        async with Server("http://127.0.0.1:8080", transport=httpx.MockTransport(handler)) as server:
            llm.api_key_file(8080).write_text("first\n")
            await server.connect()
            # serve.sh restarted mid-run: the next call carries the new key.
            llm.api_key_file(8080).write_text("second\n")
            await server._get("/props")
    asyncio.run(go())
    assert seen[0] == "Bearer first" and seen[-1] == "Bearer second"


@pytest.mark.parametrize("url, env, key_file, expected", [
    ("http://127.0.0.1:8080", None, "k1", {"Authorization": "Bearer k1"}),
    ("http://127.0.0.1:8080", None, None, {}),
    ("http://gpu-box:8080", None, "k1", {}),
    ("http://gpu-box:8080", "k2", None, {"Authorization": "Bearer k2"}),
    ("http://127.0.0.1:8080", "k2", "k1", {"Authorization": "Bearer k2"}),
])
def test_which_key_is_sent(tmp_path, monkeypatch, url, env, key_file, expected):
    monkeypatch.setattr(llm, "STATE_DIR", tmp_path)
    if env:
        monkeypatch.setenv("COUNCIL_API_KEY", env)
    else:
        monkeypatch.delenv("COUNCIL_API_KEY", raising=False)
    if key_file:
        llm.api_key_file(8080).write_text(key_file + "\n")
    assert llm.auth_headers(url) == expected


def test_a_server_that_wants_a_key_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "STATE_DIR", tmp_path)
    monkeypatch.delenv("COUNCIL_API_KEY", raising=False)

    async def go():
        transport = httpx.MockTransport(lambda r: httpx.Response(401, json={"error": "Invalid API Key"}))
        async with Server("http://127.0.0.1:8080", transport=transport) as server:
            await server.connect()
    with pytest.raises(llm.ServerError, match="COUNCIL_API_KEY"):
        asyncio.run(go())


def test_a_key_refused_mid_run_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "STATE_DIR", tmp_path)
    monkeypatch.delenv("COUNCIL_API_KEY", raising=False)
    fake = FakeServer(slots=2)
    refused = []

    def handler(request):
        return httpx.Response(401, json={"error": "Invalid API Key"}) if refused else fake.handler(request)

    async def go():
        async with Server("http://127.0.0.1:8080", transport=httpx.MockTransport(handler)) as server:
            await server.connect()
            refused.append(True)
            await server._post("/v1/chat/completions", {"messages": []})
    with pytest.raises(llm.ServerError, match="wants an API key"):
        asyncio.run(go())
