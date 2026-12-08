import asyncio
import json
import re
from pathlib import Path

import pytest

from council import cli, leads, prompts, recruiter
from council.cards import CardError, council, load_cards
from council.inputs import Work, load, load_ask
from council.llm import CallError
from council.recruiter import RecruitError

ASKS = Path(__file__).parent / "fixtures" / "recruiter"
SECTIONS = ("Your job here", "Who you are", "What you love", "What you hate", "How you talk",
            "Your blind spot", "A line you'd say", "Where you look first", "How you ask",
            "Phrases you never use")


def core():
    return council(load_cards(), list(recruiter.CORE))[0]


def work(text="A lease for a flat.", source="question"):
    """A question with no file by default, where every core seat but the advocate may be dropped."""
    return Work("Lease", source, text, 10, 10, False, about="a lease I'm about to sign")


def fit(text: str, heading: str) -> str:
    """Under the section's cap, as the grammar would hold a real answer."""
    cap = recruiter.SECTION_CHARS[heading] - 1
    return text if len(text) < cap else text[:cap - 1].rsplit(" ", 1)[0]


def fields(role: str, sections=SECTIONS) -> dict:
    return {s: fit(f"You are {role}, and this is what you have lived through. " * 3, s) for s in sections}


def body(role: str, sections=SECTIONS) -> str:
    return recruiter.card_body(fields(role, sections))


def person(n: int, leans: str = "for") -> dict:
    return {"role": f"person number {n} with a distinct stake {'x' * n}",
            "stake": f"they pay for it with {'w' * n}", "notice": f"the fees {'y' * n}", "leans": leans}


class Model:
    """Answers the propose call with `proposals` in turn and each write call with a card,
    or with `bad` for the roles listed there."""

    def __init__(self, proposals, bad=(), bad_twice=(), facts=()):
        self.proposals = list(proposals)
        self.facts = [{"about": f"fact {i}", "value": v, "quote": q, "one_of_several": False}
                      for i, (v, q) in enumerate(facts)]
        self.bad, self.bad_twice = set(bad), set(bad_twice)
        self.writes: dict[str, int] = {}
        self.messages: list[list[dict]] = []
        self.schemas: list[dict] = []
        self.shortens: list[str] = []

    async def __call__(self, messages, schema, max_tokens, temperature):
        self.messages.append(messages)
        self.schemas.append(schema)
        if "recruits" in schema["properties"]:
            return self.proposals.pop(0)
        if schema is recruiter.REPLACE_SCHEMA:
            self.replacements = getattr(self, "replacements", 0) + 1
            return person(6 + self.replacements)
        if "facts" in schema["properties"]:
            return {"facts": self.facts}
        if set(schema["properties"]) == {"name"}:
            return {"name": "The Short Name"}
        text = messages[0]["content"] if isinstance(messages[0]["content"], str) else \
            " ".join(p.get("text", "") for p in messages[0]["content"])
        role = text.split("- role: ", 1)[1].split("\n", 1)[0]
        if set(schema["properties"]) == {"sections"}:
            self.shortens.append(role)
            return {"sections": fields(role)}
        n = self.writes[role] = self.writes.get(role, 0) + 1
        broken = role in self.bad_twice or (role in self.bad and n == 1)
        sections = SECTIONS[:-1] if broken else SECTIONS
        return {"name": f"The {role.split()[2].title()} {role.split()[-1][:3].title()}", "sections": fields(role, sections)}


def proposal(n_people=3, drop=(), downside="", against=()):
    return {"drop": [{"seat": s, "reason": f"{s}: nothing for it here"} for s in drop], "downside": downside,
            "recruits": [person(i + 1, "against" if i in against else "for") for i in range(n_people)]}


def run(model, w=None):
    return asyncio.run(recruiter.recruit(model, w or work(), core()))


def test_a_panel_is_six_to_eight_with_the_advocate_and_two_recruited():
    for n_people, drop in [(2, ()), (4, ()), (3, ("auditor",)), (4, ("auditor", "outsider"))]:
        panel = run(Model([proposal(n_people, drop)]))
        ids = [c.id for c in panel.seats]
        assert 6 <= len(ids) <= 8 and "advocate" in ids
        assert len(panel.recruited) >= 2
        assert set(panel.dropped) == set(drop) and not set(drop) & set(ids)


def test_too_many_recruits_are_trimmed_to_eight_seats():
    panel = run(Model([proposal(7)]))
    assert len(panel.seats) == 8 and len(panel.recruited) == 4


def test_dropping_the_advocate_is_refused_twice_then_fails():
    bad = {"drop": [{"seat": "advocate", "reason": "no"}], "downside": "", "recruits": [person(1), person(2), person(3)]}
    with pytest.raises(RecruitError, match="advocate"):
        run(Model([bad, bad]))
    panel = run(Model([bad, proposal(3)]))
    assert "advocate" in [c.id for c in panel.seats]


def test_a_core_drop_needs_a_reason():
    blank = {"drop": [{"seat": "auditor", "reason": "   "}], "downside": "",
             "recruits": [person(1), person(2), person(3)]}
    with pytest.raises(RecruitError, match="without a reason"):
        run(Model([blank, blank]))


def test_the_schema_never_offers_the_advocate_as_a_drop():
    schema = recruiter.propose_schema(["auditor", "first-principles", "outsider"], 2, 7)
    assert "advocate" not in schema["properties"]["drop"]["items"]["properties"]["seat"]["enum"]


def test_duplicate_roles_count_once():
    same = {"drop": [], "downside": "", "recruits": [person(1), dict(person(1), role=person(1)["role"].upper()),
                                                      person(2)]}
    panel = run(Model([same]))
    assert len(panel.recruited) == 2


def test_a_failed_card_is_rewritten_once_then_dropped():
    p = proposal(4)
    roles = [x["role"] for x in p["recruits"]]
    model = Model([p], bad=[roles[0]], bad_twice=[roles[1]])
    panel = run(model)
    assert model.writes[roles[0]] == 2 and model.writes[roles[1]] == 2
    assert [r["role"] for r in panel.recruited] == [roles[0], roles[2], roles[3]]
    assert panel.rejected[0]["role"] == roles[1] and "missing sections" in panel.rejected[0]["why"]
    assert sum("was refused" in json.dumps(m) for m in model.messages) == 2


def test_too_few_good_cards_end_the_run():
    p = proposal(2)
    with pytest.raises(RecruitError, match="passed the checks"):
        run(Model([p], bad_twice=[p["recruits"][0]["role"]]))


def test_recruited_names_are_scrubbed_from_cross_review():
    panel = run(Model([proposal(3)]))
    name = panel.recruited[0]["name"]
    text, n = prompts.scrub(f"As {name} I disagree, and so would {name.lower()}.",
                            prompts.name_patterns(panel.seats))
    assert n == 2 and name.lower() not in text.lower()


def test_saved_cards_load_back_as_the_same_panel(tmp_path):
    panel = run(Model([proposal(3)]))
    recruiter.save(tmp_path, panel)
    back = {c.id: c for c in load_cards(tmp_path / "seats")}
    for c in panel.seats:
        if c.id not in recruiter.CORE:
            assert back[c.id].body == c.body and back[c.id].name == c.name


def test_a_name_with_quotes_and_colons_survives():
    c = recruiter.build_card(1, 'The "Night-Shift": Nurse', body("a nurse"), person(1))
    assert c.name == 'The "Night-Shift": Nurse' and c.id == "r1-night-shift-nurse"


