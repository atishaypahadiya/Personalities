import asyncio

import pytest

from council import cli, picker, prompts
from council.cards import council, load_cards
from council.inputs import InputError, load_ask


async def count(text: str) -> int:
    return len(text.split())


def test_a_question_is_the_work_framed_by_its_profile():
    w = asyncio.run(load_ask("  Should I learn Rust before Go?  ", "question", count))
    assert (w.text, w.source, w.digest["kind"], w.profile["name"]) == \
           ("Should I learn Rust before Go?", "question", "question", "question")
    assert w.about == "a question I'm asking the council" and w.found is None
    seats, _ = council(load_cards())
    msg = prompts.round1_messages(w, seats[0])[1]["content"]
    assert "<work title=\"Should I learn Rust before Go?\">" in msg and "the text is a question" in msg


def test_a_decision_keeps_a_given_about_line_and_title():
    w = asyncio.run(load_ask("Postgres or SQLite for a one-person app?", "decision", count,
                             title="Database", about="a choice for my side project"))
    assert (w.title, w.about, w.profile["name"]) == ("Database", "a choice for my side project", "decision")


def test_an_empty_ask_is_refused():
    with pytest.raises(InputError):
        asyncio.run(load_ask("   ", "question", count))


def test_asks_get_five_to_seven_seats_and_documents_keep_their_framing():
    seats, _ = council(load_cards())
    for kind in ("question", "decision"):
        chosen, _ = asyncio.run(picker.pick(seats, picker.ask_type(kind)))
        assert 5 <= len(chosen) <= 7
    from council.inputs import Work
    doc = Work("t", "s", "text", 1, 1, False, about="a plan", profile={"name": "general", "version": 1})
    assert prompts.context_line(doc) == ""


@pytest.mark.parametrize("argv,ok", [
    (["review", "--ask", "Should I?"], True),
    (["review", "--decide", "A or B?"], True),
    (["review", "--ask", "Should I?", "plan.md"], False),
    (["review", "--ask", "a", "--decide", "b"], False),
    (["review", "plan.md"], False),
])
def test_review_options_for_asks(argv, ok, monkeypatch):
    seen = {}

    async def fake(args):
        seen["args"] = args
        return 0
    monkeypatch.setattr(cli, "cmd_review", fake)
    if ok:
        assert cli.main(argv) == 0 and (seen["args"].ask or seen["args"].decide)
    else:
        with pytest.raises(SystemExit):
            cli.main(argv)


def test_the_pages_rerun_command_for_an_ask(monkeypatch):
    from council import viewer
    meta = {"source": "question", "about": "a question I'm asking the council",
            "profile": {"name": "question", "version": 1}, "input": {"digest": {"kind": "question"}}}
    assert viewer.rerun_command(meta, "Should I learn Rust?\n") == "council review --ask 'Should I learn Rust?'"
    meta = {**meta, "source": "decision", "about": "a question about my app",
            "profile": {"name": "decision", "version": 1}, "input": {"digest": {"kind": "decision"}}}
    assert viewer.rerun_command(meta, "A or B?") == "council review --decide 'A or B?' --about 'a question about my app'"
    doc = {"source": "/x/plan.md", "about": "a plan", "profile": {"name": "general", "version": 1},
           "input": {"digest": {"kind": "text"}}}
    assert viewer.rerun_command(doc, "ignored") == "council review /x/plan.md --about 'a plan'"


def test_ask_profiles_are_refused_for_files(tmp_path):
    from council.inputs import load
    f = tmp_path / "plan.md"
    f.write_text("a plan")
    with pytest.raises(InputError, match="for --ask"):
        asyncio.run(load(str(f), 6000, count, about="a plan", kind_of_work="question"))
