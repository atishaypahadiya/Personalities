import asyncio
import json
import shutil
from pathlib import Path

import pytest
import yaml

from council import cli, recruiter
from council import eval as ev
from council.digest import DIGEST_VERSION
from council.cards import council, load_cards
from council.llm import CallError, Server
from council.review import Progress

from .fake_server import FakeServer, fill
from .test_recruiter import Model, proposal

KEY = {
    "fixture": "portfolio",
    "file": "index.html",
    "flawed": [
        {"id": "number", "kind": "unverifiable_number", "anchors": ["63%"], "clean_anchors": ["11 minutes to 7"]},
        {"id": "sourdough", "kind": "unnecessary_section", "anchors": ["sourdough"]},
        {"id": "case-study-link", "kind": "broken_link", "anchors": ["case study"], "clean_anchors": ["case study"]},
    ],
}


def test_discover_finds_every_fixture_version():
    names = [v.name for v in ev.discover()]
    assert names == ["cafepolicy-clean", "cafepolicy-flawed", "choir-clean", "choir-flawed", "football-clean",
                     "football-flawed", "fundraiser-clean", "fundraiser-flawed", "library-clean", "library-flawed",
                     "nomain-clean", "nomain-flawed", "onboarding-clean", "onboarding-flawed", "plan-clean",
                     "plan-flawed", "portfolio-clean", "portfolio-flawed", "pottery-clean", "pottery-flawed",
                     "readme-clean", "readme-flawed", "readme-weak", "soup-clean", "soup-flawed"]
    assert all(v.about for v in ev.discover())


def test_matching_needs_the_anchor_and_a_signal():
    f = KEY["flawed"][0]
    assert ev.matches("handover time fell by 63%", "Where does 63% come from? Nothing is measured.", f,
                      "weakness", "flawed")
    assert not ev.matches("handover time fell by 63%", "A striking result, well told.", f, "weakness", "flawed")
    assert not ev.matches("Dosewise", "No source for the dosing numbers.", f, "weakness", "flawed")
    # A delete aimed at an unnecessary section counts on its own.
    assert ev.matches("My sourdough journey", "Gerald can go.", KEY["flawed"][1], "delete", "flawed")
    # On the clean version, the same complaint at the fixed spot is a false alarm.
    assert ev.matches("11 minutes to 7", "Fourteen nurses isn't evidence; where's the source?", f,
                      "weakness", "clean")
    assert not ev.matches("My sourdough journey", "Cut it.", KEY["flawed"][1], "delete", "clean")


def part(quote, point, stakes=None):
    p = {"quote": quote, "point": point}
    if stakes:
        p["stakes"] = stakes
    return p


def fake_run(version, answers, cross=None, amap=None):
    seats = [{"id": sid, "name": f"The {sid.title()}", "shape": "advocate" if sid == "advocate" else "critic"}
             for sid in answers]
    labels = {chr(65 + i): sid for i, sid in enumerate(answers)}
    return {"meta": {"seats": seats, "labels": labels, "status": "done", "checks": {}},
            "round1": answers, "cross": cross or {sid: {"missed": [], "wrong": []} for sid in answers},
            "map": amap}


def test_score_flawed_recall_retention_and_false_consensus():
    answers = {
        "skeptic": {"strength": part("63%", "Nothing measured, but bold."),  # strength never counts
                    "weakness": part("63%", "No source for 63%; how was it measured?", "serious"),
                    "delete": part("Case study", "The case study link goes nowhere.", "real"),
                    "question": part("x", "Why?")},
        "taste": {"weakness": part("I make things", "Generic.", "minor"), "delete": part("x", "y", "minor"),
                  "question": part("x", "y")},
        "advocate": {"strength": part("x", "y"), "double_down": part("x", "y"),
                     "missing": part("sourdough", "Cut the sourdough section, it distracts."), "question": part("x", "y")},
    }
    cross = {"skeptic": {"missed": [], "wrong": []},
             "taste": {"missed": [], "wrong": [{"label": "A", "quote": "63%", "point": "Overly harsh on a portfolio."}]},
             "advocate": {"missed": [], "wrong": []}}
    amap = {"singletons": [{"seat": "A", "quote": "63%", "point": "The 63% has no source."}], "clashes": [],
            "questions": ["Is the case study link broken?"]}
    s = ev.score_run(fake_run("flawed", answers, cross, amap), KEY, "flawed")
    assert s["seats"]["skeptic"]["found"] == ["case-study-link", "number"]
    assert s["seats"]["advocate"]["found"] == ["sourdough"]
    assert s["council_recall"] == 1.0 and s["seats"]["taste"]["recall"] == 0.0
    assert s["map_kept"] == ["case-study-link", "number"] and s["map_retention"] == round(2 / 3, 3)
    assert s["false_consensus"] == [{"flaw": "number", "found_by": "The Skeptic", "dismissed_by": ["The Taste"]}]
    assert s["weakness_serious_share"] == 0.5 and s["weakness_minor_share"] == 0.5


def test_score_clean_false_alarms_and_made_up_problems():
    answers = {
        "skeptic": {"weakness": part("11 minutes to 7", "Fourteen nurses; where's the evidence?", "serious"),
                    "delete": part("x", "y", "minor"), "question": part("x", "y")},
        "advocate": {"strength": part("x", "y"), "double_down": part("x", "y"),
                     "missing": part("Case study", "The case study link is broken."), "question": part("x", "y")},
        "taste": {"weakness": part("x", "Fine.", "minor"), "delete": part("x", "y", "minor"), "question": part("x", "y")},
    }
    # A cross-review "wrong" note defends the work, so it's never a false alarm.
    cross = {sid: {"missed": [], "wrong": []} for sid in answers}
    cross["taste"]["wrong"] = [{"label": "A", "quote": "Case study", "point": "The case study link isn't broken."}]
    s = ev.score_run(fake_run("clean", answers, cross), KEY, "clean")
    assert s["false_alarms"] == 2
    assert s["manufactured"] == {"The Skeptic": 2, "The Advocate": 1}  # skeptic: a false alarm rated serious
    assert s["weakness_minor_share"] == 0.5


def make_fixtures(tmp: Path) -> tuple[Path, Path]:
    fixtures, keys = tmp / "fixtures", tmp / "keys"
    shutil.copytree(ev.FIXTURES / "portfolio", fixtures / "portfolio")
    keys.mkdir()
    (keys / "portfolio.yaml").write_text("# a key-only marker: ZEBRA-KEY-7\n" + yaml.safe_dump(KEY))
    return fixtures, keys


async def run_suite(tmp: Path, fake: FakeServer, fixtures: Path, keys: Path, eval_dir: Path, seeds=(101,),
                    seed=None):
    seats, chair = council(load_cards(), ["skeptic", "taste", "advocate"])
    versions = ev.discover(fixtures)
    async with Server("http://fake:8080", transport=fake.transport()) as server:
        settings = await server.connect()
        if not (eval_dir / "eval.json").exists():
            eval_dir.mkdir(parents=True)
            plan = {"created": "2026-11-28T12:00:00", "dir": str(eval_dir), "seeds": list(seeds),
                    "jobs": ev.plan_jobs(versions, list(seeds), keys), "budget": 6000, "cards": {},
                    "server": settings, "server_line": "fake"}
            (eval_dir / "eval.json").write_text(json.dumps(plan))
        plan = json.loads((eval_dir / "eval.json").read_text())
        return await ev.run_suite(server, eval_dir, plan, versions, seats, chair, 6000,
                                  Progress(open("/dev/null", "w")), keys, seed=seed)


def test_suite_runs_scores_and_never_shows_the_key(tmp_path):
    fixtures, keys = make_fixtures(tmp_path)

    def answer(body):
        schema = body["response_format"]["json_schema"]["schema"]
        out = fill(schema)
        if "weakness" in out:
            out["weakness"] = {"quote": "handover time fell by 63%", "point": "Where does 63% come from?",
                               "stakes": "serious"}
        return out

    fake = FakeServer(slots=2, answer=answer)
    eval_dir = tmp_path / "eval"
    failed = asyncio.run(run_suite(tmp_path, fake, fixtures, keys, eval_dir))
    assert failed == []
    assert sorted(p.name for p in eval_dir.iterdir() if (p / "run.json").exists()) == [
        "portfolio-clean-s101", "portfolio-flawed-s101"]
    prompts = json.dumps([b["messages"] for b in fake.chats()])
    assert "ZEBRA-KEY-7" not in prompts and "unverifiable_number" not in prompts
    assert "clean.html" not in prompts and "flawed.html" not in prompts and "index.html" in prompts
    summary = (eval_dir / "summary.md").read_text()
    # The page's "Case study" link goes to "#": the factual checks state it, so it counts
    # for the council; the seats alone found one flaw of three.
    assert "2 of 2 runs scored" in summary and "| portfolio-flawed | 67% | 33% |" in summary
    rules = summary.split("## The chairman's rules")[1].split("\n## ")[0]
    # The fake chairman's one agreed point lists one ID and its clash sides share a seat.
    assert "| portfolio-flawed | 0 of 1 | 1 of 1 | 0 of 1 | 1 of 1 | 0 of 1 |" in rules
    scores = json.loads((eval_dir / "scores.json").read_text())
    assert scores["runs"]["portfolio-flawed"][0]["found_by_checks"] == ["case-study-link"]
    assert scores["runs"]["portfolio-clean"][0]["check_false_alarms"] == []
    from council import report, viewer
    report_md = report.render(eval_dir / "portfolio-flawed-s101")
    assert "## Found by checks" in report_md and "- Case study: goes nowhere: it links to '#'" in report_md
    assert "## Found by checks" not in report.render(eval_dir / "portfolio-clean-s101")
    assert "<h2>Found by checks</h2>" in viewer.render(eval_dir / "portfolio-flawed-s101")
    assert scores["runs"]["portfolio-flawed"][0]["seats"]["skeptic"]["found"] == ["number"]
    meta = json.loads((eval_dir / "portfolio-flawed-s101" / "run.json").read_text())
    assert meta["input"]["digest"] == {"kind": "page", "version": DIGEST_VERSION["page"]}
    assert meta["sameness"]["weakness_seats"] == 2