def test_run_meta_records_drops_and_prompt_hashes():
    meta = run(Model([proposal(3, ("first-principles",))])).meta()
    assert meta["core_dropped"] == {"first-principles": "nothing for it here"}
    assert set(meta["hashes"]) == {"recruiter/propose.md", "recruiter/refused.md", "recruiter/rename.md", "recruiter/shorten.md", "recruiter/replace.md",
                                   "recruiter/template.md",
                                   "recruiter/write.md", "recruiter/params", "leads/facts.md"} | {f"card/{c}" for c in recruiter.CORE}
    assert all(len(h) == 64 for h in meta["hashes"].values())


def test_core_drops_are_counted_by_input_type():
    metas = [{"input": {"digest": {"kind": k}}, "panel": {"core_dropped": d}}
             for k, d in [("text", {"auditor": "no facts"}), ("text", {}), ("question", {"auditor": "no facts"}),
                          ("question", {"outsider": "everyone is an outsider here"})]]
    counts = recruiter.core_drops(metas + [{"input": {}}])
    assert counts["text"]["auditor"]["no facts"] == 1 and counts["text"]["_runs"]["runs"] == 2
    assert counts["question"]["outsider"]["everyone is an outsider here"] == 1


def test_the_template_has_every_card_section():
    tmpl = recruiter.read_texts()["template"]
    assert [s for s in SECTIONS if f"## {s}\n" not in tmpl] == []


async def count(text: str) -> int:
    return len(text.split())


@pytest.mark.parametrize("name,about", [
    ("lease.md", "a lease I'm about to sign"),
    ("wedding-speech.md", "my best-man speech for my sister's wedding"),
    ("recipe.md", "a weeknight recipe for my blog"),
    ("snippet.py", "a search endpoint for my shop"),
])
def test_tuning_asks_of_other_kinds_get_well_formed_panels(name, about):
    w = asyncio.run(load(str(ASKS / name), 4000, count, about=about))
    model = Model([proposal(3)])
    panel = run(model, w)
    assert 6 <= len(panel.seats) <= 8
    first_line = (ASKS / name).read_text().splitlines()[0]
    assert first_line in json.dumps(model.messages[0])


def test_a_decision_with_no_file_gets_a_panel():
    w = asyncio.run(load_ask((ASKS / "decision.txt").read_text(), "decision", count))
    model = Model([proposal(4, ("auditor",))])
    panel = run(model, w)
    assert len(panel.seats) == 7 and "Should I move my 72-year-old mother" in json.dumps(model.messages[0])


@pytest.mark.parametrize("argv,ok", [
    (["review", "--ask", "Should I?", "--recruit"], True),
    (["review", "plan.md", "--about", "a plan", "--recruit"], True),
    (["review", "plan.md", "--about", "a plan", "--recruit", "--seats", "advocate,auditor"], False),
    (["review", "--resume", "x", "--recruit"], False),
])
def test_recruit_option(argv, ok, monkeypatch):
    async def fake(args):
        return 0
    monkeypatch.setattr(cli, "cmd_review", fake)
    if ok:
        assert cli.main(argv) == 0
    else:
        with pytest.raises(SystemExit):
            cli.main(argv)


def test_a_named_downside_needs_someone_who_leans_against():
    with pytest.raises(RecruitError, match="leans against"):
        run(Model([proposal(3, downside="tenants who can't afford fees")] * 2))
    panel = run(Model([proposal(3, downside="tenants who can't afford fees"),
                       proposal(3, downside="tenants who can't afford fees", against=(1,))]))
    assert panel.downside and [r["leans"] for r in panel.recruited].count("against") == 1


def test_no_downside_needs_no_one_against():
    panel = run(Model([proposal(3)]))
    assert panel.downside == "" and all(r["leans"] == "for" for r in panel.recruited)


def test_trimming_keeps_the_seat_that_leans_against():
    panel = run(Model([proposal(7, downside="renters", against=(6,))]))
    assert len(panel.seats) == 8 and panel.recruited[-1]["leans"] == "against"


def test_losing_the_only_seat_against_to_the_card_checks_ends_the_run():
    p = proposal(3, downside="renters", against=(0,))
    with pytest.raises(RecruitError, match="leans against this was dropped"):
        run(Model([p], bad_twice=[p["recruits"][0]["role"]]))


def test_empty_downsides_are_counted():
    metas = [{"input": {"digest": {"kind": "text"}}, "panel": {"core_dropped": {}, "downside": d}}
             for d in ("", "renters", "")]
    assert recruiter.core_drops(metas)["text"]["_runs"]["no downside"] == 2


def test_a_reason_that_repeats_the_seat_name_is_trimmed():
    dropped, _, _ = recruiter.check_proposal(proposal(4, ("auditor",)) | {"drop": [
        {"seat": "auditor", "reason": "Auditor:  no factual claims"}]}, core())
    assert dropped == {"auditor": "no factual claims"}


def test_a_recruit_named_like_a_core_seat_is_refused():
    class Named(Model):
        async def __call__(self, messages, schema, max_tokens, temperature):
            out = await super().__call__(messages, schema, max_tokens, temperature)
            if "name" in out and "1" in out["name"]:
                out["name"] = core()[0].name.upper()
            return out
    panel = run(Named([proposal(4)]))
    assert len(panel.recruited) == 3 and panel.rejected[0]["why"] == "same name as another seat"


def test_a_failed_write_call_drops_that_card_only():
    from council.llm import CallError

    class Flaky(Model):
        async def __call__(self, messages, schema, max_tokens, temperature):
            if "recruits" not in schema["properties"] and "number 2 " in json.dumps(messages):
                raise CallError("cut off twice")
            return await super().__call__(messages, schema, max_tokens, temperature)
    panel = run(Flaky([proposal(3)]))
    assert len(panel.recruited) == 2 and "the call failed" in panel.rejected[0]["why"]


def test_an_emoji_name_loads_back_printable(tmp_path):
    c = recruiter.build_card(1, "The Night Nurse \U0001F319", body("a nurse"), person(1))
    c.name.encode("utf-8")
    panel = recruiter.Panel(core() + [c])
    recruiter.save(tmp_path, panel)
    assert load_cards(tmp_path / "seats")[0].name == c.name


def test_recruited_names_from_the_works_own_words_are_not_scrubbed():
    c = recruiter.build_card(1, "The Second-Time Tenant", body("a tenant"), person(1))
    lease = (ASKS / "lease.md").read_text()
    pats = prompts.name_patterns(core() + [c], lease)
    quote = "The Tenant may not keep pets."
    assert prompts.scrub(quote, pats) == (quote, 0)
    assert prompts.scrub("As the Second-Time Tenant I object.", pats)[1] == 1
    pats = prompts.name_patterns(core() + [c], lease + " as the Second-Time Tenant")
    assert prompts.scrub("As the Second-Time Tenant I object.", pats)[1] == 0


def test_core_seat_scrubbing_is_unchanged_by_the_work():
    pats = prompts.name_patterns(core(), "the Auditor said so")
    assert prompts.scrub("I agree with the Auditor.", pats)[1] == 1


