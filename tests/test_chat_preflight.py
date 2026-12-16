"""The context pre-flight: slots, sources, the asking gate, project memory and the line every seat gets."""
import asyncio
import json
from datetime import date

import pytest

from council import forget, prompts
from council.chat import preflight as pf
from council.chat.projects import Projects, key_for
from council.inputs import Work

from .test_chat_web import DRAFT, Backend, go, new_chat, running, until_done

WORK = "A plan for hiring managers to read before the interview. It is a rough draft."
TODAY = date(2026, 12, 15)


def slot(value="", basis="unsure", quote="", options=()):
    return {"value": value, "basis": basis, "quote": quote, "options": list(options)}


def model(**over):
    out = {"kind": "plan", "owners_own": False, **{s: slot() for s in pf.SLOTS}}
    out.update(over)
    return out


def test_a_stated_slot_shows_its_source_and_a_made_up_quote_is_only_a_guess():
    ctx = pf.merge(model(for_whom=slot("hiring managers", "stated_in_work", "for hiring managers"),
                         goal=slot("land the job", "stated_in_work", "words the work never says")),
                   WORK, [], "README.md", {}, TODAY)
    assert ctx["slots"]["for_whom"] == {"value": "hiring managers", "basis": "stated", "source": "README.md",
                                        "quote": "for hiring managers"}
    assert ctx["slots"]["goal"]["basis"] == "guessed"


def test_the_chat_counts_as_a_source_only_for_what_it_says():
    lines = ["It's for my team at work"]
    ctx = pf.merge(model(for_whom=slot("my team", "stated_in_chat", "for my team"),
                         place=slot("the office", "stated_in_chat", "in the office")), WORK, lines, "x", {}, TODAY)
    assert ctx["slots"]["for_whom"]["source"] == "this chat"
    assert ctx["slots"]["place"]["basis"] == "guessed"


def test_your_remembered_answer_beats_a_guess_and_meets_the_work_as_a_question():
    mem = {"stage": {"value": "ready", "at": "2026-12-01T10:00:00+00:00"},
           "for_whom": {"value": "recruiters", "at": "2026-12-01T10:00:00+00:00"}}
    ctx = pf.merge(model(stage=slot("draft", "guessed"),
                         for_whom=slot("hiring managers", "stated_in_work", "for hiring managers")),
                   WORK, [], "README.md", mem, TODAY)
    assert ctx["slots"]["stage"] == {"value": "ready", "basis": "you", "source": "you, 1 Dec"}
    assert ctx["slots"]["for_whom"]["basis"] == "conflict" and ctx["slots"]["for_whom"]["was"] == "recruiters"


def test_a_quote_counts_only_as_two_or_more_whole_words():
    ctx = pf.merge(model(goal=slot("art", "stated_in_work", "art"), place=slot("x", "stated_in_work", "the interview")),
                   "Start the interview early.", [], "x", {}, TODAY)
    assert ctx["slots"]["goal"]["basis"] == "guessed" and ctx["slots"]["place"]["basis"] == "stated"


def test_an_answer_older_than_90_days_comes_back_as_still_true():
    mem = {"stage": {"value": "ready", "at": "2026-08-01T10:00:00+00:00"}}
    ctx = pf.merge(model(), WORK, [], "x", mem, TODAY)
    s = ctx["slots"]["stage"]
    assert s["basis"] == "unknown" and s["guess"] == "ready" and "still true?" in s["source"]
    assert pf.questions(ctx)[1] == {"slot": "stage", "ask": pf.QUESTIONS["stage"], "options": pf.STAGES,
                                    "guess": "ready", "still": True}
    assert next(p for p in pf.parts(ctx) if p["slot"] == "stage")["text"] == "Stage: ready?"


