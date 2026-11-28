import asyncio

import pytest

from council import prompts
from council.cards import council, load_cards
from council.inputs import InputError, fit, read_source
from council.llm import check_launch
from council.review import shared_prefix


def seats():
    return council(load_cards())[0]


def test_scrub_removes_full_and_short_names():
    pats = prompts.name_patterns(seats())
    text, n = prompts.scrub("As the Technical Skeptic I disagree. The skeptic in me, and the Attacker, too.", pats)
    assert n == 3
    assert "skeptic" not in text.lower() and "attacker" not in text.lower()


def test_scrub_leaves_ordinary_words():
    pats = prompts.name_patterns(seats())
    text, n = prompts.scrub("A realist estimate and a skeptical reader.", pats)
    assert n == 0 and text == "A realist estimate and a skeptical reader."


def test_chair_schema_has_no_verdict_field():
    schema = prompts.chair_schema(["A", "B"])
    assert set(schema["properties"]) == {"clashes", "singletons", "questions"}
    assert schema["additionalProperties"] is False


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


def test_read_source_rejects_unsupported_inputs(tmp_path):
    with pytest.raises(InputError, match="URL"):
        read_source("https://example.com")
    with pytest.raises(InputError, match="folder"):
        read_source(str(tmp_path))
    with pytest.raises(InputError, match="no such file"):
        read_source("notes/missing.md")
    assert read_source("Should I add dark mode?")[2] == "Should I add dark mode?"


def test_check_launch():
    rec = {"pid": 42, "argv": ["llama-server", "-m", "/m/a.gguf", "-np", "4"]}
    assert check_launch(rec, "/m/a.gguf", {42}) == (True, "verified")
    assert not check_launch(rec, "/m/a.gguf", {7})[0]
    assert not check_launch(rec, "/m/b.gguf", {42})[0]
    assert not check_launch(None, "/m/a.gguf", {42})[0]