def test_a_failed_recruit_is_an_error_line_not_a_traceback(monkeypatch, capsys):
    async def fake(args):
        raise RecruitError("only 1 recruited cards passed the checks")
    monkeypatch.setattr(cli, "cmd_review", fake)
    assert cli.main(["review", "--ask", "Should I?", "--recruit"]) == 1
    err = capsys.readouterr().err
    assert "error: only 1 recruited" in err and "--resume" not in err


def test_report_and_page_show_the_panel(tmp_path):
    from council import report, viewer
    from .test_review import FakeServer, run_review
    run_dir, _, _ = asyncio.run(run_review(tmp_path, FakeServer(slots=4)))
    meta = json.loads((run_dir / "run.json").read_text())
    meta["panel"] = {"core_dropped": {"auditor": "no factual claims"}, "downside": "renters <b>",
                     "recruited": [{"name": "The Night Nurse", "role": "a nurse on nights", "leans": "against"}]}
    (run_dir / "run.json").write_text(json.dumps(meta))
    md, page = report.render(run_dir), viewer.render(run_dir)
    assert "The Night Nurse:** a nurse on nights (leans against)" in md and "Left out auditor: no factual" in md
    assert "a nurse on nights (leans against)" in page and "renters &lt;b&gt;" in page
    meta["panel"]["downside"] = ""
    (run_dir / "run.json").write_text(json.dumps(meta))
    named_no_one = "the recruiter named no one, so no recruit had to lean against it"
    assert named_no_one in report.render(run_dir) and named_no_one in viewer.render(run_dir)


def test_eval_summary_counts_panels_with_no_downside_and_left_out_seats():
    from council import eval as ev
    def run(kind, downside, dropped):
        return {"recruit": {"panel": {"downside": downside, "core_dropped": dropped},
                            "input": {"digest": {"kind": kind}}}}
    scores = {"lease": [run("page", "", {"auditor": "no claims | here"}), run("page", "tenants", {})],
              "speech": [run("text", "", {})], "old": [{}]}
    agg = {}
    out = ev.recruiter_section(scores, agg)
    assert "| page | 2 | 1 | auditor 1 (no claims \\| here: 1) |" in out
    assert "| text | 1 | 1 | none |" in out
    assert agg["recruited"]["page"] == {"panels": 2, "no_downside": 1, "left_out": {"auditor": {"no claims | here": 1}}}
    assert ev.recruiter_section({"old": [{}]}, {}) == []
    stray = recruiter.core_drops([{"panel": {"downside": "", "core_dropped": {"retired-seat": "gone"}},
                                   "input": {"digest": {"kind": "page"}}}])
    assert stray["page"]["retired-seat"] == {"gone": 1}


def test_every_number_and_schema_in_the_prompts_is_hashed(monkeypatch):
    before = recruiter.hashes(recruiter.read_texts(), core())
    monkeypatch.setattr(recruiter, "MAX_TOTAL", 9)
    after = recruiter.hashes(recruiter.read_texts(), core())
    assert before["recruiter/params"] != after["recruiter/params"]
    assert "6 to 9 seats" in json.dumps(recruiter.propose_messages(recruiter.read_texts(), work(), core()))


def test_the_hashed_text_is_the_text_sent():
    texts = recruiter.read_texts()
    sent = json.dumps(recruiter.write_messages(texts, work(), person(1), "too short"))
    assert json.dumps(texts["refused"].format(problem="too short"))[1:-1] in sent
    assert set(texts) == set(recruiter.FILE_NAMES)


def test_a_core_name_goes_whole_before_a_recruit_takes_its_last_word():
    c = recruiter.build_card(1, "The Questioner", body("a questioner"), person(1))
    pats = prompts.name_patterns(core() + [c])
    text, _ = prompts.scrub("I side with the Outside Observer.", pats)
    assert "Outside" not in text and "Observer" not in text


def test_names_with_emoji_or_quotes_at_the_edge_are_scrubbed():
    for name in ("The Night Nurse \U0001F319", 'The "Night-Shift": Nurse'):
        c = recruiter.build_card(1, name, body("a nurse"), person(1))
        assert prompts.scrub(f"As {c.name} I object.", prompts.name_patterns(core() + [c]))[1] == 1


def test_unprintable_names_and_bodies_are_cleaned_not_crashed():
    c = recruiter.build_card(1, "The Night\x7f Nurse \ud83c", body("a nurse") + "\ud83c", person(1))
    assert c.name == "The Night Nurse" and "\ud83c" not in c.body
    c.body.encode("utf-8")


def test_bad_yaml_is_a_card_error():
    from council.cards import CardError, parse_card
    with pytest.raises(CardError, match="not valid YAML"):
        parse_card("---\nid: [\n---\nbody\n", Path("x.md"))


def test_a_recruit_named_like_a_core_seat_without_the_is_refused():
    c = core()[0]

    class Named(Model):
        async def __call__(self, messages, schema, max_tokens, temperature):
            out = await super().__call__(messages, schema, max_tokens, temperature)
            if "name" in out and "1" in out["name"]:
                out["name"] = c.name.removeprefix("The ")
            return out
    panel = run(Named([proposal(4)]))
    assert panel.rejected[0]["why"] == "same name as another seat"


def test_of_two_alike_roles_the_one_leaning_against_is_kept():
    p = proposal(3, downside="renters")
    p["recruits"].append(dict(p["recruits"][0], leans="against"))
    _, people, _ = recruiter.check_proposal(p, core())
    assert people[0]["leans"] == "against" and len(people) == 3


def test_ids_never_end_in_a_hyphen():
    assert not recruiter.slug("a" * 31 + " b").endswith("-")


def test_a_recruited_review_runs_end_to_end_and_resumes(tmp_path, monkeypatch):
    from council.llm import Server
    from .fake_server import FakeServer, fill

    def answer(req):
        schema = req["response_format"]["json_schema"]["schema"]
        props = schema.get("properties", {})
        if "recruits" in props:
            return proposal(3, ("outsider",), downside="her carer", against=(2,))
        if set(props) == {"name", "sections"}:
            role = json.dumps(req["messages"]).split("- role: ", 1)[1].split("\\n", 1)[0]
            return {"name": f"The {role.split()[2]} Person", "sections": fields(role)}
        return fill(schema)
    fake = FakeServer(slots=4, answer=answer)
    monkeypatch.setattr(cli, "RUNS", tmp_path)
    monkeypatch.setattr(cli, "Server", lambda url: Server(url, transport=fake.transport()))
    assert cli.main(["review", "--decide", "Move Mum in, or a carer?", "--recruit", "--bench", "none"]) == 0
    run_dir = next(tmp_path.iterdir())
    meta = json.loads((run_dir / "run.json").read_text())
    assert meta["panel"]["core_dropped"] == {"outsider": "nothing for it here"}
    assert len(meta["seats"]) == 6 and len(list((run_dir / "seats").glob("*.md"))) == 3
    assert "Who was recruited" in (run_dir / "report.md").read_text()
    assert cli.main(["review", "--resume", str(run_dir)]) == 0

    asked = len(fake.requests)
    assert cli.main(["review", "--decide", "Move Mum in, or a carer?", "--like", run_dir.name]) == 0
    again = next(d for d in tmp_path.iterdir() if d != run_dir and (d / "run.json").exists())
    later = json.loads((again / "run.json").read_text())
    assert later["like"] == meta["id"] and later["seed"] == meta["seed"]
    assert [s["id"] for s in later["seats"]] == [s["id"] for s in meta["seats"]]
    assert later["panel"] == meta["panel"] and sorted(p.name for p in (again / "seats").glob("*.md")) == \
        sorted(p.name for p in (run_dir / "seats").glob("*.md"))
    # No recruiting call the second time: the panel is the earlier run's.
    assert not any("recruits" in json.dumps(r) for r in fake.requests[asked:])
    assert cli.main(["review", "--resume", str(again)]) == 0