def test_a_want_you_gave_is_remembered_but_one_you_just_wrote_wins():
    mem = {"want": {"value": "whether to ship", "at": "2026-12-14T10:00:00+00:00"}}
    assert pf.merge(model(), WORK, [], "x", mem, TODAY)["slots"]["want"]["basis"] == "you"
    wrote = pf.merge(model(want=slot("is it too long", "stated_in_chat", "is it too long")), WORK,
                     ["is it too long?"], "x", mem, TODAY)["slots"]["want"]
    assert wrote["basis"] == "stated" and wrote["value"] == "is it too long"


def test_want_counts_only_in_the_owners_words_and_the_prompt_gives_none_of_its_own():
    guessed = pf.merge(model(want=slot("whether to cut prices", "guessed")), WORK, [], "x", {}, TODAY)
    assert guessed["slots"]["want"] == {"value": "", "basis": "unknown", "guess": "whether to cut prices"}
    assert "such as" not in pf.PROMPT and "free tier" not in pf.PROMPT


def test_a_guess_whose_words_are_in_the_input_is_quoted():
    ctx = pf.merge(model(for_whom=slot("hiring managers", "guessed"), goal=slot("a rough draft", "guessed"),
                         scale=slot("two people", "guessed")),
                   WORK, ["it's for two people"], "README.md", {}, TODAY)
    assert ctx["slots"]["for_whom"] == {"value": "hiring managers", "basis": "stated", "source": "README.md",
                                        "quote": "A plan for hiring managers to read before the interview."}
    assert ctx["slots"]["scale"]["source"] == "this chat"
    assert ctx["slots"]["goal"]["basis"] == "stated"
    made_up = pf.merge(model(for_whom=slot("hiring managers", "stated_in_work", "for recruiters only")),
                       WORK, [], "README.md", {}, TODAY)
    assert made_up["slots"]["for_whom"]["quote"] == "A plan for hiring managers to read before the interview."


def test_a_want_is_the_owners_quoted_words_not_the_models_paraphrase():
    ctx = pf.merge(model(want=slot("is the closing time right", "stated_in_chat", "Is closing at two too early")),
                   WORK, ["Is closing at two too early for the office crowd?"], "x", {}, TODAY)
    assert ctx["slots"]["want"]["value"] == "Is closing at two too early"


def test_a_stage_outside_the_four_is_unsure():
    ctx = pf.merge(model(stage=slot("rough", "guessed")), WORK, [], "x", {}, TODAY)
    assert ctx["slots"]["stage"] == {"value": "", "basis": "unknown"}
    found = pf.merge(model(stage=slot("rough draft", "guessed")), WORK, [], "x", {}, TODAY)
    assert found["slots"]["stage"] == {"value": "", "basis": "unknown"}


def test_the_gate_asks_at_most_three_in_a_fixed_order_and_only_what_matters():
    product = pf.merge(model(kind="product"), WORK, [], "x", {}, TODAY)
    assert [q["slot"] for q in pf.questions(product)] == ["want", "stage", "for_whom"]
    asked = ["critique of the plan please"]
    said = slot("critique of the plan", "stated_in_chat", "critique of the plan")
    known = pf.merge(model(kind="product", want=said, stage=slot("draft", "guessed")), WORK, asked, "x", {}, TODAY)
    qs = pf.questions(known)
    assert [q["slot"] for q in qs] == ["stage", "for_whom", "scale"] and qs[0]["guess"] == "draft"
    answered = {n: {"value": v, "at": "2026-12-14T10:00:00+00:00"} for n, v in (("stage", "draft"), ("for_whom", "me"))}
    again = pf.merge(model(kind="product", want=said, stage=slot("draft", "guessed")), WORK, asked, "x", answered,
                     TODAY)
    assert [q["slot"] for q in pf.questions(again)] == ["scale", "place"]
    own_plan = pf.merge(model(owners_own=True, want=said, stage=slot("draft", "guessed"),
                              for_whom=slot("my team", "guessed")), WORK, asked, "x",
                        {"stage": answered["stage"]}, TODAY)
    assert pf.questions(own_plan) == []
    assert pf.questions(product)[0]["options"] == pf.WANTS