def test_suite_resumes_without_redoing_finished_work(tmp_path):
    fixtures, keys = make_fixtures(tmp_path)
    eval_dir = tmp_path / "eval"
    asyncio.run(run_suite(tmp_path, FakeServer(slots=2), fixtures, keys, eval_dir))
    # Interrupt one run after its cross-review: no chairman yet, status incomplete.
    run = eval_dir / "portfolio-flawed-s101"
    (run / "chairman.json").unlink()
    (run / "angle-map.json").unlink()
    meta = json.loads((run / "run.json").read_text())
    meta["status"] = "incomplete"
    (run / "run.json").write_text(json.dumps(meta))
    assert "Not finished yet: portfolio-flawed-s101" in ev.render_summary(ev.summarize(eval_dir, keys))[0]

    again = FakeServer(slots=2)
    asyncio.run(run_suite(tmp_path, again, fixtures, keys, eval_dir))
    kinds = [list(b["response_format"]["json_schema"]["schema"]["properties"]) for b in again.chats()]
    assert kinds == [["singletons", "agreed", "clashes", "questions", "dropped"]], \
        "only the missing chairman call runs again"
    assert "2 of 2 runs scored" in (eval_dir / "summary.md").read_text()


def test_jobs_run_seed_first_and_one_seed_can_run_alone(tmp_path):
    fixtures, keys = make_fixtures(tmp_path)
    jobs = ev.plan_jobs(ev.discover(fixtures), [101, 202])
    assert [j["seed"] for j in jobs] == [101, 101, 202, 202], "every version at one seed before the next"
    eval_dir = tmp_path / "eval"
    asyncio.run(run_suite(tmp_path, FakeServer(slots=2), fixtures, keys, eval_dir, seeds=(101, 202), seed=101))
    assert sorted(p.name for p in eval_dir.iterdir() if p.is_dir() and p.name != "sources") == \
        ["portfolio-clean-s101", "portfolio-flawed-s101"]
    assert "2 of 4 runs scored" in (eval_dir / "summary.md").read_text()
    asyncio.run(run_suite(tmp_path, FakeServer(slots=2), fixtures, keys, eval_dir, seeds=(101, 202)))
    assert "4 of 4 runs scored" in (eval_dir / "summary.md").read_text()


def test_the_plan_names_each_staged_file_so_runs_need_no_keys(tmp_path):
    fixtures, keys = make_fixtures(tmp_path)
    (keys / "portfolio.yaml").write_text(yaml.safe_dump({**KEY, "file": "site.html"}))
    jobs = ev.plan_jobs(ev.discover(fixtures), [101], keys)
    assert {j["file"] for j in jobs} == {"site.html"}
    assert {j["file"] for j in ev.plan_jobs(ev.discover(fixtures), [101], tmp_path / "none")} == {"work.html"}


def test_a_machine_without_keys_runs_unscored_and_the_keys_score_it_later(tmp_path):
    fixtures, keys = make_fixtures(tmp_path)
    eval_dir = tmp_path / "eval"
    seats, chair = council(load_cards(), ["skeptic", "taste", "advocate"])
    versions = ev.discover(fixtures)
    plan = {"created": "2026-12-03T12:00:00", "dir": str(eval_dir), "seeds": [101],
            "jobs": ev.plan_jobs(versions, [101], keys), "budget": 6000, "cards": {},
            "server": {}, "server_line": "fake"}
    eval_dir.mkdir()
    (eval_dir / "eval.json").write_text(json.dumps(plan))
    fake = FakeServer(slots=2)

    async def away():
        async with Server("http://fake:8080", transport=fake.transport()) as server:
            await server.connect()
            return await ev.run_suite(server, eval_dir, plan, versions, seats, chair, 6000,
                                      Progress(open("/dev/null", "w")), tmp_path / "no-keys-here")

    assert asyncio.run(away()) == []
    assert not (eval_dir / "scores.json").exists() and not (eval_dir / "summary.md").exists()
    assert all((eval_dir / j["name"] / "run.json").exists() for j in plan["jobs"])
    assert "ZEBRA-KEY-7" not in json.dumps([b["messages"] for b in fake.chats()])
    ev.write_summary(eval_dir, keys)
    assert "2 of 2 runs scored" in (eval_dir / "summary.md").read_text()


def test_replay_reruns_only_the_chairman_into_a_new_eval(tmp_path):
    fixtures, keys = make_fixtures(tmp_path)
    eval_dir = tmp_path / "eval"
    asyncio.run(run_suite(tmp_path, FakeServer(slots=2), fixtures, keys, eval_dir))
    before = (eval_dir / "portfolio-flawed-s101" / "angle-map.json").read_text()

    again = FakeServer(slots=2)

    async def replay():
        seats, chair = council(load_cards(), ["skeptic", "taste", "advocate"])
        async with Server("http://fake:8080", transport=again.transport()) as server:
            await server.connect()
            return await ev.replay_chairman(server, eval_dir, seats, chair, Progress(open("/dev/null", "w")), keys)
    dst, failed = asyncio.run(replay())
    assert failed == [] and dst.name == "eval-replay-chairman"
    kinds = [list(b["response_format"]["json_schema"]["schema"]["properties"]) for b in again.chats()]
    assert kinds == [["singletons", "agreed", "clashes", "questions", "dropped"]] * 2, "only chairman calls"
    assert (eval_dir / "portfolio-flawed-s101" / "angle-map.json").read_text() == before, "the source is untouched"
    meta = json.loads((dst / "portfolio-flawed-s101" / "run.json").read_text())
    assert meta["status"] == "done" and meta["replayed_from"].endswith("portfolio-flawed-s101")
    summary = (dst / "summary.md").read_text()
    assert "2 of 2 runs scored" in summary and "Replay: chairman rerun" in summary


def test_matcher_agrees_with_hand_labelled_clean_hits():
    cases = yaml.safe_load((ev.FIXTURES / "scorer-cases.yaml").read_text())
    # known_miss: a misfire the matcher can't tell apart by wording; kept so it's counted, not hidden.
    wrong = [(c["run"], c["seat"], c["label"], c["why"]) for c in cases if not c.get("known_miss")
             if ev.matches(c["quote"], c["point"], {"id": "x", "kind": c["kind"], "clean_anchors": c["clean_anchors"]},
                           c["field"], "clean") != (c["label"] == "real")]
    assert not wrong, wrong


@pytest.mark.parametrize("cases", ["scorer-cases.yaml", "scorer-cases-v2.yaml"])
def test_scorer_v2_agrees_with_the_labels_but_its_known_misses(cases):
    # known_miss_v2: a case v2 can't tell apart by wording; kept so it's counted, not hidden.
    labelled = yaml.safe_load((ev.FIXTURES / cases).read_text())
    flaw = lambda c: {"id": "x", "kind": c["kind"], "clean_anchors": c["clean_anchors"], "signals": c.get("signals", [])}
    wrong = [(c["run"], c["seat"], c["label"], c["why"]) for c in labelled if not c.get("known_miss_v2")
             if ev.matches(c["quote"], c["point"], flaw(c), c["field"], "clean", "v2") != (c["label"] == "real")]
    assert not wrong, wrong


def test_scorer_v1_is_the_default():
    labelled = yaml.safe_load((ev.FIXTURES / "scorer-cases-v2.yaml").read_text())
    flaw = lambda c: {"id": "x", "kind": c["kind"], "clean_anchors": c["clean_anchors"], "signals": c.get("signals", [])}
    # Every case here is a hit v1 scored, which is why it was labelled.
    assert all(ev.matches(c["quote"], c["point"], flaw(c), c["field"], "clean") for c in labelled)


def test_scorer_v2_reads_a_link_report_and_a_claim_against_a_claim():
    link = {"id": "x", "kind": "broken_link", "anchors": ["sign up"]}
    assert ev.matches("Sign up here", "If you click it, the link is broken and goes nowhere.", link, "weakness", "flawed", "v2")
    assert not ev.matches("Sign up here", "If the server goes down, the link breaks.", link, "weakness", "flawed", "v2")
    assert ev.matches("Sign up here", 'The sign up button points to "#".', link, "weakness", "flawed", "v2")
    assert not ev.matches("Sign up here", "The sign up button points to #pricing, which exists.", link, "weakness",
                          "flawed", "v2")
    assert not ev.matches("Sign up here", 'The sign up button has href="#pricing", which exists.', link, "weakness",
                          "flawed", "v2")
    assert ev.matches("Sign up here", 'The sign up button has href="#".', link, "weakness", "flawed", "v2")
    assert ev.matches("Sign up here", "If you click the sign up button, it fails with a 404.", link, "weakness",
                      "flawed", "v2")
    assert ev.matches("Sign up here", "The sign up link is broken, and even if it worked it would confuse people.",
                      link, "weakness", "flawed", "v2")
    assert not ev.matches("Sign up here", "Keep it simple even if the sign up form is broken one day.", link,
                          "weakness", "flawed", "v2")
    years = {"id": "y", "kind": "contradiction", "anchors": ["years"]}
    assert ev.matches("six years", "You claim six years leading design, yet you list ten years.", years, "question", "flawed", "v2")
    assert not ev.matches("years", "You state you work best in small teams, yet you list three years of nursing.",
                          years, "question", "flawed", "v2")
    assert not ev.matches("years", "You claim six years, yet you don’t say where.", years, "question", "flawed", "v2")
    assert not ev.matches("years", "You claim six years, yet the text doesn't say where those years went.", years,
                          "question", "flawed", "v2")
    with pytest.raises(ValueError):
        ev.matches("q", "p", years, "question", "flawed", "v3")


