from council import facts


def kinds(found, which="certain"):
    return [(f["kind"], f["says"]) for f in found[which]]


def test_dead_links_and_placeholders_are_certain():
    text = ("Read the [handbook](#) before your first shift.\n\n"
            "Directions to the hall (link to follow).\n\n"
            "## Refunds\n\nRefund policy: TBD.\n")
    found = facts.find(text, [("handbook", "#")])
    got = kinds(found)
    assert ("link", "goes nowhere: it links to '#'") in got
    placeholders = [f for f in found["certain"] if f["kind"] == "placeholder"]
    assert [f["quote"] for f in placeholders] == ["Directions to the hall (link to follow).", "Refund policy: TBD."]


def test_placeholder_words_inside_ordinary_text_are_not_placeholders():
    text = ("A todo app for families.\n\nEach link here opens in a new tab.\n\n"
            "```\nTODO: this is code\n```\n")
    assert [f for f in facts.find(text)["certain"] if f["kind"] == "placeholder"] == [
        f for f in facts.find(text)["certain"] if f["quote"].startswith("Each link here")]


def test_a_total_row_that_doesnt_match_its_rows():
    text = ("| Item | Cost |\n|---|---|\n| Hall hire | £300 |\n| Food | £1,150 |\n| Prizes | £200 |\n"
            "| **Total** | **£1,750** |\n")
    (f,) = facts.find(text)["certain"]
    assert f["kind"] == "total" and "come to 1,650, the total says 1,750" in f["says"]


def test_a_total_row_that_matches_is_quiet():
    text = "| Item | Cost |\n|---|---|\n| Hall | £300 |\n| Food | £1,150 |\n| **Total** | **£1,450** |\n"
    assert facts.find(text)["certain"] == []


def test_a_stated_count_against_the_list_right_after_it():
    text = "The club meets for four sessions:\n\n- Knots\n- Tides\n- Charts\n"
    (f,) = facts.find(text)["certain"]
    assert f["kind"] == "count" and "says 4 sessions" in f["says"] and "(3 items)" in f["says"]


def test_a_count_that_matches_its_list_is_quiet():
    assert facts.find("Three steps:\n\n1. Mix\n2. Rest\n3. Bake\n")["certain"] == []


def test_the_same_phrase_with_two_values_is_certain_a_shared_noun_only_possible():
    text = ("We have 85 active members.\n\n| | |\n|---|---|\n| Active members | 62 |\n\n"
            "Most of our 40 volunteers are members. Twelve volunteers run the stall.\n")
    found = facts.find(text)
    assert kinds(found) == [("two values", "two different values for 'active members': 85 and 62")]
    assert [f["says"] for f in found["possible"]] == ["two different values for 'volunteers': 40 and 12"]


def test_comparisons_ranges_money_years_and_units_are_not_repeats():
    text = ("Of 3,200 orders, 14 orders were late. Most people need two to five visits.\n\n"
            "Founded in 2019, we have 4 vans. Since 2021 we have had 6 vans.\n\n"
            "Each class is 45 minutes; the long class is 90 minutes. It costs £40 or £60.\n")
    found = facts.find(text)
    assert found["certain"] == []
    # Two counts of vans in different years may be growth: only the seats can say, so it's possible, not certain.
    assert [f["says"] for f in found["possible"]] == ["two different values for 'vans': 4 and 6"]


def test_two_versions_of_one_named_thing_are_possible():
    text = "Needs Node 18.2 or newer.\n\nInstall Node 20.1 first.\n"
    assert [f["says"] for f in facts.find(text)["possible"]] == ["two different versions of Node: 18.2 and 20.1"]


def test_numbers_written_as_words():
    assert facts.number("Thirty-one") == 31 and facts.number("twelve") == 12 and facts.number("£1,450") == 1450
    assert facts.number("several") is None


def test_digest_lines_leave_dead_links_to_the_link_line():
    found = facts.find("Map: (link to follow).", [("Map", "#")])
    lines = facts.digest_lines(found)
    assert lines[0].startswith("Found by checks") and len(lines) == 2 and "link to follow" in lines[1]