def test_the_seat_line_marks_guesses_and_unknowns_and_leaves_sources_out():
    ctx = pf.merge(model(kind="product", for_whom=slot("hiring managers", "stated_in_work", "for hiring managers"),
                         stage=slot("draft", "guessed"), want=slot("critique of the opening", "guessed")),
                   WORK, [], "README.md", {}, TODAY)
    assert pf.seat_line(ctx) == ("For hiring managers · Stage: draft (guessed) · Want: ? · Constraints: none stated"
                                 " · Place: ? · Scale: ?")
    assert [p["source"] for p in pf.parts(ctx)][:2] == ["README.md", "guessed"]


def test_the_owners_correction():
    ctx = pf.merge(model(stage=slot("draft", "unsure")), WORK, [], "x", {}, TODAY)
    set_ = pf.set_slot(ctx, "stage", "live", TODAY)["slots"]["stage"]
    assert set_ == {"value": "live", "basis": "you", "source": "you, 15 Dec"}
    assert pf.set_slot(ctx, "stage", "  ")["slots"]["stage"]["basis"] == "unknown"


def test_a_bare_kind_of_review_never_becomes_the_pinned_title():
    assert pf.title(pf.merge(model(want=slot("critique", "guessed")), WORK, [], "x", {}, TODAY)) == ""
    asked = pf.merge(model(want=slot("whether to cut the free tier", "stated_in_chat", "whether to cut the free tier")),
                     WORK, ["whether to cut the free tier?"], "x", {}, TODAY)
    assert pf.title(asked) == "whether to cut the free tier"


def test_an_unpinned_work_block_is_what_it_always_was_and_a_pinned_one_invites_one_line():
    w = Work("T", "text", "body", 1, 1, False, about="a plan")
    assert prompts.work_block(w) == '<work title="T">\nWhat this is: a plan\n\nbody\n</work>'
    pinned = prompts.work_block(Work("T", "text", "body", 1, 1, False, about="For me · Stage: ?", pinned=True))
    assert pinned == f'<work title="T">\nWhat this is: For me · Stage: ?\n{prompts.PINNED}\n\nbody\n</work>'


def test_projects_are_keyed_by_domain_else_the_chat(tmp_path):
    assert key_for("https://www.example.com/pricing", False, "c1") == "example.com"
    assert key_for("https://github.com/me/tool/blob/main/README.md", False, "c1") == "github.com/me/tool"
    assert key_for("https://docs.google.com/document/d/abc/edit", False, "c1") == "docs.google.com/document/d/abc"
    assert key_for("https://example.com", True, "c1") == "chat-c1"
    assert key_for("/x/README.md", False, "c1") == "chat-c1"
    p = Projects(tmp_path)
    p.remember("example.com", "stage", "live")
    assert p.read("example.com")["stage"]["value"] == "live"
    p.forget("example.com", "stage")
    assert p.read("example.com") == {}
    (tmp_path / "projects" / "broken.json").write_text("{")
    assert p.read("broken") == {}


def test_forget_never_takes_the_projects_folder_for_a_run(tmp_path):
    runs = tmp_path / "runs"
    (runs / "projects").mkdir(parents=True)
    with pytest.raises(ValueError, match="not a run folder"):
        forget._check("projects", runs, runs.resolve(), [], {})


def fills(backend):
    return backend.fills


def test_the_line_is_filled_once_and_read_back_after(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, backend, _):
            cid = new_chat(app, DRAFT)
            first = (await client.post("/api/context", json={"chat": cid})).json()
            again = (await client.post("/api/context", json={"chat": cid})).json()
            assert first == again and fills(backend) == 1
            assert first["about"] == 0 and [p["slot"] for p in first["parts"]][0] == "for_whom"
            assert [q["slot"] for q in first["questions"]] == ["want", "stage", "for_whom"]
    go(body())