def test_a_bench_voice_named_like_a_recruit_is_left_out(tmp_path, monkeypatch):
    from council.llm import Server
    from .fake_server import FakeServer, fill
    voice = next(c for c in load_cards() if c.kind == "bench")

    def answer(req):
        schema = req["response_format"]["json_schema"]["schema"]
        props = schema.get("properties", {})
        if "recruits" in props:
            return proposal(2)
        if set(props) == {"name", "sections"}:
            role = json.dumps(req["messages"]).split("- role: ", 1)[1].split("\\n", 1)[0]
            return {"name": voice.name if " 1 " in role else "The Other One", "sections": fields(role)}
        return fill(schema)
    fake = FakeServer(slots=4, answer=answer)
    monkeypatch.setattr(cli, "RUNS", tmp_path)
    monkeypatch.setattr(cli, "Server", lambda url: Server(url, transport=fake.transport()))
    assert cli.main(["review", "--ask", "Should I?", "--recruit", "--bench", voice.id]) == 0
    meta = json.loads((next(tmp_path.iterdir()) / "run.json").read_text())
    assert voice.id not in [s["id"] for s in meta["seats"]]
    assert [s["name"] for s in meta["seats"]].count(voice.name) == 1


def test_clean_keeps_words_apart_and_joiners_in():
    assert recruiter.clean("10 km, « oui »　ok") == "10 km, « oui » ok"
    assert recruiter.clean("\U0001F469‍\U0001F4BB می‌خواهم") == "\U0001F469‍\U0001F4BB می‌خواهم"
    c = recruiter.build_card(1, "The Second-Time Tenant", body("a tenant"), person(1))
    assert c.name == "The Second-Time Tenant" and c.id == "r1-second-time-tenant"


def test_names_are_two_to_four_words_starting_with_the():
    assert recruiter.build_card(1, "Landlord", body("a landlord"), person(1)).name == "The Landlord"
    from council.cards import CardError
    with pytest.raises(CardError, match="two to four words"):
        recruiter.build_card(1, "The Very Long Name Of A Seat", body("x"), person(1))


def test_roles_in_any_script_are_matched_as_duplicates():
    assert recruiter.same_role("un propriétaire de Lyon", "Un Propriétaire de Lyon")
    assert recruiter.words("propriétaire") == {"propriétaire"}


def test_the_core_listing_order_is_hashed():
    texts = recruiter.read_texts()
    assert recruiter.hashes(texts, core())["recruiter/params"] != \
        recruiter.hashes(texts, list(reversed(core())))["recruiter/params"]


def test_a_recruit_named_from_the_work_keeps_its_titled_form_scrubbed():
    c = recruiter.build_card(1, "The Landlord", body("a landlord"), person(1))
    pats = prompts.name_patterns(core() + [c], "the landlord must repair")
    assert prompts.scrub("Speaking as the Landlord, I object.", pats)[1] == 1
    assert prompts.scrub("the landlord must repair", pats) == ("the landlord must repair", 0)
    pats = prompts.name_patterns(core() + [c], "The Landlord may enter")
    assert prompts.scrub("The Landlord may enter", pats) == ("The Landlord may enter", 0)


def test_a_core_title_never_takes_half_of_an_unscrubbed_recruit_name():
    voice = next(c for c in load_cards() if c.kind == "bench" and len(c.name.split()) == 2)
    word = voice.name.split()[-1]
    c = recruiter.build_card(1, f"The {word} Relations Lead", body("an investor relations lead"), person(1))
    work_text = f"The {word} Relations Lead signs off."
    pats = prompts.name_patterns(core() + [voice, c], work_text)
    assert prompts.scrub(f"As the {word} Relations Lead I worry.", pats)[1] == 0


def test_model_names_stay_literal_in_the_markdown_report():
    from council.report import _md
    assert _md("The *Night_Shift* Nurse") == "The \\*Night\\_Shift\\* Nurse"


def long_fields(role="a nurse"):
    return {h: fit(t * 3, h) for h, t in fields(role).items()}


def test_a_card_of_the_wrong_length_is_refused_in_words():
    long = recruiter.card_body(long_fields())
    with pytest.raises(CardError) as e:
        recruiter.build_card(1, "The Night Nurse", long, person(1))
    words, lo, hi = map(int, re.findall(r"\d+", str(e.value))[-3:])
    assert words == len(" ".join(long_fields().values()).split()) and lo < hi < words and "token" not in str(e.value)
    assert recruiter.too_long(long) == words and recruiter.too_long(body("a nurse")) is None


def test_a_long_card_is_shortened_once_without_the_work_and_kept():
    class Wordy(Model):
        async def __call__(self, messages, schema, max_tokens, temperature):
            out = await super().__call__(messages, schema, max_tokens, temperature)
            if "name" in out and "number 1 " in json.dumps(messages):
                out["sections"] = long_fields()
            return out
    model = Wordy([proposal(3)], facts=FIVE)
    panel = run(model, work(NUMBERS))
    assert len(panel.recruited) == 3 and not panel.rejected
    assert [r.get("shortened") for r in panel.recruited] == ["done", None, None]
    assert len(model.shortens) == 1 and not any("was refused" in json.dumps(m) for m in model.messages)
    ask = next(m for m, sc in zip(model.messages, model.schemas) if sc is recruiter.SHORTEN_SCHEMA)[0]["content"]
    words, low, _ = recruiter.word_bounds(recruiter.card_body(long_fields()))
    assert f"is {words} words; it must be {low} to {recruiter.WORDS_TARGET} words." in ask
    assert NUMBERS not in ask and "mid-sentence" not in ask
    first = panel.recruited[0]["id"]
    assert list(panel.before) == [first] and panel.before[first] == recruiter.card_body(long_fields())


def test_the_card_before_shortening_is_saved_outside_the_seats_loaded_on_resume(tmp_path):
    class Wordy(Model):
        async def __call__(self, messages, schema, max_tokens, temperature):
            out = await super().__call__(messages, schema, max_tokens, temperature)
            if "name" in out and "number 1 " in json.dumps(messages):
                out["sections"] = long_fields()
            return out
    panel = run(Wordy([proposal(3)]))
    recruiter.save(tmp_path, panel)
    first = panel.recruited[0]["id"]
    assert (tmp_path / "seats-before-shortening" / f"{first}.md").read_text().strip() == panel.before[first].strip()
    assert len(load_cards(tmp_path / "seats")) == 3


def test_a_card_still_long_after_shortening_is_rewritten_with_the_reason():
    class Stubborn(Model):
        async def __call__(self, messages, schema, max_tokens, temperature):
            out = await super().__call__(messages, schema, max_tokens, temperature)
            first = "number 1 " in json.dumps(messages)
            if first and "sections" in out and "was refused" not in json.dumps(messages):
                out["sections"] = long_fields()
            return out
    model = Stubborn([proposal(3)])
    panel = run(model)
    assert len(panel.recruited) == 3 and panel.recruited[0]["shortened"] == "refused"
    assert len(model.shortens) == 1 and not panel.before
    refusal = [m for m in model.messages if "was refused" in json.dumps(m)]
    assert len(refusal) == 1 and "a shorter version of it was still refused" in json.dumps(refusal[0])


