import asyncio

import pytest

from council import prompts
from council.cards import council, load_cards
from council.inputs import InputError, fit, input_kind, read_source
from council.llm import check_launch
from council.review import shared_prefix


def seats():
    return council(load_cards())[0]


def test_scrub_removes_full_and_short_names():
    pats = prompts.name_patterns(seats())
    text, n = prompts.scrub("As the Technical Skeptic I disagree. The Skeptic in me, and the Attacker, too. "
                            "technical skeptic, lowercase.", pats)
    assert n == 4
    assert "skeptic" not in text.lower() and "attacker" not in text.lower()


def test_scrub_keeps_common_words_that_are_seat_names():
    pats = prompts.name_patterns(seats())
    plain = "An attacker pastes a prompt. Attackers love logs. The attacker model, the advocate of speed."
    text, n = prompts.scrub(plain, pats)
    assert n == 0 and text == plain
    text, n = prompts.scrub("I agree with the Attacker and The Advocate.", pats)
    assert n == 2 and "Attacker" not in text and "Advocate" not in text


def test_scrub_leaves_ordinary_words():
    pats = prompts.name_patterns(seats())
    text, n = prompts.scrub("A realist estimate and a skeptical reader.", pats)
    assert n == 0 and text == "A realist estimate and a skeptical reader."


def test_chair_schema_has_no_verdict_field():
    schema = prompts.chair_schema(["A", "B"], ["A-strength", "B-n1"])
    assert set(schema["properties"]) == {"singletons", "agreed", "clashes", "questions", "dropped"}
    assert schema["additionalProperties"] is False

    def fields(node):
        if isinstance(node, dict):
            for k, v in node.get("properties", {}).items():
                yield k
                yield from fields(v)
            yield from fields(node.get("items"))
    banned = {"verdict", "score", "rating", "rank", "ranking", "winner", "recommendation", "summary", "overall"}
    assert not banned & set(fields(schema)), "the chairman maps angles; it never judges them"


def test_cross_schema_excludes_own_label():
    schema = prompts.cross_schema(["A", "C"])
    assert schema["properties"]["missed"]["items"]["properties"]["label"]["enum"] == ["A", "C"]


def test_shared_prefix_ends_at_paragraph_break():
    a = "rules\n\n<work>\nsame\n</work>\n\n## Your seat: The Attacker"
    b = "rules\n\n<work>\nsame\n</work>\n\n## Your seat: The Advocate"
    assert shared_prefix([a, b]) == "rules\n\n<work>\nsame\n</work>\n\n"


async def chars(text: str) -> int:
    return len(text) // 4


def test_fit_leaves_short_text_alone():
    text, n, orig, cut = asyncio.run(fit("hello world " * 10, 1000, chars))
    assert not cut and n == orig


def test_fit_cuts_at_line_break_with_note():
    text = "\n".join(f"line {i} " + "x" * 50 for i in range(200))
    out, n, orig, cut = asyncio.run(fit(text, 500, chars))
    assert cut and n <= 500 < orig
    assert "The work was cut here" in out
    body = out.split("\n\n[The work was cut")[0]
    assert body.splitlines()[-1].startswith("line ") and body.splitlines()[-1].endswith("x" * 50)


def test_read_source_files_and_text(tmp_path):
    with pytest.raises(InputError, match="no such file"):
        read_source("notes/missing.md")
    assert read_source("Should I add dark mode?")[2] == "Should I add dark mode?"


def test_a_long_typed_paragraph_is_text_not_a_file_name_too_long():
    para = "We bake bread at dawn and sell it by nine. " * 10  # one run of 430 bytes with no "/"
    assert input_kind(para) == "text"
    assert read_source(para) == (para[:59].rstrip() + "…", "text", para)


def test_check_launch():
    rec = {"pid": 42, "argv": ["llama-server", "-m", "/m/a.gguf", "-np", "4"]}
    assert check_launch(rec, "/m/a.gguf", {42}) == (True, "verified")
    assert not check_launch(rec, "/m/a.gguf", {7})[0]
    assert not check_launch(rec, "/m/b.gguf", {42})[0]
    assert not check_launch(None, "/m/a.gguf", {42})[0]


def test_only_the_weakness_may_say_nothing_serious():
    props = prompts.round1_schema("critic")["properties"]
    assert props["weakness"]["properties"]["stakes"]["enum"] == ["nothing serious", "minor", "real", "serious"]
    assert props["delete"]["properties"]["stakes"]["enum"] == ["minor", "real", "serious"]
    task = prompts.round1_task("critic")
    assert "nothing serious" in task and "recipe page" in task
    assert "nothing serious" not in prompts.round1_task("advocate")


def test_dropped_reasons_come_from_a_fixed_list():
    schema = prompts.chair_schema(["A", "B"], ["A-strength", "B-n1"])
    reason = schema["properties"]["dropped"]["items"]["properties"]["reason"]
    assert reason["enum"] == ["duplicate of another point", "outside the work's scope", "quote not in the work",
                              "overturned in cross-review"]
    assert all(r in prompts.CHAIR_TASK for r in reason["enum"])


def test_the_singleton_fix_prompt_is_pinned():
    first = {"singletons": []}
    msgs = prompts.repair_messages([{"role": "system", "content": "s"}], first, ["A point (refers to: other seats)"])
    assert msgs[:2] == [{"role": "system", "content": "s"}, {"role": "assistant", "content": '{"singletons": []}'}]
    task = msgs[2]["content"]
    assert task.startswith("## Fix the map\n") and "- A point (refers to: other seats)" in task
    assert task.endswith("\n\nReturn the whole map again in the same format. Leave everything else as it was.")
    assert task == "## Fix the map\n" + prompts.FIX_LONE.format(offenders="- A point (refers to: other seats)") \
        + "\n\nReturn the whole map again in the same format. Leave everything else as it was."