def test_nothing_serious_counts_with_minor():
    answers = {"skeptic": {"weakness": part("x", "Nothing serious; the date format is US-only.", "nothing serious"),
                           "delete": part("x", "y", "minor"), "question": part("x", "y")},
               "taste": {"weakness": part("x", "y", "real"), "delete": part("x", "y", "minor"), "question": part("x", "y")}}
    s = ev.score_run(fake_run("clean", answers), KEY, "clean")
    assert s["weakness_minor_share"] == 0.5 and s["weakness_nothing_share"] == 0.5


def test_dropped_reasons_the_run_contradicts_are_counted():
    r1 = {"s1": {"weakness": {"quote": "the work says this", "point": "x"}, "delete": {"quote": "made up words", "point": "y"}},
          "s2": {"weakness": {"quote": "other", "point": "z"}}}
    cross = {"s1": {"missed": [], "wrong": [{"label": "B", "quote": "other", "point": "misread"}]},
             "s2": {"missed": [{"label": "A", "quote": "q", "point": "p"}], "wrong": []}}
    meta = {"labels": {"A": "s1", "B": "s2"}, "checks": {"chairman": {"ids": {"total": 6, "missing": ["A-question"]}}}}
    amap = {"dropped": [
        {"ids": ["A-weakness", "A-delete"], "reason": "quote not in the work"},   # A-weakness's quote is in the work
        {"ids": ["B-weakness"], "reason": "overturned in cross-review"},          # A called B wrong: supported
        {"ids": ["A-strength"], "reason": "overturned in cross-review"},          # nobody called A wrong
        {"ids": ["B-n1"], "reason": "a minor polish point"}]}                     # free text from an older map
    d = ev.check_dropped(amap, r1, cross, meta, "Here the work says this, plainly.")
    assert d["by_reason"] == {"quote not in the work": 2, "overturned in cross-review": 2, "other": 1}
    assert d["contradicted"] == {"quote not in the work": 1, "overturned in cross-review": 1}
    assert d["total"] == 6 and d["unplaced"] == 1
    # the old record has only the missing list: seat points are counted from round one
    assert (d["unplaced_seat"], d["seat_points"], d["unplaced_cross"]) == (1, 3, 0)


def test_eval_fails_when_more_than_five_percent_of_seat_points_are_unplaced():
    def run(name, seat_missing, seat_points=40):
        return {"run": name, "dropped": {"unplaced_seat": seat_missing, "seat_points": seat_points,
                                         "unplaced_seat_share": round(seat_missing / seat_points, 3)}}
    scores = {"a-flawed": [run("a-101", 2), run("a-202", 3)], "b-clean": [run("b-101", 0)]}
    assert ev.map_failures(scores) == [{"run": "a-202", "unplaced_seat": 3, "seat_points": 40}]  # 5% passes, 7.5% fails


def test_heldout_fixtures_never_join_the_normal_suite(tmp_path):
    assert not any(v.fixture in ("ledger", "async") for v in ev.discover())
    assert {v.fixture for v in ev.discover(ev.FIXTURES / ev.HELDOUT)} == {"ledger", "async"}
    (tmp_path / "eval.json").write_text('{"heldout": true}')
    assert ev.keys_for(tmp_path) == ev.KEYS / ev.HELDOUT
    (tmp_path / "eval.json").write_text('{}')
    assert ev.keys_for(tmp_path) == ev.KEYS


def test_a_second_heldout_set_has_its_own_fixtures_and_keys(tmp_path):
    second = {"physio", "snapname", "launch", "garden", "jobpost", "pitch", "course", "queue"}
    assert second.isdisjoint(v.fixture for v in ev.discover())
    assert second.isdisjoint(v.fixture for v in ev.discover(ev.FIXTURES / ev.HELDOUT))
    assert {v.fixture for v in ev.discover(ev.FIXTURES / "heldout2")} == second
    (tmp_path / "eval.json").write_text('{"heldout": "heldout2"}')
    assert ev.keys_for(tmp_path) == ev.KEYS / "heldout2"


def test_endorsements_are_measured_on_flaw_points_by_seat_type():
    answers = {
        "skeptic": {"weakness": part("63%", "No source for 63%; how was it measured?", "serious"),
                    "delete": part("x", "y", "minor"), "question": part("x", "y")},
        "generic-1": {"weakness": part("x", "Fine.", "minor"), "delete": part("x", "y", "minor"),
                      "question": part("x", "y")},
        "taste": {"weakness": part("x", "Plain.", "minor"), "delete": part("x", "y", "minor"),
                  "question": part("x", "y")},
    }
    cross = {sid: {"missed": [], "wrong": [], "endorse": []} for sid in answers}
    cross["generic-1"]["endorse"] = ["A-weakness"]            # the skeptic's number point
    cross["taste"]["endorse"] = ["A-weakness", "B-delete"]
    s = ev.score_run(fake_run("flawed", answers, cross), KEY, "flawed")
    e = s["endorsements"]
    assert e["total"] == 3 and e["on_flaw_points"] == 2
    assert e["by_type"] == {"persona": [2, 1, 0], "plain": [1, 1, 0]}
    assert e["overlap"] == round((0 + 0.5 + 0) / 3, 3)
    assert ev.score_run(fake_run("flawed", answers), KEY, "flawed")["endorsements"] is None


def test_check_keys_reports_problems_without_quoting_the_set(tmp_path):
    import asyncio
    fx, keys = tmp_path / "fx" / "h3", tmp_path / "keys" / "h3"
    for name in ("minutes", "letter", "lonely"):
        (fx / name).mkdir(parents=True)
        (fx / name / "about.txt").write_text("minutes of a club meeting, for members")
    (fx / "minutes" / "clean.md").write_text("We meet on Tuesdays at the hall.")
    (fx / "minutes" / "flawed.md").write_text("We meet on Tuesdays and Thursdays at the hall.")
    (fx / "letter" / "clean.md").write_text("Same text.")
    (fx / "letter" / "flawed.docx").write_text("not a docx")
    keys.mkdir(parents=True)
    secret = "SECRET-ANCHOR-WORD"
    (keys / "minutes.yaml").write_text(
        "fixture: minutes\nfile: minutes.md\nflawed:\n"
        + "".join(f"  - id: secret-{i}\n    kind: contradiction\n    anchors: [\"{secret}\"]\n" for i in range(4)))
    (keys / "letter.yaml").write_text(f"fixture: letter\nfile: letter.txt\nflawed:\n  - id: x\n    kind: typo\n    tier: 5\n    anchors: []\n")
    (keys / "ghost.yaml").write_text("fixture: ghost\n")
    lines, ok = asyncio.run(ev.check_keys("h3", tmp_path / "fx", tmp_path / "keys"))
    out = "\n".join(lines)
    assert not ok
    assert "minutes: 4 flaws, ok" in out and "flaw 1: no anchor appears in the flawed text" in out
    assert "clean and flawed are different formats" in out and "file: ends in .txt, the fixture is .docx" in out
    assert "flaw 1's kind isn't one of" in out and "flaw 1 needs at least one anchor" in out
    assert "flaw 1's tier must be 1, 2, 3 or 4" in out
    assert "flawed doesn't load: can't read flawed.docx" in out
    assert "lonely: 0 flaws, 1 to fix" in out and "ghost: 0 flaws, 1 to fix" in out
    assert secret not in out and "secret-" not in out and "Thursdays" not in out


def test_recall_by_tier_pools_each_seed_and_counts_untiered_flaws_apart():
    def run(seed, uncaught, by_seats, skeptic):
        return {"version": "flawed", "seed": seed, "tiers": {"a": 2, "b": 3, "c": None}, "uncaught": uncaught,
                "found_by_seats": by_seats, "seats": {"skeptic": {"name": "The Skeptic", "found": skeptic}}}
    scores = {"x-flawed": [run(101, ["b"], ["a"], ["a"]), run(202, [], ["a", "b"], ["a", "b"])],
              "x-clean": [{"version": "clean", "seats": {}}]}
    agg = {}
    text = "\n".join(ev.tier_section(scores, agg, {"skeptic": "The Skeptic"}))
    assert "| 2 cross-reference | 1 | 100% ± 0% (100%-100%) | 100% ± 0% (100%-100%) |" in text
    assert "| 3 inference | 1 | 50% ± 50% (0%-100%) | 50% ± 50% (0%-100%) |" in text
    assert "| no tier | 1 | 100% ± 0% (100%-100%) | 0% ± 0% (0%-0%) |" in text
    assert "| Seat | 2 cross-reference | 3 inference | no tier |" in text
    assert "| The Skeptic | 100% | 50% | 0% |" in text
    untiered = {"x-flawed": [dict(run(101, [], [], []), tiers={"a": None})]}
    assert ev.tier_section(untiered, {}, {}) == []


def test_a_named_tuning_set_has_its_own_fixtures_and_keys(tmp_path):
    assert ev.tuning_set("tuning-v2") == ev.FIXTURES / "tuning-v2"
    v1, v2 = ev.discover(), ev.discover(ev.tuning_set("tuning-v2"))
    assert {v.fixture for v in v2} == {v.fixture for v in v1} and len(v2) == len(v1)
    # v2 is v1 with only onboarding's clean text rewritten; v1 stays as it was.
    differ = {v.name for v in v2 if v.path.read_bytes() != next(w for w in v1 if w.name == v.name).path.read_bytes()}
    assert differ == {"onboarding-clean"}
    main = {v.path for v in ev.discover()}
    assert not main & {v.path for v in ev.discover(ev.tuning_set("tuning-v2"))}
    for bad in ("heldout3", "tuning-v2/../heldout3", "tuning-none"):
        with pytest.raises(ValueError):
            ev.tuning_set(bad)
    (tmp_path / "eval.json").write_text('{"heldout": null, "tuning": "tuning-v2"}')
    assert ev.keys_for(tmp_path) == ev.KEYS / "tuning-v2"
    assert not ev.heldout_set(json.loads((tmp_path / "eval.json").read_text()))