def test_a_failed_shortening_call_leaves_the_card_to_the_usual_check():
    class Broken(Model):
        async def __call__(self, messages, schema, max_tokens, temperature):
            if schema is recruiter.SHORTEN_SCHEMA:
                raise CallError("down")
            out = await super().__call__(messages, schema, max_tokens, temperature)
            if "name" in out and "number 1 " in json.dumps(messages) and "was refused" not in json.dumps(messages):
                out["sections"] = long_fields()
            return out
    model = Broken([proposal(3)])
    panel = run(model)
    assert len(panel.recruited) == 3 and panel.recruited[0]["shortened"] == "failed" and not panel.before
    refusal = [m for m in model.messages if "was refused" in json.dumps(m)]
    assert len(refusal) == 1 and "words; it must be" in json.dumps(refusal[0])


def test_a_section_cut_at_its_cap_is_shortened_and_every_section_is_capped():
    secs = recruiter.SECTIONS_SCHEMA
    assert all(secs["properties"][h]["maxLength"] == recruiter.SECTION_CHARS[h] for h in SECTIONS)
    assert recruiter.WRITE_SCHEMA["properties"]["sections"] is secs is recruiter.SHORTEN_SCHEMA["properties"]["sections"]
    assert sum(recruiter.SECTION_CHARS.values()) / 4 > recruiter.TOKEN_RANGE["seat"][1]
    capped = fields("a nurse") | {SECTIONS[0]: "x" * recruiter.SECTION_CHARS[SECTIONS[0]]}
    assert recruiter.cut(capped) == [SECTIONS[0]] and recruiter.cut(fields("a nurse")) == []

    class Cut(Model):
        async def __call__(self, messages, schema, max_tokens, temperature):
            out = await super().__call__(messages, schema, max_tokens, temperature)
            if "name" in out and "number 2 " in json.dumps(messages):
                out["sections"] = dict(capped)
            return out
    model = Cut([proposal(3)])
    panel = run(model)
    assert [r.get("shortened") for r in panel.recruited] == [None, "done", None] and len(model.shortens) == 1
    ask = next(m for m, sc in zip(model.messages, model.schemas) if sc is recruiter.SHORTEN_SCHEMA)[0]["content"]
    assert f"finish them in fewer words: {SECTIONS[0]}." in ask


def test_a_section_still_cut_is_refused_and_rewritten_never_kept():
    capped = fields("a nurse") | {SECTIONS[0]: "x" * recruiter.SECTION_CHARS[SECTIONS[0]]}

    class AlwaysCut(Model):
        async def __call__(self, messages, schema, max_tokens, temperature):
            out = await super().__call__(messages, schema, max_tokens, temperature)
            if "sections" in out and "number 2 " in json.dumps(messages) and "was refused" not in json.dumps(messages):
                out["sections"] = dict(capped)
            return out
    model = AlwaysCut([proposal(3)])
    panel = run(model)
    assert len(panel.recruited) == 3 and panel.recruited[1]["shortened"] == "refused" and not panel.before
    refusal = [m for m in model.messages if "was refused" in json.dumps(m)]
    assert len(refusal) == 1 and "cut off mid-sentence" in json.dumps(refusal[0])
    assert all("x" * 100 not in c.body for c in panel.seats)

    class FailedShorten(AlwaysCut):
        async def __call__(self, messages, schema, max_tokens, temperature):
            if schema is recruiter.SHORTEN_SCHEMA:
                raise CallError("down")
            return await super().__call__(messages, schema, max_tokens, temperature)
    model = FailedShorten([proposal(3)])
    panel = run(model)
    assert len(panel.recruited) == 3 and panel.recruited[1]["shortened"] == "failed" and not panel.before
    refusal = [m for m in model.messages if "was refused" in json.dumps(m)]
    assert len(refusal) == 1 and "cut off mid-sentence" in json.dumps(refusal[0])
    assert all("x" * 100 not in c.body for c in panel.seats)


def test_the_shorten_prompt_and_its_schema_are_hashed():
    texts = recruiter.read_texts()
    assert "shorten" in texts and "{card}" in (recruiter.FILES / "shorten.md").read_text()
    params = recruiter.params(list(recruiter.CORE))
    assert params["shorten_schema"] == recruiter.SHORTEN_SCHEMA and params["shorten_tokens"] == recruiter.SHORTEN_TOKENS
    assert "recruiter/shorten.md" in recruiter.hashes(texts, core())


def test_a_card_is_written_one_field_per_section_and_an_empty_one_is_named():
    props = recruiter.WRITE_SCHEMA["properties"]["sections"]
    assert list(props["properties"]) == list(SECTIONS) == props["required"]
    secs = fields("a nurse") | {SECTIONS[2]: "  "}
    with pytest.raises(CardError, match=f"missing sections: {SECTIONS[2]}"):
        recruiter.build_card(1, "The Night Nurse", recruiter.card_body(secs), person(1))


def test_a_card_written_as_i_is_refused_and_a_repeated_heading_is_cut():
    mine = {h: f"I am a nurse and I have seen this many times. " * 3 for h in SECTIONS}
    with pytest.raises(CardError, match='written as "I'):
        recruiter.build_card(1, "The Night Nurse", recruiter.card_body(mine), person(1))
    starts = ["I\u2019m a nurse, and", "- I love quiet wards", "\u201cI have seen it", "**I** keep notes",
              "My shifts run long", "I, for one, check"]
    mixed = {h: f"{starts[i % len(starts)]} on this ward. " * 6 for i, h in enumerate(SECTIONS)}
    with pytest.raises(CardError, match='written as "I'):
        recruiter.build_card(1, "The Night Nurse", recruiter.card_body(mixed), person(1))
    voiced = fields("a nurse") | {"A line you'd say": "I would never sign this without reading it twice."}
    recruiter.build_card(1, "The Night Nurse", recruiter.card_body(voiced), person(1))
    inline = fields("a nurse") | {SECTIONS[1]: f"**{SECTIONS[1]}:** " + fields("a nurse")[SECTIONS[1]]}
    assert recruiter.card_body(inline).count(SECTIONS[1]) == 1
    secs = fields("a nurse") | {SECTIONS[0]: f"## {SECTIONS[0]}\n" + fields("a nurse")[SECTIONS[0]], SECTIONS[1]: 7}
    b = recruiter.card_body(secs)
    assert b.count(f"## {SECTIONS[0]}") == 1 and f"## {SECTIONS[1]}" not in b


def test_the_write_prompt_takes_its_word_targets_from_code():
    texts = recruiter.read_texts()
    sent = json.dumps(recruiter.write_messages(texts, work(), person(1)))
    assert f"about {recruiter.WORDS_TARGET} words, never more than {recruiter.WORDS_MAX}" in sent
    lo, hi = recruiter.TOKEN_RANGE["seat"]
    assert lo <= recruiter.WORDS_TARGET * 1.5 and recruiter.WORDS_MAX * 1.5 <= hi


def test_a_card_without_spaces_is_sized_in_characters():
    cjk = {h: "\u62a4\u58eb" * 300 for h in SECTIONS}
    with pytest.raises(CardError, match=r"is \d+ characters; it must be \d+ to \d+ characters"):
        recruiter.build_card(1, "The Night Nurse", recruiter.card_body(cjk), person(1))


