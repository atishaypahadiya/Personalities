import asyncio
import json

import pytest

from council import facts, profiles, prompts
from council.cards import load_cards
from council.digest import DEFAULT_PAGE, PageRules, page_digest, parse_page
from council.inputs import InputError, Work, load
from council.review import load_work, new_run


async def count(text: str) -> int:
    return len(text) // 4


@pytest.fixture
def folder(tmp_path, monkeypatch):
    """A profiles folder of the test's own, seen by everything that looks profiles up by name."""
    monkeypatch.setattr(profiles, "PROFILES", tmp_path)
    profiles.get.cache_clear()
    yield tmp_path
    profiles.get.cache_clear()


def test_the_general_profile_spells_out_every_default_and_changes_nothing():
    g = profiles.get("general")
    assert (g.facts, g.page, g.context, g.looks, g.bench_min, g.bench_pool) == \
           (facts.DEFAULT, DEFAULT_PAGE, "", {}, 2, None)
    for name in profiles.names():
        p = profiles.get(name)
        # Asks and pictures need one line on what stands in for the work; documents get nothing extra.
        context = p.context if p.inputs and set(p.inputs) <= {"question", "decision", "image"} else ""
        assert (p.facts, p.page, p.context, p.looks, p.bench_min, p.bench_pool) == \
               (facts.DEFAULT, DEFAULT_PAGE, context, {}, 2, None), name


def test_each_input_has_one_profile_unless_one_is_named():
    assert [profiles.choose(None, k).name for k in ("text", "document", "page", "folder", "question", "decision", "image")] \
           == ["general", "general", "website", "software", "question", "decision", "image"]
    assert profiles.choose("website", "text").name == "website"
    with pytest.raises(profiles.ProfileError, match="no profile 'email'"):
        profiles.choose("email", "text")


def test_a_profile_is_checked_when_it_loads(folder):
    cases = {
        "typo": 'version = 1\n[prompt]\ncontxt = "x"\n',
        "pattern": "version = 1\n[facts]\ndead_targets = '('\n",
        "stats": 'version = 1\n[page]\nstats = ["title", "colour"]\n',
        "drop": 'version = 1\n[page]\ndrop = ["footers"]\n',
        "noversion": 'inputs = ["text"]\n',
        "input": 'version = 1\ninputs = ["email"]\n',
    }
    for name, body in cases.items():
        (folder / f"{name}.toml").write_text(body)
    expect = {"typo": "unknown key contxt in \\[prompt\\]", "pattern": "bad pattern", "stats": "not colour",
              "drop": "unknown furniture: footers", "noversion": "integer version", "input": "not email"}
    for name, msg in expect.items():
        with pytest.raises(profiles.ProfileError, match=msg):
            profiles.get(name)


def test_built_in_profiles_only_name_seats_and_voices_that_exist():
    ids = {c.id for c in load_cards()}
    for name in profiles.names():
        p = profiles.get(name)
        assert set(p.looks) <= ids and set(p.bench_pool or ()) <= ids, name


def test_context_follows_the_work_and_a_seat_sees_only_its_own_hints(folder):
    (folder / "email.toml").write_text(
        'version = 3\ninputs = ["text"]\n[prompt]\ncontext = "An email is read once, in an inbox."\n'
        '[seats.skeptic]\nlook = ["Who has to reply, and by when."]\n')
    cards = {c.id: c for c in load_cards()}
    w = Work("t", "text", "Hi all", 2, 2, False, about="an email", profile={"name": "email", "version": 3})
    r1 = prompts.round1_messages(w, cards["skeptic"])[1]["content"]
    assert "</work>\n\nAn email is read once, in an inbox.\n\n" in r1
    assert r1.count("## Also look at, for this kind of work\n\n- Who has to reply, and by when.") == 1
    other = prompts.cross_messages(w, cards["outsider"], "A", "BLOCK")[1]["content"]
    assert "An email is read once" in other and "Also look at" not in other
    assert "Also look at" not in prompts.round1_messages(Work("t", "text", "Hi", 1, 1, False), cards["skeptic"])[1]["content"]