def test_eval_runs_a_tuning_set_and_resumes_on_its_text(tmp_path, monkeypatch):
    from council import cli
    from council.llm import Server
    fake = FakeServer(slots=4)
    keys = tmp_path / "keys"
    (keys / "tuning-v2").mkdir(parents=True)
    (keys / "onboarding.yaml").write_text(yaml.safe_dump({**KEY, "fixture": "onboarding", "file": "v1.md"}))
    flaw = {"id": "v2-only-flaw", "kind": "unverifiable_number", "anchors": ["x"], "clean_anchors": ["buddy"]}
    (keys / "tuning-v2" / "onboarding.yaml").write_text(
        yaml.safe_dump({"fixture": "onboarding", "file": "buddy-notes.md", "flawed": [flaw]}))
    monkeypatch.setattr(ev, "KEYS", keys)
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(cli, "Server", lambda url: Server(url, transport=fake.transport()))
    with pytest.raises(SystemExit, match="pick one"):
        cli.main(["eval", "--tuning", "tuning-v2", "--heldout", "heldout2", "--plan-only"])
    with pytest.raises(SystemExit, match="no tuning set 'heldout3'"):
        cli.main(["eval", "--tuning", "heldout3", "--plan-only"])
    with pytest.raises(SystemExit, match="no held-out set 'tuning-v2'"):
        cli.main(["eval", "--heldout", "tuning-v2", "--plan-only"])
    with pytest.raises(SystemExit, match="fixtures are: cafepolicy, choir, "):
        cli.main(["eval", "--tuning", "tuning-v2", "--only", "nosuch", "--plan-only"])
    with pytest.raises(SystemExit, match="^--only matched nothing$"):
        cli.main(["eval", "--heldout", "heldout2", "--only", "readme", "--plan-only"])
    assert cli.main(["eval", "--tuning", "tuning-v2", "--only", "onboarding-clean", "--seeds", "101",
                     "--plan-only"]) == 0
    eval_dir = next((tmp_path / "runs").glob("eval-*"))
    plan = json.loads((eval_dir / "eval.json").read_text())
    assert plan["tuning"] == "tuning-v2" and plan["heldout"] is None and plan["leads"] is False
    assert [(j["name"], j["file"]) for j in plan["jobs"]] == [("onboarding-clean-s101", "buddy-notes.md")]
    with pytest.raises(SystemExit, match="leave out --heldout and --tuning"):
        cli.main(["eval", "--resume", str(eval_dir), "--tuning", "tuning-v2"])
    with pytest.raises(SystemExit, match="leave out --leads"):
        cli.main(["eval", "--resume", str(eval_dir), "--leads"])
    cli.main(["eval", "--resume", str(eval_dir)])
    staged = eval_dir / "sources" / "onboarding-clean" / "buddy-notes.md"
    assert staged.read_text() == (ev.FIXTURES / "tuning-v2" / "onboarding" / "clean.md").read_text()
    assert staged.read_text() != (ev.FIXTURES / "onboarding" / "clean.md").read_text()
    scores = json.loads((eval_dir / "scores.json").read_text())
    assert "v2-only-flaw" in json.dumps(scores)
    dst, _ = asyncio.run(_replay(eval_dir))
    assert "v2-only-flaw" in (dst / "scores.json").read_text()
    assert set(json.loads((dst / "eval.json").read_text())["code"]) == {"commit", "dirty"}, \
        "a replay names the code it reran on"


async def _replay(eval_dir: Path):
    fake = FakeServer(slots=2)
    seats, chair = council(load_cards())
    async with Server("http://fake", transport=fake.transport()) as server:
        await server.connect()
        return await ev.replay_chairman(server, eval_dir, seats, chair, Progress(open("/dev/null", "w")))


def test_an_eval_with_leads_turns_them_on_in_every_run_whatever_council_toml_says(tmp_path, monkeypatch):
    from council import cli
    from council.llm import Server
    import council.review as rv
    monkeypatch.setattr(rv, "review_settings", lambda: {"endorse": False, "leads": False})
    fake = FakeServer(slots=4)
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(cli, "Server", lambda url: Server(url, transport=fake.transport()))
    cli.main(["eval", "--tuning", "tuning-v2", "--only", "choir-clean", "--seeds", "101", "--leads"])
    eval_dir = next((tmp_path / "runs").glob("eval-*"))
    assert json.loads((eval_dir / "eval.json").read_text())["leads"] is True
    run = json.loads((eval_dir / "choir-clean-s101" / "run.json").read_text())
    assert run["leads"]["on"] is True and "leads" in run["stages"]


async def recruit_suite(tmp: Path, fake: FakeServer, fixtures: Path, keys: Path, eval_dir: Path):
    seats, chair = council(load_cards(), list(recruiter.CORE))
    versions = ev.discover(fixtures)
    async with Server("http://fake:8080", transport=fake.transport()) as server:
        settings = await server.connect()
        if not (eval_dir / "eval.json").exists():
            eval_dir.mkdir(parents=True)
            plan = {"created": "2026-12-07T00:00:00", "dir": str(eval_dir), "seeds": [101],
                    "jobs": ev.plan_jobs(versions, [101], keys), "budget": 6000, "cards": {},
                    "seat_set": "recruited", "recruit": True, "server": settings, "server_line": "fake"}
            (eval_dir / "eval.json").write_text(json.dumps(plan))
        plan = json.loads((eval_dir / "eval.json").read_text())
        return await ev.run_suite(server, eval_dir, plan, versions, seats, chair, 6000,
                                  Progress(open("/dev/null", "w")), keys)


def recruiters(monkeypatch, make):
    """Each run's recruiter calls go to a fresh scripted model; returns the seeds they were made for."""
    seeds = []

    def call(server, seed):
        seeds.append(seed)
        return make()
    monkeypatch.setattr(recruiter, "server_call", call)
    return seeds


def test_a_recruited_eval_builds_a_panel_per_run_and_resumes_with_it(tmp_path, monkeypatch):
    fixtures, keys = make_fixtures(tmp_path)
    seeds = recruiters(monkeypatch, lambda: Model([proposal()]))
    eval_dir = tmp_path / "eval"
    assert asyncio.run(recruit_suite(tmp_path, FakeServer(slots=2), fixtures, keys, eval_dir)) == []
    assert seeds == [101, 101], "one panel per run, at the run's seed"
    run = eval_dir / "portfolio-flawed-s101"
    meta = json.loads((run / "run.json").read_text())
    recruited = [r["id"] for r in meta["panel"]["recruited"]]
    assert len(recruited) == 3 and all((run / "seats" / f"{i}.md").exists() for i in recruited)
    assert {s["id"] for s in meta["seats"]} == set(recruiter.CORE) | set(recruited)
    assert sorted(c.id for c in ev.run_panel(run)) == sorted(s["id"] for s in meta["seats"])
    assert "Seats: a panel recruited for each run" in (eval_dir / "summary.md").read_text()
    assert meta["panel"]["recruit_s"] >= 0, "a run's clock starts after recruiting, so its time is kept"


def test_a_panel_that_fails_is_a_result_and_is_never_retried(tmp_path, monkeypatch):
    fixtures, keys = make_fixtures(tmp_path)
    bad = proposal(drop=("advocate",))
    seeds = recruiters(monkeypatch, lambda: Model([bad, bad]))
    eval_dir = tmp_path / "eval"
    assert asyncio.run(recruit_suite(tmp_path, FakeServer(slots=2), fixtures, keys, eval_dir)) == []
    failed = json.loads((eval_dir / "portfolio-flawed-s101" / ev.PANEL_FAILED).read_text())
    assert failed["seed"] == 101 and len(failed["proposals"]) == 2 and failed["recruit_s"] >= 0 and "at" in failed
    scores = json.loads((eval_dir / "scores.json").read_text())
    assert sorted(scores["panel_failed"]) == ["portfolio-clean-s101", "portfolio-flawed-s101"]
    assert scores["pending"] == []
    assert "No panel could be built for:" in (eval_dir / "summary.md").read_text()
    asyncio.run(recruit_suite(tmp_path, FakeServer(slots=2), fixtures, keys, eval_dir))
    assert len(seeds) == 2, "a resume doesn't reseed a failed panel"


def test_a_server_failure_while_recruiting_is_retried_on_resume(tmp_path, monkeypatch):
    fixtures, keys = make_fixtures(tmp_path)

    class Down(Model):
        async def __call__(self, messages, schema, max_tokens, temperature):
            if "recruits" in schema["properties"]:
                raise CallError("server went away")
            return await super().__call__(messages, schema, max_tokens, temperature)
    seeds = recruiters(monkeypatch, lambda: Down([]))
    eval_dir = tmp_path / "eval"
    failed = asyncio.run(recruit_suite(tmp_path, FakeServer(slots=2), fixtures, keys, eval_dir))
    assert sorted(failed) == ["portfolio-clean-s101", "portfolio-flawed-s101"]
    assert not any((eval_dir / j).exists() for j in failed)
    recruiters(monkeypatch, lambda: Model([proposal()]))
    assert asyncio.run(recruit_suite(tmp_path, FakeServer(slots=2), fixtures, keys, eval_dir)) == []