def test_recruits_and_drops_are_capped_so_a_full_proposal_always_makes_a_panel():
    model = Model([proposal(4)])
    run(model)
    sent = next(m for m in model.messages if "people who have a real stake" in json.dumps(m))
    schema = recruiter.params([c.id for c in core()])["propose_schema"]
    assert schema["properties"]["recruits"]["maxItems"] == recruiter.MAX_TOTAL - len(recruiter.CORE) == 4
    assert schema["properties"]["drop"]["maxItems"] == 2
    assert len(recruiter.CORE) - 2 + 4 >= recruiter.MIN_TOTAL
    assert f"add {recruiter.MIN_RECRUITED} to 4 people" in json.dumps(sent)
    assert "leave out at most 2 of them" in json.dumps(sent)
    assert next(s for s in model.schemas if "recruits" in s["properties"]) == schema


def test_a_long_name_alone_is_renamed_without_rewriting_the_card():
    class Long(Model):
        async def __call__(self, messages, schema, max_tokens, temperature):
            out = await super().__call__(messages, schema, max_tokens, temperature)
            if "sections" in out and "number 1 " in json.dumps(messages):
                out["name"] = "The Parent Who Watched Her Grow Up"
            return out
    model = Long([proposal(3)])
    panel = run(model)
    assert len(panel.recruited) == 3 and not panel.rejected
    renames = [m for m, s in zip(model.messages, model.schemas) if set(s["properties"]) == {"name"}]
    assert len(renames) == 1 and "must be two to four words" in json.dumps(renames[0])
    assert model.writes[person(1)["role"]] == 1
    assert "The Short Name" in [c.name for c in panel.seats]


def test_a_rename_that_fails_or_stays_long_falls_back_to_the_rewrite_and_a_bad_body_is_never_renamed():
    from council.llm import CallError
    long_name = "The Parent Who Watched Her Grow Up"

    class Renames(Model):
        def __init__(self, proposals, rename):
            super().__init__(proposals)
            self.rename = rename

        async def __call__(self, messages, schema, max_tokens, temperature):
            if set(schema["properties"]) == {"name"}:
                self.messages.append(messages)
                self.schemas.append(schema)
                if self.rename is CallError:
                    raise CallError("no reply")
                return {"name": self.rename}
            out = await super().__call__(messages, schema, max_tokens, temperature)
            if "sections" in out and "number 1 " in json.dumps(messages) and self.writes[person(1)["role"]] == 1:
                out["name"] = long_name
            return out

    def renames(model):
        return sum(set(s["properties"]) == {"name"} for s in model.schemas)
    for rename in (CallError, long_name):
        model = Renames([proposal(3)], rename)
        panel = run(model)
        assert renames(model) == 1 and model.writes[person(1)["role"]] == 2
        assert len(panel.recruited) == 3 and not panel.rejected
    model = Renames([proposal(3)], "The Short Name")
    model.bad = {person(1)["role"]}
    run(model)
    assert renames(model) == 0 and model.writes[person(1)["role"]] == 2


NUMBERS = "Rent 1450 a month, deposit 2900, 12 months from 1 March, notice 60 days, keys from 9am."
FIVE = [("1450", "Rent 1450 a month"), ("2900", "deposit 2900"), ("12 months", "12 months from 1 March"),
        ("60 days", "notice 60 days"), ("9am", "keys from 9am")]


def drops(*seats, reason="nothing for it here"):
    return proposal(4) | {"drop": [{"seat": s, "reason": reason} for s in seats]}


def test_five_facts_in_the_work_keep_the_auditor_out_of_the_drop_list():
    model = Model([drops("outsider")], facts=FIVE)
    panel = run(model, work(NUMBERS))
    propose = next(s for s in model.schemas if "recruits" in s["properties"])
    assert set(propose["properties"]["drop"]["items"]["properties"]["seat"]["enum"]) == {"first-principles", "outsider"}
    text = next(m for m in model.messages if "## Your task" in str(m))[0]["content"]
    assert "never the advocate or the auditor" in str(text)
    assert panel.facts == 5 and panel.meta()["facts_found"] == 5 and "auditor" in [c.id for c in panel.seats]


def test_four_facts_let_the_recruiter_drop_the_auditor_with_a_reason():
    panel = run(Model([drops("auditor")], facts=FIVE[:4]), work(NUMBERS))
    assert panel.facts == 4 and panel.dropped == {"auditor": "nothing for it here"}


def test_a_fact_whose_quote_isnt_in_the_work_doesnt_count():
    made_up = FIVE[:4] + [("70", "rent rises by 70 each year")]
    assert run(Model([drops("auditor")], facts=made_up), work(NUMBERS)).facts == 4


def test_a_dropped_auditor_with_five_facts_is_refused_and_retried():
    panel = run(Model([drops("auditor"), drops("outsider")], facts=FIVE), work(NUMBERS))
    assert "auditor" in [c.id for c in panel.seats] and panel.dropped == {"outsider": "nothing for it here"}


def test_a_failed_fact_listing_keeps_the_auditor():
    class NoFacts(Model):
        async def __call__(self, messages, schema, max_tokens, temperature):
            if "facts" in schema["properties"]:
                raise CallError("no answer")
            return await super().__call__(messages, schema, max_tokens, temperature)
    model = NoFacts([drops("outsider")])
    panel = run(model, work(NUMBERS))
    assert panel.facts is None and "auditor" in [c.id for c in panel.seats]


def test_a_picture_lists_no_facts():
    picture = Work("Shot", "shot.png", "a picture", 10, 10, False, about="a screenshot", image="shot.png")
    model = Model([drops("auditor")], facts=FIVE)
    assert asyncio.run(recruiter.count_facts(model, picture)) == 0 and not model.messages


def test_a_panel_short_of_seats_takes_dropped_core_seats_back():
    people = proposal(4)["recruits"]
    prop = {"drop": [{"seat": "auditor", "reason": "a"}, {"seat": "outsider", "reason": "b"}], "downside": "",
            "recruits": people}
    panel = run(Model([prop], bad_twice=[people[0]["role"], people[1]["role"]]))
    ids = [c.id for c in panel.seats]
    assert len(ids) == 6 and len(panel.recruited) == 2
    assert panel.restored == {"auditor": "a", "outsider": "b"} and panel.dropped == {}
    assert panel.meta()["core_restored"] == {"auditor": "a", "outsider": "b"}


def test_restoring_stops_once_the_panel_is_full_enough():
    people = proposal(4)["recruits"]
    prop = {"drop": [{"seat": "outsider", "reason": "b"}, {"seat": "auditor", "reason": "a"}], "downside": "",
            "recruits": people}
    panel = run(Model([prop], bad_twice=[people[0]["role"]]))
    assert len(panel.seats) == 6 and panel.restored == {"auditor": "a"} and panel.dropped == {"outsider": "b"}


def test_too_few_recruits_still_fail_and_say_what_was_tried():
    people = proposal(3)["recruits"]
    prop = {"drop": [], "downside": "", "recruits": people}
    with pytest.raises(RecruitError) as e:
        run(Model([prop], bad_twice=[p["role"] for p in people[:2]], facts=FIVE), work(NUMBERS))
    assert e.value.detail["proposals"] == [prop] and len(e.value.detail["rejected"]) == 2
    assert e.value.detail["facts"] == 5


