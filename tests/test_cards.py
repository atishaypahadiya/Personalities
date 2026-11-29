from pathlib import Path

import pytest

from council.cards import SECTIONS, CardError, council, load_cards, parse_card


def card_text(**meta) -> str:
    fm = {"id": "x", "name": "The X", "kind": "seat", **meta}
    head = "\n".join(f"{k}: {v}" for k, v in fm.items())
    body = "\n\n".join(f"## {s}\n" + "word " * 60 for s in SECTIONS.get(fm["kind"], SECTIONS["seat"]) if s != "Phrases you never use")
    if fm["kind"] != "chairman":
        body += '\n\n## Phrases you never use\n- "at the end of the day"\n- "robust."\n'

    return f"---\n{head}\n---\n{body}\n"


def test_real_cards_load_and_form_a_council():
    seats, chair = council(load_cards())
    assert len(seats) == 11
    assert [s.order for s in seats] == list(range(1, 12))
    assert chair.kind == "chairman"
    assert len({s.temperature for s in seats}) > 1, "seats should not all share one temperature"


def test_parse_valid_card():
    c = parse_card(card_text(temperature=0.9, order=3), Path("x.md"))
    assert (c.id, c.order, c.temperature, c.shape) == ("x", 3, 0.9, "critic")
    assert c.banned == ("at the end of the day", "robust")


def test_advocate_shape_and_bad_shape():
    assert parse_card(card_text(shape="advocate"), Path("x.md")).shape == "advocate"
    with pytest.raises(CardError, match="shape"):
        parse_card(card_text(shape="cheerleader"), Path("x.md"))


def test_real_cards_have_voice_sections():
    seats, _ = council(load_cards())
    assert all(len(s.banned) >= 3 for s in seats)
    assert {s.id for s in seats if s.shape == "advocate"} == {"advocate"}


def test_missing_section_is_rejected():
    text = card_text().replace("## Your blind spot", "## Something else")
    with pytest.raises(CardError, match="Your blind spot"):
        parse_card(text, Path("x.md"))


def test_too_short_card_is_rejected():
    text = "---\nid: x\nname: X\nkind: seat\n---\n" + "\n".join(f"## {s}\nshort" for s in SECTIONS["seat"])
    with pytest.raises(CardError, match="tokens"):
        parse_card(text, Path("x.md"))


def test_bad_kind_is_rejected():
    with pytest.raises(CardError, match="kind"):
        parse_card(card_text(kind="judge"), Path("x.md"))


def test_duplicate_ids_are_rejected(tmp_path):
    (tmp_path / "a.md").write_text(card_text())
    (tmp_path / "b.md").write_text(card_text())
    with pytest.raises(CardError, match="duplicate"):
        load_cards(tmp_path)


def test_seat_filter():
    seats, _ = council(load_cards(), ["attacker", "advocate"])
    assert [s.id for s in seats] == ["attacker", "advocate"]
    with pytest.raises(CardError, match="unknown"):
        council(load_cards(), ["nobody", "attacker"])


def test_seat_sets_come_from_council_toml_and_the_default_stays_personas():
    from council.cards import seat_set, seat_sets
    conf = seat_sets()
    assert conf["default"] == "personas"
    assert set(conf["sets"]) >= {"personas", "generic", "mixed"}
    cards = load_cards()
    personas, _ = seat_set("personas", cards)
    mixed, chair = seat_set("mixed", cards)
    assert len(mixed) == len(personas) == 11 and chair.kind == "chairman"
    assert {"simplicity", "taste"}.isdisjoint(c.id for c in mixed)
    checkers = [c for c in mixed if c.path.name == "<generic>"]
    assert [c.id for c in checkers] == ["checker-1", "checker-2"]
    assert all(c.body.endswith("Check every claim against every other claim in the work.") for c in checkers)
    generic, _ = seat_set("generic", cards)
    assert all("Check every claim" not in c.body for c in generic)
    assert len({c.id for c in mixed}) == len(mixed)


def test_an_unknown_seat_set_is_refused(tmp_path):
    from council.cards import seat_set
    with pytest.raises(CardError, match="seat set must be one of"):
        seat_set("everyone", load_cards())