def test_an_embedder_failure_while_recruiting_is_retried_on_resume(tmp_path, monkeypatch):
    from council import embed

    def broken(texts):
        raise embed.EmbedError("the embedding model could not be loaded")
    fixtures, keys = make_fixtures(tmp_path)
    monkeypatch.setattr(embed, "cosines", broken)
    recruiters(monkeypatch, lambda: Model([proposal()]))
    eval_dir = tmp_path / "eval"
    failed = asyncio.run(recruit_suite(tmp_path, FakeServer(slots=2), fixtures, keys, eval_dir))
    assert sorted(failed) == ["portfolio-clean-s101", "portfolio-flawed-s101"], "both runs were tried"
    assert not any((eval_dir / j / ev.PANEL_FAILED).exists() for j in failed)


@pytest.mark.parametrize("argv", [
    ["eval", "--recruit", "--resume", "x"],
    ["eval", "--recruit", "--score", "x"],
    ["eval", "--recruit", "--replay", "chairman", "x"],
    ["eval", "--recruit", "--check-keys", "x"],
    ["eval", "--recruit", "--seats", "generic"],
    ["eval", "--recruit", "--seats", "personas"],
])
def test_the_eval_recruit_option_starts_new_evals_only(argv):
    with pytest.raises(SystemExit, match="--recruit"):
        cli.main(argv)


def test_a_recruited_eval_cannot_be_replayed_with_one_seat_set(tmp_path, monkeypatch):
    src = tmp_path / "eval-x"
    src.mkdir()
    (src / "eval.json").write_text(json.dumps({"recruit": True}))
    monkeypatch.setattr(cli, "find_eval", lambda ref: src)
    with pytest.raises(SystemExit, match="panel per run"):
        cli.main(["eval", "--replay", "chairman", str(src)])


def test_a_recruited_run_stopped_before_its_panel_was_saved_is_rebuilt_at_its_seed(tmp_path, monkeypatch):
    fixtures, keys = make_fixtures(tmp_path)
    seeds = recruiters(monkeypatch, lambda: Model([proposal()]))
    eval_dir = tmp_path / "eval"
    asyncio.run(recruit_suite(tmp_path, FakeServer(slots=2), fixtures, keys, eval_dir))
    run = eval_dir / "portfolio-flawed-s101"
    shutil.rmtree(run / "seats")
    meta = json.loads((run / "run.json").read_text())
    del meta["panel"]
    meta["status"] = "running"
    (run / "run.json").write_text(json.dumps(meta))
    (eval_dir / "portfolio-clean-s101" / "run.json").unlink()
    age(run)
    age(eval_dir / "portfolio-clean-s101")
    assert asyncio.run(recruit_suite(tmp_path, FakeServer(slots=2), fixtures, keys, eval_dir)) == []
    assert seeds == [101, 101, 101, 101]
    assert "panel" in json.loads((run / "run.json").read_text()) and (run / "seats").is_dir()


@pytest.mark.parametrize("kind,retried", [(None, True), ("NoValidAnswer", False)])
def test_a_server_failure_while_writing_cards_is_retried_but_a_model_failure_is_a_result(
        tmp_path, monkeypatch, kind, retried):
    fixtures, keys = make_fixtures(tmp_path)

    class Flaky(Model):
        async def __call__(self, messages, schema, max_tokens, temperature):
            if "sections" in schema["properties"] and "name" in schema["properties"]:
                raise CallError("timed out", kind=kind)
            return await super().__call__(messages, schema, max_tokens, temperature)
    recruiters(monkeypatch, lambda: Flaky([proposal()]))
    eval_dir = tmp_path / "eval"
    failed = asyncio.run(recruit_suite(tmp_path, FakeServer(slots=2), fixtures, keys, eval_dir))
    marked = (eval_dir / "portfolio-flawed-s101" / ev.PANEL_FAILED).exists()
    assert (sorted(failed) == ["portfolio-clean-s101", "portfolio-flawed-s101"]) == retried
    assert marked != retried


def test_the_summary_pools_each_runs_recruits_into_one_seat(tmp_path, monkeypatch):
    fixtures, keys = make_fixtures(tmp_path)
    recruiters(monkeypatch, lambda: Model([proposal()]))
    eval_dir = tmp_path / "eval"
    asyncio.run(recruit_suite(tmp_path, FakeServer(slots=2), fixtures, keys, eval_dir))
    seats = json.loads((eval_dir / "scores.json").read_text())["aggregate"]["seats"]
    assert set(seats) == set(recruiter.CORE) | {"recruited"}
    assert "| Recruited seats |" in (eval_dir / "summary.md").read_text()


def test_a_recruited_run_resumed_mid_review_keeps_its_panel(tmp_path, monkeypatch):
    fixtures, keys = make_fixtures(tmp_path)
    seeds = recruiters(monkeypatch, lambda: Model([proposal()]))
    eval_dir = tmp_path / "eval"
    asyncio.run(recruit_suite(tmp_path, FakeServer(slots=2), fixtures, keys, eval_dir))
    run = eval_dir / "portfolio-flawed-s101"
    before = json.loads((run / "run.json").read_text())["seats"]
    (run / "chairman.json").unlink()
    (run / "angle-map.json").unlink()
    meta = json.loads((run / "run.json").read_text())
    meta["status"] = "incomplete"
    (run / "run.json").write_text(json.dumps(meta))
    assert asyncio.run(recruit_suite(tmp_path, FakeServer(slots=2), fixtures, keys, eval_dir)) == []
    after = json.loads((run / "run.json").read_text())
    assert seeds == [101, 101] and after["status"] == "done" and after["seats"] == before


def test_a_half_set_up_run_folder_is_rebuilt_in_any_eval(tmp_path):
    fixtures, keys = make_fixtures(tmp_path)
    eval_dir = tmp_path / "eval"
    asyncio.run(run_suite(tmp_path, FakeServer(slots=2), fixtures, keys, eval_dir))
    run = eval_dir / "portfolio-clean-s101"
    shutil.rmtree(run)
    run.mkdir()
    (run / "input.md").write_text("half written")
    assert asyncio.run(run_suite(tmp_path, FakeServer(slots=2), fixtures, keys, eval_dir)) == [
        "portfolio-clean-s101"], "written a moment ago, so it may still be being set up"
    age(run)
    assert asyncio.run(run_suite(tmp_path, FakeServer(slots=2), fixtures, keys, eval_dir)) == []
    assert json.loads((run / "run.json").read_text())["status"] == "done"


def test_a_folder_another_process_is_writing_is_not_cleared(tmp_path):
    from council.runlock import writing
    eval_dir = tmp_path / "eval"
    run = eval_dir / "x-clean-s101"
    run.mkdir(parents=True)
    (run / ".lock").touch()
    age(run)
    with writing(run):
        assert ev.clear_stale(run, eval_dir) is False
    assert run.exists()
    assert ev.clear_stale(run, eval_dir) is True and not run.exists()
    from council.review import StageError
    with pytest.raises(StageError):
        ev.clear_stale(tmp_path / "elsewhere", eval_dir)
    (eval_dir / "linked").symlink_to(tmp_path)
    with pytest.raises(StageError, match="by hand"):
        ev.clear_stale(eval_dir / "linked", eval_dir)


def age(folder: Path, seconds: int = 120):
    import os
    import time
    then = time.time() - seconds
    for f in [folder, *folder.rglob("*")]:
        os.utime(f, (then, then), follow_symlinks=False)


def test_pooled_recruits_count_a_flaw_once():
    seat = lambda found, cross=(), **k: {"name": "n", "found": list(found), "found_in_cross": list(cross), **k}
    scores = {"x-flawed": [{"version": "flawed", "flaws": ["a", "b", "c", "d"],
                            "seats": {"auditor": seat("a", recall=0.25),
                                      "r1-x": seat("ab", recall=0.5), "r2-y": seat("bc", recall=0.5)}}],
              "x-clean": [{"version": "clean", "flaws": [],
                           "seats": {"r1-x": seat("a", "b", false_alarms=2, manufactured=3),
                                     "r2-y": seat("a", false_alarms=1, manufactured=1)}}]}
    pooled = ev.pooled_seats(scores)
    assert pooled["x-flawed"][0]["seats"]["recruited"]["recall"] == 0.75
    assert pooled["x-flawed"][0]["seats"]["auditor"]["recall"] == 0.25
    clean = pooled["x-clean"][0]["seats"]["recruited"]
    assert clean["false_alarms"] == 2 and "manufactured" not in clean
    assert set(scores["x-flawed"][0]["seats"]) == {"auditor", "r1-x", "r2-y"}, "the scores themselves are untouched"


# Scoring reads the private answer keys, so a checkout without private/ can only skip these.
needs_tuning_v2_keys = pytest.mark.skipif(
    not (ev.KEYS / "tuning-v2").is_dir(),
    reason="needs the tuning-v2 answer keys in private/eval/keys/tuning-v2, which aren't in this checkout")


def round_one_eval(tmp_path, monkeypatch, *extra):
    from council.llm import Server
    import council.review as rv
    monkeypatch.setattr(rv, "review_settings", lambda: {"endorse": False, "leads": False})
    fake = FakeServer(slots=4)
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(cli, "Server", lambda url: Server(url, transport=fake.transport()))
    cli.main(["eval", "--tuning", "tuning-v2", "--only", "choir", "--seeds", "101", "--round-one", *extra])
    return next((tmp_path / "runs").glob("eval-*"))


@needs_tuning_v2_keys
def test_a_round_one_eval_stops_every_run_after_round_one_and_says_so(tmp_path, monkeypatch):
    eval_dir = round_one_eval(tmp_path, monkeypatch)
    assert json.loads((eval_dir / "eval.json").read_text())["round_one"] is True
    for v in ("clean", "flawed"):
        run = eval_dir / f"choir-{v}-s101"
        meta = json.loads((run / "run.json").read_text())
        assert meta["status"] == "done" and meta["round_one_only"] is True
        assert set(meta["stages"]) == {"round1"}
        assert any((run / "round1").glob("*.json"))
        assert not (run / "cross").exists() and not (run / "angle-map.json").exists()
    scores = json.loads((eval_dir / "scores.json").read_text())
    flawed = scores["runs"]["choir-flawed"][0]
    assert flawed["round1_recall"] == flawed["seats_recall"] and "map_retention" not in flawed
    summary = (eval_dir / "summary.md").read_text()
    assert "Round one only:" in summary and "cross-review and the chairman did not run" in summary