def test_two_bad_proposals_keep_both_in_the_failure():
    with pytest.raises(RecruitError) as e:
        run(Model([proposal(1), proposal(0)]))
    assert len(e.value.detail["proposals"]) == 2


def test_the_propose_prompt_keeps_seats_the_work_already_satisfies():
    assert "A seat the work already satisfies still has something to judge; keep it." in \
        recruiter.drop_rule(list(recruiter.CORE), (recruiter.ALWAYS,))


def test_a_reason_is_kept_whole_up_to_the_limit():
    reason = ("the outsider judges how a stranger meets the page in the first seconds, and this is an internal "
              "rota read only by the six staff who already know every shift on it")
    long = reason + " and the manager who wrote it, so there is no stranger to meet it at all, ever, here"
    assert 150 < len(reason) < 200 < len(long)
    for given, kept in ((reason, reason), (long, long[:200])):
        dropped, _, _ = recruiter.check_proposal(proposal(4) | {"drop": [{"seat": "outsider", "reason": given}]}, core())
        assert dropped["outsider"] == kept


def test_the_propose_prompt_still_fills():
    text = recruiter.propose_messages(recruiter.read_texts(), work(), core())[0]["content"]
    text = text if isinstance(text, str) else " ".join(x.get("text", "") for x in text)
    assert "{" not in text.split("## Your task", 1)[1] and "no factual claims" not in text


def test_a_fact_listed_twice_counts_once():
    assert run(Model([drops("auditor")], facts=FIVE[:4] + FIVE[:1]), work(NUMBERS)).facts == 4


def long_work():
    return work(NUMBERS + "\n\n" + "Plain words about the flat and the street. " * 220 + "\n\n" + NUMBERS)


class PartFails(Model):
    async def __call__(self, messages, schema, max_tokens, temperature):
        if "facts" in schema["properties"] and "part 2 of" in messages[0]["content"]:
            raise CallError("no answer")
        return await super().__call__(messages, schema, max_tokens, temperature)


def test_a_failed_part_with_enough_facts_elsewhere_still_counts():
    w = long_work()
    assert len(leads.chunks(w.text)) > 1
    assert run(PartFails([drops("outsider")], facts=FIVE), w).facts == 5


def test_a_failed_part_short_of_the_bar_keeps_the_auditor():
    panel = run(PartFails([drops("outsider")], facts=FIVE[:2]), long_work())
    assert panel.facts is None and "auditor" in [c.id for c in panel.seats]


def test_a_failed_panel_is_saved_beside_the_runs(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "RUNS", tmp_path)
    e = RecruitError("too few", {"facts": 3, "proposals": [{"drop": []}], "rejected": []})
    path = cli.save_failed_panel(e, work(), 202)
    saved = json.loads(path.read_text())
    assert path.parent == tmp_path / "failed-panels" and path.name.endswith("-s202.json")
    assert saved["error"] == "too few" and saved["proposals"] == [{"drop": []}] and saved["facts"] == 3


def test_a_proposal_short_of_seats_takes_dropped_core_seats_back():
    prop = {"drop": [{"seat": "outsider", "reason": "b"}, {"seat": "first-principles", "reason": "a"}],
            "downside": "renters", "recruits": [person(1, "against"), person(2), person(3)]}
    model = Model([prop], facts=FIVE)
    panel = run(model, work(NUMBERS))
    assert len(panel.seats) == 6 and panel.restored == {"first-principles": "a"} and panel.dropped == {"outsider": "b"}
    assert sum("recruits" in s["properties"] for s in model.schemas) == 1


def test_a_proposal_too_short_even_with_every_core_seat_still_fails():
    short = proposal(1, ("first-principles", "outsider"))
    with pytest.raises(RecruitError):
        run(Model([short, short], facts=FIVE), work(NUMBERS))


def test_seats_restored_at_the_proposal_and_after_the_cards_add_up():
    prop = {"drop": [{"seat": "first-principles", "reason": "a"}, {"seat": "outsider", "reason": "b"}],
            "downside": "renters", "recruits": [person(1, "against"), person(2), person(3)]}
    panel = run(Model([prop], bad_twice=[person(2)["role"]], facts=FIVE), work(NUMBERS))
    assert panel.restored == {"first-principles": "a", "outsider": "b"} and panel.dropped == {} and len(panel.seats) == 6


def test_the_shorten_prompt_counts_characters_for_a_script_without_spaces():
    secs = {h: "\u3042" * (recruiter.SECTION_CHARS[h] - 10) for h in SECTIONS}
    ask = recruiter.shorten_messages(recruiter.read_texts(), person(1), secs)[0]["content"]
    assert "characters; it must be" in ask and "words; it must be" not in ask


def test_no_valid_proposal_gets_the_second_temperature_then_fails_the_panel():
    class NoAnswer(Model):
        def __init__(self, proposals, misses):
            super().__init__(proposals)
            self.misses = misses

        async def __call__(self, messages, schema, max_tokens, temperature):
            if "recruits" in schema["properties"] and self.misses:
                self.misses -= 1
                raise CallError("no valid answer", kind="NoValidAnswer")
            return await super().__call__(messages, schema, max_tokens, temperature)
    assert len(run(NoAnswer([proposal()], misses=1)).recruited) == 3
    with pytest.raises(RecruitError, match="no valid proposal"):
        run(NoAnswer([], misses=2))


def test_a_server_failure_on_the_proposal_is_not_a_refused_panel():
    class Down(Model):
        async def __call__(self, messages, schema, max_tokens, temperature):
            if "recruits" in schema["properties"]:
                raise CallError("timed out")
            return await super().__call__(messages, schema, max_tokens, temperature)
    with pytest.raises(CallError):
        run(Down([]))


@pytest.mark.parametrize("source", ["lease.md", "https://example.com", "picture.png"])
def test_with_a_file_the_outsider_and_first_principles_always_sit(source):
    model = Model([proposal(3, ("outsider",)), proposal(3)])
    panel = run(model, work(source=source))
    assert {"outsider", "first-principles"} <= {c.id for c in panel.seats}
    sent = next(s for s in model.schemas if "recruits" in s["properties"])
    enum = sent["properties"]["drop"].get("items", {}).get("properties", {}).get("seat", {}).get("enum", [])
    assert "outsider" not in enum and "first-principles" not in enum
    assert "never the advocate, the outsider or the first-principles" in json.dumps(model.messages)


def test_a_question_with_no_file_may_still_leave_them_out():
    panel = run(Model([proposal(4, ("outsider", "first-principles"))]))
    assert set(panel.dropped) == {"outsider", "first-principles"}


def test_with_a_file_and_many_facts_nothing_can_be_dropped():
    model = Model([proposal(4)], facts=[(str(n), str(n)) for n in range(6)])
    run(model, work(text=" ".join(str(n) for n in range(6)), source="lease.md"))
    drop = next(s for s in model.schemas if "recruits" in s["properties"])["properties"]["drop"]
    assert drop == {"type": "array", "items": {"type": "null"}, "maxItems": 0}
    sent = next(m for m, s in zip(model.messages, model.schemas) if "recruits" in s["properties"])
    assert "Keep every general seat" in json.dumps(sent) and "You may leave out" not in json.dumps(sent)