def test_a_correction_is_remembered_for_the_project_want_included(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, backend, _):
            cid = new_chat(app, DRAFT)
            await client.post("/api/context", json={"chat": cid})
            r = (await client.post("/api/context/set", json={"chat": cid, "about": 0, "slot": "stage",
                                                              "value": "napkin"})).json()
            assert "Stage: napkin" in [p["text"] for p in r["parts"]]
            assert "stage" not in [q["slot"] for q in r["questions"]]
            await client.post("/api/context/set", json={"chat": cid, "about": 0, "slot": "want", "value": "why?"})
            saved = json.loads((app.runs / "projects" / f"chat-{cid}.json").read_text())["slots"]
            assert saved["stage"]["value"] == "napkin" and saved["want"]["value"] == "why?"
            r = (await client.post("/api/context/set", json={"chat": cid, "about": 0, "slot": "stage",
                                                              "action": "forget"})).json()
            assert "Stage: ?" in [p["text"] for p in r["parts"]]
            assert "stage" not in json.loads((app.runs / "projects" / f"chat-{cid}.json").read_text())["slots"]
            bad = await client.post("/api/context/set", json={"chat": cid, "about": 0, "slot": "colour", "value": "x"})
            assert bad.status_code == 400
    go(body())


def test_every_seat_gets_the_settled_line_and_the_run_keeps_it(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, backend, _):
            cid = new_chat(app, DRAFT)
            await client.post("/api/context", json={"chat": cid})
            await client.post("/api/context/set", json={"chat": cid, "about": 0, "slot": "stage", "value": "napkin"})
            run = (await client.post("/api/panel", json={"chat": cid, "about": 0, "size": "quick"})).json()["run"]
            await until_done(client, run)
            meta = json.loads((app.runs / run / "run.json").read_text())
            assert meta["pinned"] is True and "Stage: napkin" in meta["about"]
            assert "(guessed)" in meta["about"] and "Scale: ?" in meta["about"]
            assert "Stage: napkin" in [p["text"] for p in meta["context"]["parts"]]
            with_work = [json.dumps(b["messages"]) for b in backend.fake.chats()
                         if "What this is:" in json.dumps(b["messages"])]
            assert with_work and all(json.dumps(prompts.PINNED)[1:-1] in m for m in with_work)
            info = (await client.get(f"/api/run?run={run}")).json()
            assert info["context"]["parts"] == meta["context"]["parts"]
    go(body())


def test_panel_this_with_no_line_fills_one_with_guesses_first(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, backend, _):
            cid = new_chat(app, DRAFT)
            run = (await client.post("/api/panel", json={"chat": cid, "size": "quick"})).json()["run"]
            await until_done(client, run)
            assert fills(backend) == 1
            assert json.loads((app.runs / run / "run.json").read_text())["pinned"] is True
            assert [e["type"] for e in app.chats.load(cid) if e.get("type")] == ["context", "panel"]
    go(body())


def test_a_new_chat_on_the_same_site_starts_from_your_answers(tmp_path, monkeypatch):
    async def page(server, arg, typed):
        return Work("Plan", arg, "A plan for a bakery on one street.", 10, 10, False)

    monkeypatch.setattr("council.chat.web.read_work", page)

    async def body():
        async with running(tmp_path) as (app, client, backend, _):
            a = new_chat(app, "https://example.com/plan")
            b = new_chat(app, "https://example.com/plan")
            await client.post("/api/context", json={"chat": a})
            await client.post("/api/context/set", json={"chat": a, "about": 0, "slot": "for_whom", "value": "bakers"})
            r = (await client.post("/api/context", json={"chat": b})).json()
            part = next(p for p in r["parts"] if p["slot"] == "for_whom")
            assert part["text"] == "For bakers" and part["source"].startswith("you, ")
    go(body())