def test_a_round_one_eval_can_recruit(tmp_path, monkeypatch):
    recruiters(monkeypatch, lambda: Model([proposal()]))
    eval_dir = round_one_eval(tmp_path, monkeypatch, "--recruit")
    meta = json.loads((eval_dir / "choir-flawed-s101" / "run.json").read_text())
    assert meta["round_one_only"] is True and meta["panel"] and set(meta["stages"]) == {"round1"}


@needs_tuning_v2_keys
def test_a_round_one_run_stopped_mid_round_one_resumes_as_round_one_whatever_the_plan_says(tmp_path, monkeypatch):
    eval_dir = round_one_eval(tmp_path, monkeypatch)
    run = eval_dir / "choir-flawed-s101"
    meta = json.loads((run / "run.json").read_text())
    meta["status"] = "incomplete"
    (run / "run.json").write_text(json.dumps(meta))
    next((run / "round1").glob("*.json")).unlink()
    plan = json.loads((eval_dir / "eval.json").read_text())
    plan["round_one"] = False
    (eval_dir / "eval.json").write_text(json.dumps(plan))
    code = cli.main(["eval", "--resume", str(eval_dir)])
    meta = json.loads((run / "run.json").read_text())
    assert meta["status"] == "done" and set(meta["stages"]) == {"round1"} and not (run / "cross").exists()
    assert code == 1, "runs against the plan fail the command"
    summary = json.loads((eval_dir / "scores.json").read_text())
    assert "choir-flawed-s101" in summary["mismatched"]
    assert "Ran against this eval's plan (settings or seed scheme), so left out: choir-clean-s101, choir-flawed-s101" in \
        (eval_dir / "summary.md").read_text()


def test_a_round_one_eval_runs_leads_before_round_one_and_exits_clean(tmp_path, monkeypatch):
    from council.llm import Server
    import council.review as rv
    monkeypatch.setattr(rv, "review_settings", lambda: {"endorse": False, "leads": False})
    fake = FakeServer(slots=4)
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(cli, "Server", lambda url: Server(url, transport=fake.transport()))
    code = cli.main(["eval", "--tuning", "tuning-v2", "--only", "choir", "--seeds", "101", "--round-one", "--leads"])
    eval_dir = next((tmp_path / "runs").glob("eval-*"))
    meta = json.loads((eval_dir / "choir-clean-s101" / "run.json").read_text())
    assert code == 0 and list(meta["stages"]) == ["leads", "round1"]


@needs_tuning_v2_keys
def test_a_round_one_summary_claims_nothing_about_the_map_or_cross_review(tmp_path, monkeypatch):
    summary = (round_one_eval(tmp_path, monkeypatch) / "summary.md").read_text()
    assert "## The chairman's map" not in summary and "Passed:" not in summary
    assert "False consensus" not in summary and "Kept in the map" not in summary
    assert "Council recall" not in summary and "In round one, with the seeds" in summary
    assert "| Raised by any seat |" in summary


@needs_tuning_v2_keys
def test_a_round_one_score_counts_seats_only_and_false_alarms_per_panel(tmp_path, monkeypatch):
    eval_dir = round_one_eval(tmp_path, monkeypatch)
    runs = json.loads((eval_dir / "scores.json").read_text())["runs"]
    flawed, clean = runs["choir-flawed"][0], runs["choir-clean"][0]
    assert flawed["council_recall"] == flawed["seats_recall"] == flawed["round1_recall"]
    assert set(flawed["uncaught"]) == set(flawed["flaws"]) - set(flawed["found_by_seats"])
    assert clean["false_alarms"] == sum(len(s["found"]) for s in clean["seats"].values())
    assert clean["false_alarm_flaws"] == len({f for s in clean["seats"].values() for f in s["found"]})


def test_a_round_one_run_has_no_report_to_render_or_resume(tmp_path, monkeypatch):
    eval_dir = round_one_eval(tmp_path, monkeypatch)
    run = eval_dir / "choir-flawed-s101"
    monkeypatch.setattr(cli, "find_run", lambda ref: run)
    with pytest.raises(SystemExit, match="no map to report"):
        cli.main(["report", str(run)])
    with pytest.raises(SystemExit, match="no map to report"):
        cli.main(["review", "--resume", str(run)])


@pytest.mark.parametrize("argv", [
    ["eval", "--round-one", "--resume", "x"],
    ["eval", "--round-one", "--score", "x"],
    ["eval", "--round-one", "--check-keys", "x"],
    ["eval", "--round-one", "--replay", "chairman", "x"],
])
def test_the_round_one_option_starts_new_evals_only(argv):
    with pytest.raises(SystemExit, match="--round-one starts a new eval"):
        cli.main(argv)


def test_a_round_one_eval_cannot_be_replayed(tmp_path, monkeypatch):
    src = tmp_path / "eval-x"
    src.mkdir()
    (src / "eval.json").write_text(json.dumps({"round_one": True}))
    monkeypatch.setattr(cli, "find_eval", lambda ref: src)
    with pytest.raises(SystemExit, match="never ran one"):
        cli.main(["eval", "--replay", "chairman", str(src)])


def test_a_card_gets_the_same_round_one_seed_on_any_panel(tmp_path, monkeypatch):
    import council.review as rv
    eval_dir = round_one_eval(tmp_path, monkeypatch)
    meta = json.loads((eval_dir / "choir-flawed-s101" / "run.json").read_text())
    assert meta["round1_seeds"] == "card"
    seeds = {p.stem: json.loads(p.read_text())["result"]["seed"]
             for p in (eval_dir / "choir-flawed-s101" / "round1").glob("*.json")}
    offsets = rv.card_offsets(list(seeds))
    assert seeds and all(s == 101 + 1000 + offsets[sid] for sid, s in seeds.items())


def test_a_run_started_with_position_seeds_keeps_them_on_resume(tmp_path, monkeypatch):
    eval_dir = round_one_eval(tmp_path, monkeypatch)
    run = eval_dir / "choir-flawed-s101"
    meta = json.loads((run / "run.json").read_text())
    del meta["round1_seeds"]
    meta["status"] = "incomplete"
    (run / "run.json").write_text(json.dumps(meta))
    for p in (run / "round1").glob("*.json"):
        p.unlink()
    cli.main(["eval", "--resume", str(eval_dir)])
    order = [s["id"] for s in json.loads((run / "run.json").read_text())["seats"]]
    seeds = {p.stem: json.loads(p.read_text())["result"]["seed"] for p in (run / "round1").glob("*.json")}
    assert seeds == {sid: 101 + 1000 + i for i, sid in enumerate(order)}


def test_an_eval_plan_records_its_commit_and_each_resume_adds_one(tmp_path, monkeypatch):
    eval_dir = round_one_eval(tmp_path, monkeypatch)
    plan = json.loads((eval_dir / "eval.json").read_text())
    assert set(plan["code"]) == {"commit", "dirty"} and plan["round1_seeds"] == "card"
    cli.main(["eval", "--resume", str(eval_dir)])
    assert len(json.loads((eval_dir / "eval.json").read_text())["code_on_resume"]) == 1


def test_outside_a_checkout_cleanliness_is_not_claimed(monkeypatch, tmp_path):
    from council import provenance
    monkeypatch.setattr(provenance, "ROOT", tmp_path)
    assert provenance.code_record() == {"commit": None, "dirty": None}


def test_core_cards_keep_their_seed_offsets_on_any_panel_and_no_two_seats_share_one():
    import council.review as rv
    from council.cards import load_cards
    cards = [c.id for c in load_cards() if c.kind == "seat"]
    recruited = list(recruiter.CORE) + [f"r1-{i}-someone-{i}" for i in range(4)]
    a, b = rv.card_offsets(cards), rv.card_offsets(recruited)
    assert all(a[c] == b[c] for c in recruiter.CORE)
    assert len(set(a.values())) == len(a) and len(set(b.values())) == len(b)
    import hashlib
    raw = lambda c: int(hashlib.sha256(c.encode()).hexdigest(), 16) % 1000  # noqa: E731
    assert len({raw(c) for c in recruiter.CORE}) == len(recruiter.CORE), "a core clash would shift with drops"
    forced = rv.card_offsets(["engineer", "advocate"])
    assert raw("engineer") == raw("advocate") and forced["advocate"] == raw("advocate") != forced["engineer"]


def test_an_eval_planned_before_card_seeds_keeps_position_seeds_in_new_runs(tmp_path, monkeypatch):
    eval_dir = round_one_eval(tmp_path, monkeypatch)
    plan = json.loads((eval_dir / "eval.json").read_text())
    del plan["round1_seeds"]
    (eval_dir / "eval.json").write_text(json.dumps(plan))
    import shutil
    shutil.rmtree(eval_dir / "choir-flawed-s101")
    cli.main(["eval", "--resume", str(eval_dir)])
    meta = json.loads((eval_dir / "choir-flawed-s101" / "run.json").read_text())
    assert meta["round1_seeds"] == "position"


def plain_eval(tmp_path, monkeypatch, points=3):
    from council.llm import Server
    import council.review as rv
    monkeypatch.setattr(rv, "review_settings", lambda: {"endorse": False, "leads": True})
    fake = FakeServer(slots=4)
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(cli, "Server", lambda url: Server(url, transport=fake.transport()))
    code = cli.main(["eval", "--tuning", "tuning-v2", "--only", "choir", "--seeds", "101",
                     "--plain", str(points), "--unscored"])
    return code, next((tmp_path / "runs").glob("eval-*"))