def test_two_recruits_with_the_same_stake_become_one_and_a_replacement():
    twin = {**person(2), "stake": person(1)["stake"]}
    prop = {"drop": [], "downside": "", "recruits": [person(1), twin, person(3)]}
    model = Model([prop])
    panel = run(model)
    assert len(panel.recruited) == 3 and panel.replaced[0]["left_out"] == twin["role"]
    assert panel.replaced[0]["replacement"] == person(7)["role"]
    asked = [m for m, s in zip(model.messages, model.schemas) if s is recruiter.REPLACE_SCHEMA]
    assert len(asked) == 1 and twin["stake"] in json.dumps(asked[0])


def test_of_two_twins_the_one_leaning_against_stays():
    a, b = person(1), {**person(2, "against"), "notice": person(1)["notice"]}
    assert recruiter.twins([a, b, person(3)]) == [(1, 0)]


def test_a_replacement_that_repeats_someone_leaves_the_seat_empty():
    class Echo(Model):
        async def __call__(self, messages, schema, max_tokens, temperature):
            if schema is recruiter.REPLACE_SCHEMA:
                return person(1)
            return await super().__call__(messages, schema, max_tokens, temperature)
    twin = {**person(2), "stake": person(1)["stake"]}
    panel = run(Echo([{"drop": [], "downside": "", "recruits": [person(1), twin, person(3)]}]))
    assert len(panel.recruited) == 2 and panel.replaced[0]["replacement"] is None


def test_a_server_failure_on_a_replacement_is_not_hidden():
    class Down(Model):
        async def __call__(self, messages, schema, max_tokens, temperature):
            if schema is recruiter.REPLACE_SCHEMA:
                raise CallError("timed out")
            return await super().__call__(messages, schema, max_tokens, temperature)
    twin = {**person(2), "stake": person(1)["stake"]}
    with pytest.raises(CallError):
        run(Down([{"drop": [], "downside": "", "recruits": [person(1), twin, person(3)]}]))


def test_the_real_embedder_catches_a_reworded_stake_and_nothing_else():
    from council import embed
    if not any(embed.CACHE.glob("models--Qdrant--bge-small-en-v1.5-onnx-Q")):
        pytest.skip("the embedding model isn't on this machine")
    texts = ["They pay the rent every month and would lose the deposit.",
             "They pay the rent every month and could lose their deposit.",
             "They run the building and answer for repairs."]
    v = embed.embed(texts)
    assert float(v[0] @ v[1]) >= recruiter.DUPLICATE_COSINE > float(v[0] @ v[2])


def twin_proposal(*people):
    return {"drop": [], "downside": "", "recruits": list(people)}


def test_with_a_file_and_one_droppable_seat_the_prompt_says_one():
    model = Model([proposal(3)])
    run(model, work(source="lease.md"))
    sent = next(m for m, s in zip(model.messages, model.schemas) if "recruits" in s["properties"])
    assert "at most 1 of them" in json.dumps(sent)


def test_a_replacement_with_no_valid_answer_leaves_the_seat_empty():
    class Mute(Model):
        async def __call__(self, messages, schema, max_tokens, temperature):
            if schema is recruiter.REPLACE_SCHEMA:
                raise CallError("no answer", kind="NoValidAnswer")
            return await super().__call__(messages, schema, max_tokens, temperature)
    twin = {**person(2), "stake": person(1)["stake"]}
    panel = run(Mute([twin_proposal(person(1), twin, person(3))]))
    assert len(panel.recruited) == 2 and panel.replaced[0]["replacement"] is None


def test_the_replacement_for_an_against_twin_is_asked_to_lean_against():
    model = Model([twin_proposal(person(1, "against"), {**person(2, "against"), "notice": person(1)["notice"]},
                                 person(3))])
    run(model)
    asked = [m for m, s in zip(model.messages, model.schemas) if s is recruiter.REPLACE_SCHEMA]
    assert len(asked) == 1 and "they lean against it" in json.dumps(asked[0])


def test_the_replacement_sees_the_general_seats_and_the_rules():
    model = Model([twin_proposal(person(1), {**person(2), "stake": person(1)["stake"]}, person(3))])
    run(model)
    asked = json.dumps([m for m, s in zip(model.messages, model.schemas) if s is recruiter.REPLACE_SCHEMA])
    assert "- outsider:" in asked and "not a named real person" in asked


def test_a_panel_that_fails_after_duplicates_keeps_the_record():
    class Echo(Model):
        async def __call__(self, messages, schema, max_tokens, temperature):
            if schema is recruiter.REPLACE_SCHEMA:
                return person(1)
            return await super().__call__(messages, schema, max_tokens, temperature)
    twin = {**person(2), "stake": person(1)["stake"]}
    with pytest.raises(recruiter.RecruitError) as e:
        run(Echo([twin_proposal(person(1), twin)] * 2))
    assert "near-identical" in str(e.value) and e.value.detail["replaced"][0]["left_out"] == twin["role"]


def test_blank_fields_are_never_twins():
    a, b = {**person(1), "notice": ""}, {**person(2), "notice": " "}
    assert recruiter.twins([a, b]) == []


def test_in_a_chain_the_record_names_who_was_repeated():
    a, b = person(1), {**person(2), "stake": person(1)["stake"]}
    c = {**person(3, "against"), "notice": person(1)["notice"]}
    assert recruiter.twins([a, b, c]) == [(0, 1), (2, 0)]


def test_when_nothing_can_be_dropped_the_prompt_never_invites_a_drop():
    rule = recruiter.drop_rule(list(recruiter.CORE), recruiter.FIXED_SETS[-1])
    assert "unless" not in rule and "leave out" not in rule


def test_every_drop_sentence_and_the_lean_note_are_hashed():
    p = recruiter.params(list(recruiter.CORE))
    assert len(set(p["drop_rules"])) == len(recruiter.FIXED_SETS) and p["lean_note"] == recruiter.LEAN_NOTE


def test_a_twin_with_no_replacement_fails_before_any_card_is_written():
    class Mute(Model):
        async def __call__(self, messages, schema, max_tokens, temperature):
            if schema is recruiter.REPLACE_SCHEMA:
                raise CallError("no answer", kind="NoValidAnswer")
            return await super().__call__(messages, schema, max_tokens, temperature)
    model = Mute([twin_proposal(person(1), {**person(2), "stake": person(1)["stake"]})] * 2)
    with pytest.raises(recruiter.RecruitError) as e:
        run(model)
    assert "1 left out as near-identical" in str(e.value)
    assert not any(s is recruiter.WRITE_SCHEMA for s in model.schemas)


def test_the_hashed_drop_sentences_cover_every_fixed_set():
    got = {recruiter.fixed_seats(f, w) for f in (None, 0, recruiter.AUDITOR_FACTS) for w in (True, False)}
    assert got == set(recruiter.FIXED_SETS)


def test_the_embedding_model_counts_as_fetched_only_once_its_weights_are_on_disk(tmp_path, monkeypatch):
    from council import embed
    monkeypatch.setattr(embed, "CACHE", tmp_path)
    assert not embed.cached()
    snap = tmp_path / "models--Qdrant--bge-small-en-v1.5-onnx-Q" / "snapshots" / "abc"
    snap.mkdir(parents=True)
    (snap / "config.json").write_text("{}")
    assert not embed.cached()  # a download stopped before the weights
    (snap / "model_optimized.onnx").write_bytes(b"\0")
    assert embed.cached()
