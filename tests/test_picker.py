import asyncio
from pathlib import Path

import pytest

from council import picker, prompts
from council.cards import ASK_TYPES, Card, CardError, council, load_cards, parse_card
from tests.test_cards import card_text


def seat(i: int, **inputs) -> Card:
    return Card(id=f"s{i}", name=f"Seat {i}", kind="seat", order=i, temperature=0.8, revision=1, body="",
                path=Path("x.md"), inputs=tuple({"document": "core", **inputs}.items()))


def run(coro):
    return asyncio.run(coro)


def test_every_real_seat_declares_its_inputs_and_is_core_for_documents():
    seats, _ = council(load_cards())
    for s in seats:
        assert "inputs:" in s.path.read_text().split("---")[1], s.id
        assert s.role("document") == "core"


def test_real_cards_give_five_to_seven_seats_for_every_other_ask():
    seats, _ = council(load_cards())
    for ask in ASK_TYPES:
        chosen, how = run(picker.pick(seats, ask))
        assert (len(chosen) == 11) if ask == "document" else (5 <= len(chosen) <= 7), (ask, how)
        assert all(s.role(ask) for s in chosen)


def test_documents_keep_every_seat_and_never_ask_the_model():
    seats = [seat(i) for i in range(1, 12)]

    async def choose(*_):
        raise AssertionError("the model was asked")
    chosen, how = run(picker.pick(seats, picker.ask_type("page"), choose))
    assert chosen == seats and "every seat" in how
    assert [picker.ask_type(k) for k in ("text", "document", "page", "folder")] == ["document"] * 4


def test_core_seats_alone_when_there_are_enough():
    seats = [seat(i, image="core") for i in range(1, 6)] + [seat(i, image="maybe") for i in range(6, 9)] + [seat(9)]
    chosen, how = run(picker.pick(seats, "image"))
    assert [s.id for s in chosen] == ["s1", "s2", "s3", "s4", "s5"] and "core" in how


def test_too_many_core_seats_or_too_few_takers_is_an_error():
    with pytest.raises(CardError):
        run(picker.pick([seat(i, image="core") for i in range(1, 9)], "image"))
    with pytest.raises(CardError):
        run(picker.pick([seat(i, image="maybe") for i in range(1, 4)], "image"))


def test_core_and_maybe_together_when_they_fit():
    seats = [seat(i, question="core") for i in range(1, 4)] + [seat(i, question="maybe") for i in range(4, 7)]
    chosen, how = run(picker.pick(seats, "question"))
    assert len(chosen) == 6 and "every seat that takes" in how


def test_the_model_fills_open_seats_only_when_the_rules_leave_a_choice():
    seats = [seat(i, decision="core") for i in range(1, 4)] + [seat(i, decision="maybe") for i in range(4, 10)]
    asked = []

    async def choose(open_seats, lo, hi):
        asked.append(([s.id for s in open_seats], lo, hi))
        return ["s9", "s5"]
    chosen, how = run(picker.pick(seats, "decision", choose))
    assert asked == [(["s4", "s5", "s6", "s7", "s8", "s9"], 2, 4)]
    assert [s.id for s in chosen] == ["s1", "s2", "s3", "s5", "s9"] and "model" in how


@pytest.mark.parametrize("reply,ids,how", [
    (None, ["s4", "s5"], "card order"),
    ([], ["s4", "s5"], "card order"),
    (["s8"], ["s4", "s8"], "topped up"),
    (["s8", "s8"], ["s4", "s8"], "topped up"),
    (["s8", "nope", "s1"], ["s4", "s8"], "topped up"),
    (["s4", "s5", "s6", "s7", "s8"], ["s4", "s5", "s6", "s7"], "model chose"),
])
def test_an_unusable_model_choice_keeps_what_it_can_and_fills_in_card_order(reply, ids, how):
    seats = [seat(i, decision="core") for i in range(1, 4)] + [seat(i, decision="maybe") for i in range(4, 10)]

    async def choose(*_):
        if reply is None:
            raise RuntimeError("server went away")
        return reply
    chosen, said = run(picker.pick(seats, "decision", choose))
    assert [s.id for s in chosen] == ["s1", "s2", "s3"] + ids and how in said


def test_unknown_ask_types_and_bad_card_sets_fail_early():
    with pytest.raises(CardError):
        picker.ask_type("video")
    picker.check(council(load_cards())[0])
    with pytest.raises(CardError):
        picker.check([seat(i, image="core") for i in range(1, 9)])


def test_inputs_field_is_validated():
    ok = parse_card(card_text(inputs="{document: core, image: maybe}"), Path("x.md"))
    assert ok.role("image") == "maybe" and ok.role("decision") is None
    for bad in ("{document: core, video: core}", "{document: core, image: always}", "{image: core}", "[image]"):
        with pytest.raises(CardError):
            parse_card(card_text(inputs=bad), Path("x.md"))


def test_pick_prompt_lists_only_the_open_seats_and_bounds_the_answer():
    seats = [seat(i, decision="maybe") for i in range(1, 4)]
    schema = prompts.pick_schema([s.id for s in seats], 1, 2)
    assert schema["properties"]["seats"]["minItems"] == 1 and schema["properties"]["seats"]["maxItems"] == 2
    assert schema["properties"]["seats"]["items"]["enum"] == ["s1", "s2", "s3"]


def test_the_review_commands_chooser_asks_the_server_for_the_open_seats():
    from council.cli import seat_chooser
    from council.llm import Server
    from tests.fake_server import FakeServer
    from tests.test_bench import work
    seats = [seat(i, decision="core") for i in range(1, 4)] + [seat(i, decision="maybe") for i in range(4, 10)]
    fake = FakeServer(slots=1, answer=lambda body: {"seats": ["s7", "s4"]})

    async def go():
        async with Server("http://fake:8080", transport=fake.transport()) as server:
            await server.connect()
            return await picker.pick(seats, "decision", seat_chooser(server, work(), seed=1))
    chosen, how = run(go())
    assert [s.id for s in chosen] == ["s1", "s2", "s3", "s4", "s7"] and "model" in how
    call = fake.chats()[0]
    assert call["response_format"]["json_schema"]["schema"]["properties"]["seats"]["minItems"] == 2
    assert "- s9:" in call["messages"][0]["content"] and "- s1:" not in call["messages"][0]["content"]