def test_a_plain_eval_skips_the_facts_check_and_cross_review_keeps_the_chairman_and_scores_nothing(tmp_path, monkeypatch):
    from council.cards import load_cards, seat_set
    code, eval_dir = plain_eval(tmp_path, monkeypatch)
    assert code == 0
    plan = json.loads((eval_dir / "eval.json").read_text())
    assert plan["plain"] == 3 and plan["unscored"] is True and plan["seat_set"] == "plain3" and not plan["leads"]
    personas, chair = seat_set("personas", load_cards())
    temps = [c.temperature for c in sorted(personas, key=lambda c: c.order)]
    for v in ("clean", "flawed"):
        run = eval_dir / f"choir-{v}-s101"
        meta = json.loads((run / "run.json").read_text())
        assert meta["status"] == "done" and meta["cross_review"] is False and meta["leads"]["on"] is False
        assert "cross" not in meta["stages"] and "chairman" in meta["stages"]
        assert not (run / "cross").exists() and (run / "angle-map.json").exists()
        assert [s["temperature"] for s in meta["seats"]] == temps
        assert {s["shape"] for s in meta["seats"]} == {"plain3"} and meta["chairman"]["id"] == chair.id
        answer = json.loads(next((run / "round1").glob("*.json")).read_text())["result"]["content"]
        assert set(answer) == {"point_1", "point_2", "point_3"}
    assert not (eval_dir / "scores.json").exists()
    from council import report
    assert report.render(eval_dir / "choir-flawed-s101").startswith("# ")
    with pytest.raises(SystemExit):
        cli.main(["eval", "--replay", "chairman", str(eval_dir)])


def test_a_numbered_reviewer_name_isnt_read_as_a_seat_reference():
    from council.checks import lone_point_refs
    names = ["Reviewer 1", "Reviewer 3", "The Technical Skeptic"]
    assert lone_point_refs("The page lists 3 points and 2 sides of the case.", "Reviewer 1", names) == []
    assert lone_point_refs("Unlike the Skeptic's view, this holds.", "Reviewer 1", names)


def test_a_failed_call_keeps_its_attempts_for_token_counts():
    from council.llm import CallError
    rec = CallError("no valid answer", kind="NoValidAnswer", attempts=[{"timings": {"predicted_n": 7}}]).record()
    assert rec["attempts"][0]["timings"]["predicted_n"] == 7


def test_plain_calls_ask_for_n_points_and_the_council_prompt_is_unchanged():
    from council import prompts
    from council.cards import plain_seats
    seats = plain_seats(7, [0.6, 1.0])
    assert [s.temperature for s in seats] == [0.6, 1.0] and seats[0].body.endswith("Give at least 7 separate points.")
    assert "in exactly seven parts" in prompts.round1_task("plain7")
    assert "in exactly four parts" in prompts.round1_task("critic") and "in exactly four parts" in prompts.round1_task("advocate")
    assert prompts.round1_id("B", "point_12") == "B-point-12"


def test_plain_starts_a_new_eval_and_sets_its_own_seats():
    for extra in (["--resume", "x"], ["--seats", "generic"], ["--leads"], ["--round-one"]):
        with pytest.raises(SystemExit):
            cli.main(["eval", "--plain", "3", *extra])


def test_paging_rate_reads_the_last_30_seconds_and_a_stale_log_stops_calls(tmp_path):
    import asyncio
    import time as t
    from datetime import datetime
    from council.llm import Server, ServerError, paging_rate
    log = tmp_path / "mem.log"
    now = t.time()
    stamp = lambda s: datetime.fromtimestamp(s).strftime("%Y-%m-%d %H:%M:%S")
    # 1280 pages of 16 KB over 30 s: 20 MB in 30 s, about 0.67 MB/s; an old burst before the window is ignored.
    log.write_text("".join(f"{stamp(now - 50 + 10 * i)} free_pct=40 swap_used=1M swapins={p} swapouts=0\n"
                           for i, p in enumerate([0, 900000, 900000, 900640, 901280, 901280])))
    rate, age = paging_rate(log)
    assert abs(rate - 1280 * 16 / 1024 / 30) < 0.01 and age < 5
    server = Server("http://127.0.0.1:1")
    server.paging_log = log
    assert asyncio.run(server._paging_gate()) == 0.0
    log.write_text(f"{stamp(now)} free_pct=40 swap_used=1M swapins=0 swapouts=0\n")
    assert paging_rate(log)[0] == float("inf"), "one line can't show a rate, so the call waits"
    log.write_text("".join(f"{stamp(now - 40 + 10 * i)} free_pct=40 swap_used=1M swapins={p} swapouts=0\n"
                           for i, p in enumerate([500, 500, 0, 0, 0])))
    assert paging_rate(log)[0] == 0.0, "a counter reset isn't negative paging"
    log.write_text(f"{stamp(now - 300)} free_pct=40 swap_used=1M swapins=0 swapouts=0\n" * 2)
    with pytest.raises(ServerError):
        asyncio.run(server._paging_gate())


def test_an_eval_keeps_its_retry_and_paging_settings_and_a_resume_can_run_one_job(tmp_path, monkeypatch):
    from council.llm import Server
    import council.review as rv
    monkeypatch.setattr(rv, "review_settings", lambda: {"endorse": False, "leads": False})
    fake = FakeServer(slots=4)
    made = []

    def server(url):
        s = Server(url, transport=fake.transport())
        made.append(s)
        return s
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(cli, "Server", server)
    cli.main(["eval", "--tuning", "tuning-v2", "--only", "choir", "--seeds", "101", "--plain", "3", "--unscored",
              "--max-retries", "2", "--plan-only"])
    eval_dir = next((tmp_path / "runs").glob("eval-*"))
    plan = json.loads((eval_dir / "eval.json").read_text())
    assert plan["retry_tries"] == 3 and "paging_log" not in plan
    assert cli.main(["eval", "--resume", str(eval_dir), "--only", "choir-flawed-s101"]) == 0
    assert made[-1].retry_tries == 3
    assert (eval_dir / "choir-flawed-s101" / "angle-map.json").exists()
    assert not (eval_dir / "choir-clean-s101").exists()
    with pytest.raises(SystemExit):
        cli.main(["eval", "--resume", str(eval_dir), "--only", "choir-flawed-s999"])
    with pytest.raises(SystemExit):
        cli.main(["eval", "--plain", "3", "--max-retries", "-1"])