def test_the_chat_list_is_titled_by_the_settled_question(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, backend, _):
            cid = new_chat(app, DRAFT)
            await client.post("/api/context", json={"chat": cid})
            assert (await client.get("/api/chats")).json()["chats"][0]["title"] == "A plan to open a small bakery."
            await client.post("/api/context/set", json={"chat": cid, "about": 0, "slot": "want",
                                                         "value": "Is nine too late to sell bread"})
            assert (await client.get("/api/chats")).json()["chats"][0]["title"] == "Is nine too late to sell bread"
    go(body())


def test_forgetting_a_chat_forgets_its_answers(tmp_path):
    runs = tmp_path / "runs"
    from council.chat.store import Chats
    cid = Chats(runs).new()
    Projects(runs).remember(f"chat-{cid}", "stage", "draft")
    memory = runs / "projects" / f"chat-{cid}.json"
    files, _ = forget.chat_files(runs, [cid], False, [])
    list(forget.forget(files, [], dry_run=False))
    assert not memory.exists()
    Projects(runs).remember("chat-gone", "stage", "draft")
    orphans, _ = forget.chat_files(runs, [], True, [])
    assert runs / "projects" / "chat-gone.json" in orphans


def test_saying_a_stale_answer_is_still_true_dates_it_again(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, backend, _):
            cid = new_chat(app, DRAFT)
            app.projects._write(f"chat-{cid}", {"stage": {"value": "ready", "at": "2026-01-01T10:00:00+00:00"}})
            r = (await client.post("/api/context", json={"chat": cid})).json()
            assert next(q for q in r["questions"] if q["slot"] == "stage")["still"] is True
            r = (await client.post("/api/context/set", json={"chat": cid, "about": 0, "slot": "stage",
                                                              "action": "guess"})).json()
            assert next(p for p in r["parts"] if p["slot"] == "stage")["source"].startswith("you, ")
            assert not app.projects.read(f"chat-{cid}")["stage"]["at"].startswith("2026-01-01")
    go(body())


def test_two_asks_for_the_same_line_read_it_once_and_a_running_panel_defers_it(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, backend, _):
            cid = new_chat(app, DRAFT)
            a, b = await asyncio.gather(client.post("/api/context", json={"chat": cid}),
                                        client.post("/api/context", json={"chat": cid}))
            assert a.json() == b.json() and fills(backend) == 1
            assert sum(e.get("type") == "context" for e in app.chats.load(cid)) == 1
            other = new_chat(app, DRAFT)
            app.panel = "some-run"
            r = await client.post("/api/context", json={"chat": other})
            assert r.status_code == 409 and fills(backend) == 1
            app.panel = None
            assert (await client.post("/api/context", json={"chat": cid, "about": 9})).status_code == 400
    go(body())


def test_the_fill_reads_the_owners_words_not_the_notes_above_them(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, backend, _):
            cid = new_chat(app, DRAFT)
            await client.post("/api/context", json={"chat": cid})
            sent = backend.fill_bodies[0]["messages"][-1]["content"]
            assert "We bake bread at dawn" in sent and "Numbers, dates and times" not in sent
    go(body())


def test_an_old_answer_the_work_still_states_is_not_asked_again():
    mem = {"for_whom": {"value": "Hiring managers", "at": "2026-01-01T10:00:00+00:00"},
           "goal": {"value": "a raise", "at": "2026-01-01T10:00:00+00:00"}}
    ctx = pf.merge(model(for_whom=slot("hiring managers", "stated_in_work", "for hiring managers"),
                         goal=slot("land the job", "guessed")), WORK, [], "README.md", mem, TODAY)
    assert ctx["slots"]["for_whom"]["basis"] == "stated"
    assert ctx["slots"]["goal"]["basis"] == "unknown" and ctx["slots"]["goal"]["guess"] == "a raise"