def test_fact_rules_from_a_profile_change_what_the_checks_take_as_fact(folder):
    (folder / "plan.toml").write_text(
        'version = 1\ninputs = ["text"]\n[facts]\ntotal_labels = ["Grand total"]\ncurrencies = "£₹"\n'
        "units = [\"cups\"]\ndead_targets = 'yourwebsite'\n"
        "placeholders = [{pattern = '\\[Your Name\\]', certain = false}, {pattern = 'lorem ipsum', certain = true}]\n")
    rules = profiles.get("plan").facts
    text = ("| Item | Cost |\n|---|---|\n| Hall | ₹300 |\n| Food | ₹1,150 |\n| **Grand total** | **₹1,750** |\n\n"
            "Signed, [Your Name]. Lorem ipsum dolor. See [our site](https://yourwebsite.com).\n\n"
            "Add 2 cups flour, then 3 cups flour.\n")
    from council.inputs import dead_links
    got = facts.find(text, dead_links(text, rules), rules)
    assert sorted(f["kind"] for f in got["certain"]) == ["placeholder", "total"]
    assert sorted(f["kind"] for f in got["possible"]) == ["link", "placeholder"]
    assert facts.find(text, dead_links(text))["certain"] == []  # the built-in rules see none of it


def test_page_rules_choose_the_stats_listed_and_the_furniture_removed():
    html = ("<html><head><title>Ann's letter</title></head><body><main><p>Dear all, we open on Monday.</p></main>"
            "<footer>Ann Lee, 4 Mill Lane</footer></body></html>")
    full = page_digest(parse_page("https://x.example/", html))
    assert full.startswith("Page: https://x.example/\nTitle: Ann's letter\nDescription: (none)\n"
                           "Language: (not set). Mobile viewport tag: no.\nHeadings: none\nLinks: 0")
    rules = PageRules(stats=("title", "headings", "words"),
                      drop=tuple(d for d in DEFAULT_PAGE.drop if d != "site header and footer"))
    lean = page_digest(parse_page("https://x.example/", html, rules), page=rules)
    assert lean.startswith("Title: Ann's letter\nHeadings: none\nWords of text:")
    assert "Ann Lee, 4 Mill Lane" in lean and "Ann Lee" not in full


def test_a_run_records_its_profile_and_a_resumed_run_reads_it_back(tmp_path):
    src = tmp_path / "notes.md"
    src.write_text("We meet on Tuesdays.")
    w = asyncio.run(load(str(src), 6000, count, about="notes"))
    assert w.profile == {"name": "general", "version": 1}
    cards = load_cards()
    seats = [c for c in cards if c.kind == "seat"][:2]
    chair = next(c for c in cards if c.kind == "chairman")
    run = new_run(tmp_path / "runs", w, seats, chair, {}, 1, 6000)
    meta = json.loads((run / "run.json").read_text())
    assert meta["profile"] == {"name": "general", "version": 1}
    assert load_work(run, meta).profile == {"name": "general", "version": 1}
    with pytest.raises(InputError, match="no profile 'email'"):
        asyncio.run(load(str(src), 6000, count, kind_of_work="email"))


def test_the_about_line_can_choose_the_profile(folder):
    (folder / "general.toml").write_text('version = 1\ninputs = ["text"]\n')
    (folder / "software.toml").write_text('version = 1\ninputs = ["folder"]\nabout = ["app", "readme", "command-line"]\n')
    (folder / "email.toml").write_text('version = 1\nabout = ["email", "newsletter"]\n')
    pick = lambda about, kind="text": profiles.choose(None, kind, about).name  # noqa: E731
    assert pick("the README of a command-line tool, for developers") == "software"
    assert pick("a job application letter, for the panel") == "general"  # "app" is a word, not a prefix
    assert pick("our newsletter email, for members", "folder") == "email"
    with pytest.raises(profiles.ProfileError, match="fits email, software equally"):
        pick("an email about our app")
    assert profiles.choose("general", "text", "the README").name == "general"