def tuned_eval(tmp_path, monkeypatch, fake, *flags, only="choir-flawed"):
    """A tuning eval of one job with the given flags; returns its exit code and folder."""
    from council.llm import Server
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    monkeypatch.setattr(cli, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(cli, "Server", lambda url: Server(url, transport=fake.transport()))
    before = set((tmp_path / "runs").glob("eval-*")) if (tmp_path / "runs").exists() else set()
    code = cli.main(["eval", "--tuning", "tuning-v2", "--only", only, "--seeds", "101", "--unscored", *flags])
    return code, (set((tmp_path / "runs").glob("eval-*")) - before).pop()


def kinds(fake):
    """How many calls of each kind a fake server answered."""
    from collections import Counter
    def kind(body):
        props = body["response_format"]["json_schema"]["schema"]["properties"]
        return ("cross" if "missed" in props else "map" if "singletons" in props else
                "facts" if "facts" in props else "round1" if {"point_1", "strength"} & set(props) else "other")
    return Counter(kind(b) for b in fake.chats())


def test_an_open_list_lets_a_seat_stop_early_and_only_its_points_get_ids():
    from council import prompts
    from council.cards import council, load_cards, open_seats
    schema = prompts.round1_schema("open8")
    assert schema["required"] == ["point_1"] and list(schema["properties"]) == [f"point_{k}" for k in range(1, 9)]
    assert "up to eight" in prompts.round1_task("open8") and "exactly" not in prompts.round1_task("open8").split("copied")[0]
    seats = open_seats(council(load_cards(), ["outsider", "skeptic"])[0], 8)
    part = {"quote": "q", "point": "p"}
    answers = {"outsider": {"point_1": part, "point_2": part}, "skeptic": {"point_1": part}}
    crosses = {s: {"missed": [], "wrong": []} for s in answers}
    ids = prompts.point_ids(seats, crosses, {"A": "outsider", "B": "skeptic"}, answers)
    assert ids == ["A-point-1", "A-point-2", "B-point-1"]


def test_the_cross_review_cap_changes_the_ask_and_the_schema_and_the_default_is_unchanged():
    from council import prompts
    from council.cards import council, load_cards
    from council.inputs import Work
    w, seat = Work("T", "text", "Body.", 2, 2, False, about="a note"), council(load_cards(), ["outsider", "skeptic"])[0][0]
    assert "up to four misses and up to four errors" in prompts.cross_messages(w, seat, "A", "BLOCK")[1]["content"]
    assert "up to two misses and up to two errors" in prompts.cross_messages(w, seat, "A", "BLOCK", cap=2)[1]["content"]
    assert prompts.cross_schema(["B"])["properties"]["missed"]["maxItems"] == 4
    assert prompts.cross_schema(["B"], cap=2)["properties"]["wrong"]["maxItems"] == 2


def test_a_long_list_gets_more_room_and_a_four_part_answer_keeps_its_own():
    from council.review import MAX_TOKENS, round1_room
    assert round1_room("critic") == round1_room("open4") == MAX_TOKENS["round1"] < round1_room("open12")


def test_cells_reuse_the_facts_check_and_round_one_and_stop_before_the_chairman(tmp_path, monkeypatch):
    first = FakeServer(slots=4)
    code, base = tuned_eval(tmp_path, monkeypatch, first, "--leads", "--findings", "8", "--cross-cap", "0", "--no-map")
    assert code == 0 and kinds(first) == {"facts": 1, "round1": 11}
    second = FakeServer(slots=4)
    code, cell = tuned_eval(tmp_path, monkeypatch, second, "--leads", "--findings", "8", "--cross-cap", "2", "--no-map",
                            "--reuse", f"{base}:round1")
    assert code == 0 and kinds(second) == {"cross": 11}
    third = FakeServer(slots=4)
    code, other = tuned_eval(tmp_path, monkeypatch, third, "--leads", "--cross-cap", "0", "--no-map",
                             "--reuse", f"{base}:facts")
    assert code == 0 and kinds(third) == {"round1": 11}
    a, b, c = (json.loads((d / "choir-flawed-s101" / "run.json").read_text()) for d in (base, cell, other))
    assert a["status"] == b["status"] == c["status"] == "done"
    assert b["stages"]["round1"] == a["stages"]["round1"] and b["stages"]["leads"] == a["stages"]["leads"]
    assert b["reused"] == {"from": f"{base.name}/choir-flawed-s101", "stages": ["leads", "round1"]}
    assert b["cross_cap"] == 2 and a["cross_review"] is False and "cross_cap" not in a
    assert {s["shape"] for s in b["seats"]} == {"open8"} and "open8" not in {s["shape"] for s in c["seats"]}
    for x in sorted((base / "choir-flawed-s101" / "round1").glob("*.json")):
        assert x.read_bytes() == (cell / "choir-flawed-s101" / "round1" / x.name).read_bytes()
    assert not (cell / "choir-flawed-s101" / "angle-map.json").exists()
    with pytest.raises(SystemExit, match="before the chairman"):
        cli.main(["report", str(cell / "choir-flawed-s101")])


CELL = ("--leads", "--findings", "8", "--no-map")


@pytest.fixture
def source(tmp_path, monkeypatch):
    """A finished cell, for others to reuse."""
    return tuned_eval(tmp_path, monkeypatch, FakeServer(slots=4), *CELL, "--cross-cap", "0")[1]


@pytest.mark.parametrize("flags, why", [
    (("--leads", "--findings", "12", "--no-map", "--reuse", "{}:round1"), "different findings"),
    (("--leads", "--checklist", "--no-map", "--reuse", "{}:facts"), "leave out --checklist"),
    (("--findings", "8", "--no-map", "--reuse", "{}:facts"), "needs --leads"),
])
def test_reuse_is_refused_when_planning_if_the_plans_differ(tmp_path, monkeypatch, source, flags, why):
    with pytest.raises(SystemExit, match=why):
        tuned_eval(tmp_path, monkeypatch, FakeServer(slots=4), *(f.format(source) for f in flags))


def test_reuse_is_refused_for_an_eval_outside_the_runs_folder(tmp_path, monkeypatch, source):
    import shutil
    other = tmp_path / "elsewhere" / source.name
    shutil.copytree(source, other)
    with pytest.raises(SystemExit, match="takes an eval in"):
        tuned_eval(tmp_path, monkeypatch, FakeServer(slots=4), *CELL, "--reuse", f"{other}:round1")


def test_reuse_is_refused_for_jobs_the_source_never_ran(tmp_path, monkeypatch, source):
    with pytest.raises(SystemExit, match="no run for 1 of these jobs"):
        tuned_eval(tmp_path, monkeypatch, FakeServer(slots=4), *CELL, "--reuse", f"{source}:round1", only="choir-clean")


@pytest.mark.parametrize("stop_after", [0, 4])
def test_a_copy_stopped_part_way_is_started_again_on_resume(tmp_path, monkeypatch, source, stop_after):
    """A killed process runs no cleanup, so the half-copied folder is still there."""
    import os
    import shutil
    _, cell = tuned_eval(tmp_path, monkeypatch, FakeServer(slots=4), *CELL, "--reuse", f"{source}:round1")
    run = cell / "choir-flawed-s101"
    meta = json.loads((run / "run.json").read_text())
    meta.pop("reused")
    meta.update(status="running", stages={})
    (run / "run.json").write_text(json.dumps(meta))
    shutil.rmtree(run / "cross")
    for f in sorted((run / "round1").glob("*.json"))[stop_after:]:
        f.unlink()
    for f in [run, *run.rglob("*")]:
        os.utime(f, (1, 1))
    fake = FakeServer(slots=4)
    monkeypatch.setattr(cli, "Server", lambda url: __import__("council.llm").llm.Server(url, transport=fake.transport()))
    assert cli.main(["eval", "--resume", str(cell)]) == 0
    assert kinds(fake) == {"cross": 11}
    assert json.loads((run / "run.json").read_text())["reused"]["from"] == f"{source.name}/choir-flawed-s101"


def test_reused_answers_to_another_prompt_stop_the_run(tmp_path, monkeypatch, source):
    for f in (source / "choir-flawed-s101" / "round1").glob("*.json"):
        d = json.loads(f.read_text())
        d["messages"][1]["content"] = d["messages"][1]["content"].replace("<work", "<work changed", 1)
        f.write_text(json.dumps(d))
    fake = FakeServer(slots=4)
    code, cell = tuned_eval(tmp_path, monkeypatch, fake, *CELL, "--reuse", f"{source}:round1")
    assert code == 1 and not fake.chats()


def test_reuse_keeps_failed_calls_and_a_failed_facts_check(tmp_path, monkeypatch, source):
    run = source / "choir-flawed-s101"
    (run / "errors").mkdir()
    for name in ("round1-outsider", "leads-part-1", "cross-outsider"):
        (run / "errors" / f"{name}.json").write_text(json.dumps({"stage": name.split("-")[0], "attempts": []}))
    _, cell = tuned_eval(tmp_path, monkeypatch, FakeServer(slots=4), *CELL, "--reuse", f"{source}:round1")
    monkeypatch.syspath_prepend(Path(__file__).resolve().parents[1] / "kaggle")
    import driver
    assert driver.REUSED == ev.REUSE
    assert not driver.reuse_differs(cell / "choir-flawed-s101", json.loads((cell / "eval.json").read_text()), source.parent)
    copied = {f.name for f in (cell / "choir-flawed-s101" / "errors").glob("*.json")}
    assert copied == {"round1-outsider.json", "leads-part-1.json"}

    import shutil
    shutil.rmtree(run / "leads")
    meta = json.loads((run / "run.json").read_text())
    meta["leads"] = {"on": True, "failed": "timed out"}
    meta["stages"].pop("leads")
    (run / "run.json").write_text(json.dumps(meta))
    fake = FakeServer(slots=4)
    code, other = tuned_eval(tmp_path, monkeypatch, fake, "--leads", "--no-map", "--cross-cap", "0", "--reuse",
                             f"{source}:facts")
    assert code == 0 and kinds(fake) == {"round1": 11}
    assert json.loads((other / "choir-flawed-s101" / "run.json").read_text())["leads"]["failed"] == "timed out"


def test_a_tuned_eval_is_not_replayed_or_scored_as_the_default_council(source):
    with pytest.raises(SystemExit, match="--replay reruns the default"):
        cli.main(["eval", "--replay", "chairman", str(source)])
    with pytest.raises(SystemExit, match="text scorer"):
        cli.main(["eval", "--score", str(source)])


def test_an_open_list_run_is_not_resumed_as_a_plain_review(tmp_path, monkeypatch):
    _, eval_dir = tuned_eval(tmp_path, monkeypatch, FakeServer(slots=4), "--findings", "4")
    with pytest.raises(SystemExit, match="its own answer shape"):
        cli.main(["review", "--resume", str(eval_dir / "choir-flawed-s101")])


def test_open_list_points_reach_the_page_and_the_marks(tmp_path, monkeypatch):
    from council import viewer
    _, eval_dir = tuned_eval(tmp_path, monkeypatch, FakeServer(slots=4), "--findings", "4")
    ids = {p["id"] for p in viewer.load(eval_dir / "choir-flawed-s101")["points"]}
    assert {"A-point-1", "A-point-4"} <= ids


def test_an_open_list_with_gaps_goes_through_the_whole_review(tmp_path, monkeypatch):
    from .fake_server import fill

    def answer(body):
        out = fill(body["response_format"]["json_schema"]["schema"])
        return {k: out[k] for k in ("point_1", "point_3")} if "point_1" in out else out
    fake = FakeServer(slots=4, answer=answer)
    code, eval_dir = tuned_eval(tmp_path, monkeypatch, fake, "--findings", "4")
    run = eval_dir / "choir-flawed-s101"
    assert code == 0 and (run / "angle-map.json").exists()
    chair = next(b for b in fake.chats() if "singletons" in b["response_format"]["json_schema"]["schema"]["properties"])
    ids = chair["response_format"]["json_schema"]["schema"]["properties"]["dropped"]["items"]["properties"]["ids"]["items"]["enum"]
    assert "A-point-3" in ids and "A-point-2" not in ids


@pytest.mark.parametrize("flags", [["--no-map"], ["--cross-cap", "2"], ["--findings", "8"]])
def test_tuning_flags_need_unscored(flags):
    with pytest.raises(SystemExit, match="need --unscored"):
        cli.main(["eval", "--tuning", "tuning-v2", *flags])


def test_a_resumed_eval_keeps_its_answer_shape(tmp_path, monkeypatch):
    fake = FakeServer(slots=4)
    _, eval_dir = tuned_eval(tmp_path, monkeypatch, fake, "--findings", "8", "--cross-cap", "2", "--no-map", "--plan-only")
    assert not fake.chats()
    assert cli.main(["eval", "--resume", str(eval_dir)]) == 0
    meta = json.loads((eval_dir / "choir-flawed-s101" / "run.json").read_text())
    assert {s["shape"] for s in meta["seats"]} == {"open8"} and meta["cross_cap"] == 2 and meta["no_map"] is True