def test_a_pages_notes_stay_out_of_the_fill_too(tmp_path, monkeypatch):
    async def page(server, arg, typed):
        return Work("Plan", arg, "Page: example.com\nWords: 9\n\n## Page text\n\nA bakery on one street.", 10, 10, False)

    monkeypatch.setattr("council.chat.web.read_work", page)

    async def body():
        async with running(tmp_path) as (app, client, backend, _):
            cid = new_chat(app, "https://example.com/plan")
            await client.post("/api/context", json={"chat": cid})
            sent = backend.fill_bodies[0]["messages"][-1]["content"]
            assert "A bakery on one street." in sent and "Words: 9" not in sent
    go(body())


def test_when_the_work_contradicts_your_answer_both_show_and_it_asks_first():
    mem = {"for_whom": {"value": "hiring managers", "at": "2026-12-15T10:00:00+00:00"}}
    work = "A pitch for investors who fund small tools."
    ctx = pf.merge(model(for_whom=slot("investors", "stated_in_work", "for investors who fund")),
                   work, [], "pitch.md", mem, TODAY)
    part = next(p for p in pf.parts(ctx) if p["slot"] == "for_whom")
    assert part == {"slot": "for_whom", "text": "For investors", "source": "pitch.md", "basis": "conflict",
                    "was": "hiring managers", "was_source": "you, 15 Dec"}
    q = pf.questions(ctx)[0]
    assert q["slot"] == "for_whom" and q["options"] == ["investors", "hiring managers"] and q["conflict"]
    assert "For investors (the owner earlier said hiring managers)" in pf.seat_line(ctx)
    kept = {"for_whom": {**mem["for_whom"], "over": "investors"}}
    again = pf.merge(model(for_whom=slot("investors", "stated_in_work", "for investors who fund")),
                     work, [], "pitch.md", kept, TODAY)
    assert again["slots"]["for_whom"]["basis"] == "you" and not any(x.get("conflict") for x in pf.questions(again))


def test_a_conflict_is_asked_once_whichever_way_you_answer(tmp_path, monkeypatch):
    said = {"value": "investors"}

    async def fake_model(server, text, lines):
        return model(for_whom=slot(said["value"], "stated_in_work", "for investors who fund"),
                     want=slot("critique", "guessed"), stage=slot("draft", "guessed"))

    monkeypatch.setattr(pf, "ask_model", fake_model)

    async def body():
        async with running(tmp_path) as (app, client, backend, _):
            cid = new_chat(app, "A pitch for investors who fund small tools.")
            app.projects.remember(f"chat-{cid}", "for_whom", "hiring managers")
            r = (await client.post("/api/context", json={"chat": cid})).json()
            assert r["questions"][0]["conflict"] is True
            await client.post("/api/context/set", json={"chat": cid, "about": 0, "slot": "for_whom",
                                                         "value": "hiring managers"})
            assert app.projects.read(f"chat-{cid}")["for_whom"]["over"] == "investors"
            app.chats.append(cid, {"role": "owner", "text": "A pitch for investors who fund small tools, v2.",
                                   "at": "2026-12-15T11:00:00+00:00"})
            r = (await client.post("/api/context", json={"chat": cid})).json()
            assert not any(q.get("conflict") for q in r["questions"])
            part = next(p for p in r["parts"] if p["slot"] == "for_whom")
            assert part["text"] == "For hiring managers" and "was" not in part
    go(body())


def test_conflicts_come_first_and_the_cap_still_holds():
    mem = {n: {"value": "old " + n, "at": "2026-12-15T10:00:00+00:00"} for n in ("for_whom", "goal", "place", "scale")}
    work = "for new readers, to win them over, on the high street, for thousands"
    m = model(kind="product", for_whom=slot("new readers", "stated_in_work", "for new readers"),
              goal=slot("win them over", "stated_in_work", "to win them over"),
              place=slot("high street", "stated_in_work", "the high street"),
              scale=slot("thousands", "stated_in_work", "for thousands"))
    qs = pf.questions(pf.merge(m, work, [], "x", mem, TODAY))
    assert len(qs) == 3 and all(q.get("conflict") for q in qs)


def test_a_stale_answer_the_work_contradicts_is_a_conflict_and_a_restyled_value_is_not():
    old = {"for_whom": {"value": "recruiters", "at": "2026-01-01T10:00:00+00:00"}}
    ctx = pf.merge(model(for_whom=slot("hiring managers", "stated_in_work", "for hiring managers")),
                   WORK, [], "README.md", old, TODAY)
    assert ctx["slots"]["for_whom"]["basis"] == "conflict" and ctx["slots"]["for_whom"]["was_source"] == "you, 1 Jan"
    same = {"for_whom": {"value": "Hiring managers.", "at": "2026-12-14T10:00:00+00:00"}}
    ctx = pf.merge(model(for_whom=slot("hiring managers", "stated_in_work", "for hiring managers")),
                   WORK, [], "README.md", same, TODAY)
    assert ctx["slots"]["for_whom"]["basis"] == "you"


def test_a_typed_answer_to_a_conflict_is_kept_and_not_asked_again(tmp_path, monkeypatch):
    async def fake_model(server, text, lines):
        return model(for_whom=slot("investors", "stated_in_work", "for investors who fund"),
                     want=slot("critique", "guessed"), stage=slot("draft", "guessed"))

    monkeypatch.setattr(pf, "ask_model", fake_model)

    async def body():
        async with running(tmp_path) as (app, client, backend, _):
            cid = new_chat(app, "A pitch for investors who fund small tools.")
            app.projects.remember(f"chat-{cid}", "for_whom", "hiring managers")
            await client.post("/api/context", json={"chat": cid})
            await client.post("/api/context/set", json={"chat": cid, "about": 0, "slot": "for_whom",
                                                         "value": "angel investors"})
            saved = app.projects.read(f"chat-{cid}")["for_whom"]
            assert saved["value"] == "angel investors" and saved["over"] == "investors"
            app.chats.append(cid, {"role": "owner", "text": "v2 of the pitch for investors who fund small tools.",
                                   "at": "2026-12-15T11:00:00+00:00"})
            r = (await client.post("/api/context", json={"chat": cid})).json()
            assert not any(q.get("conflict") for q in r["questions"])
    go(body())


def test_taking_the_guess_answers_it_for_the_project(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, backend, _):
            cid = new_chat(app, DRAFT)
            r = (await client.post("/api/context", json={"chat": cid})).json()
            assert r["questions"][1]["slot"] == "stage" and r["questions"][1]["guess"] == "draft"
            r = (await client.post("/api/context/set", json={"chat": cid, "about": 0, "slot": "stage",
                                                              "action": "guess"})).json()
            assert "stage" not in [q["slot"] for q in r["questions"]]
            assert app.projects.read(f"chat-{cid}")["stage"]["value"] == "draft"
            app.chats.append(cid, {"role": "owner", "text": DRAFT + " Second version.",
                                   "at": "2026-12-15T11:00:00+00:00"})
            r = (await client.post("/api/context", json={"chat": cid})).json()
            assert "stage" not in [q["slot"] for q in r["questions"]]
    go(body())


def test_taking_a_guess_that_isnt_there_changes_nothing(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, backend, _):
            cid = new_chat(app, DRAFT)
            await client.post("/api/context", json={"chat": cid})
            app.projects.remember(f"chat-{cid}", "constraints", "two weeks")
            await client.post("/api/context/set", json={"chat": cid, "about": 0, "slot": "constraints",
                                                         "action": "guess"})
            assert app.projects.read(f"chat-{cid}")["constraints"]["value"] == "two weeks"
    go(body())


STUDIO = ("I want to add a weekly twenty-minute decision review to my two-person design studio. Every Friday we each "
          "write down one decision we made that week, what we expected to happen, and what we would check a month "
          "later to see if it was right. We keep it in a shared doc and reread the old entries before writing new "
          "ones. The goal is to catch the decisions we keep getting wrong, without turning Fridays into meetings.")
README = ("A council of reviewers that runs on your own machine. Give it a README, a page,\na plan or a folder, and "
          "simulated reviewers read it on one local model: a skeptic, an\nattacker, an outsider, a simplicity "
          "maximalist and others.")


def test_constraints_are_never_guessed_only_quoted_or_yours():
    guessed = pf.merge(model(constraints=slot("two weeks, no budget", "guessed")), WORK, [], "x", {}, TODAY)
    assert guessed["slots"]["constraints"] == {"value": "", "basis": "none"}
    assert "Constraints: none stated" in pf.seat_line(guessed)
    assert "constraints" not in [q["slot"] for q in pf.questions(guessed)]
    yours = pf.merge(model(constraints=slot("two weeks", "guessed")), WORK, [], "x",
                     {"constraints": {"value": "before Friday", "at": "2026-12-14T10:00:00+00:00"}}, TODAY)
    assert yours["slots"]["constraints"]["value"] == "before Friday"


def test_a_reworded_part_counts_as_quoted_when_one_sentence_holds_most_of_its_words():
    ctx = pf.merge(model(constraints=slot("weekly twenty-minute, no meetings", "guessed")), STUDIO, [], "x", {}, TODAY)
    c = ctx["slots"]["constraints"]
    assert c["basis"] == "stated" and c["quote"].startswith("I want to add a weekly twenty-minute decision review")


def test_a_reworded_part_the_input_doesnt_say_stays_a_guess():
    # Only "council" and "reviewers" are there; "finding flaws in documents" is the model's reading.
    goal = slot("to simulate a council of reviewers finding flaws in documents", "guessed")
    ctx = pf.merge(model(goal=goal), README, [], "README.md", {}, TODAY)
    assert ctx["slots"]["goal"]["basis"] == "guessed"
    assert pf.sentence_for("simulated reviewers read it on one local model", README).startswith(
        "Give it a README, a page, a plan or a folder, and simulated reviewers")


def test_wrapped_lines_are_one_sentence_and_the_best_sentence_wins():
    text = ("Intro line.\n- first point about bread\n\nThe shop sells bread\nand coffee to commuters. "
            "Commuters buy bread.")
    assert pf.sentences(text) == ["Intro line.", "- first point about bread",
                                  "The shop sells bread and coffee to commuters.", "Commuters buy bread."]
    assert pf.sentence_for("coffee and bread for commuters", text) == "The shop sells bread and coffee to commuters."
    assert pf.sentence_for("a plan for users", "This plan helps users.") == ""


def test_a_long_quoted_want_keeps_the_clause_that_asks_it():
    long = ("We have run the stall for two summers with steady sales, and I keep wondering whether "
            "closing at two is too early for the office crowd")
    ctx = pf.merge(model(want=slot("closing at two too early", "stated_in_chat", long)), WORK, [long + "?"], "x", {},
                   TODAY)
    assert ctx["slots"]["want"]["value"] == "and I keep wondering whether closing at two is too early for the office"


def test_your_answer_fills_a_none_stated_constraint_and_is_remembered(tmp_path):
    async def body():
        async with running(tmp_path) as (app, client, backend, _):
            cid = new_chat(app, DRAFT)
            r = (await client.post("/api/context", json={"chat": cid})).json()
            assert "Constraints: none stated" in [p["text"] for p in r["parts"]]
            r = (await client.post("/api/context/set", json={"chat": cid, "about": 0, "slot": "constraints",
                                                              "value": "open by May"})).json()
            assert "Constraints: open by May" in [p["text"] for p in r["parts"]]
            assert app.projects.read(f"chat-{cid}")["constraints"]["value"] == "open by May"
    go(body())
