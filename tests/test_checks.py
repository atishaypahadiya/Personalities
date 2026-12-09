from pathlib import Path

from council import prompts
from council.cards import Card
from council.checks import banned_hits, check_answer, check_cross, quote_found, tally
from council.inputs import Work

WORK = """# A plan

## Model switching

Seats on the same model run in parallel across the server's slots — never hardcoded.
"""


def card(banned=()) -> Card:
    return Card(id="x", name="The X", kind="seat", order=1, temperature=0.7, revision=1,
                body="", path=Path("x.md"), banned=tuple(banned))


def test_quote_found_tolerates_case_punctuation_and_ellipsis():
    assert quote_found("Model switching", WORK)
    assert quote_found("“seats on the same model run in parallel”", WORK)
    assert quote_found("Seats on the same model ... never hardcoded", WORK)
    assert quote_found("server's slots - never hardcoded.", WORK)
    assert quote_found("Seats on the same model [the seats] run in parallel", WORK)


def test_invented_quotes_are_not_found():
    assert not quote_found("7B vs assigned 14B", WORK)
    assert not quote_found("Seats on the same model ... eleven independent models", WORK)
    assert not quote_found("", WORK)
    assert not quote_found("...", WORK)


def test_banned_phrases_global_and_per_card():
    c = card(["robust"])
    assert banned_hits("The only part that works is the cache.", c) == ["the only part that"]
    assert banned_hits("If you strip away the UI, it's robust.", c) == ["if you strip away", "robust"]
    assert banned_hits("Robustness matters; the only parts that ship.", c) == []


SOURCES = [("work", WORK), ("card", "You speak in failure scenarios with numbers."),
           ("prompt", "Never state facts about the work that it doesn't contain.")]


def test_check_answer_sorts_quotes_by_where_they_came_from():
    ans = {"strength": {"quote": "Model switching", "point": "Good."},
           "weakness": {"quote": "11 independent models", "point": "Bad."},
           "delete": {"quote": "failure scenarios with numbers", "point": "x" * 700},
           "question": {"quote": "facts about the work that it doesn't contain", "point": "Why?"}}
    ch = check_answer(ans, card(), SOURCES, point_max=700)
    assert ch["quotes"] == {"strength": "work", "weakness": "missing", "delete": "card", "question": "prompt"}
    assert ch["cut"] == ["delete"]
    t = tally({"x": ch})
    assert t["quotes"] == {"work": 1, "missing": 1, "card": 1, "prompt": 1} and t["cut"] == 1


def test_cross_notes_may_quote_another_answer():
    notes = {"missed": [{"label": "A", "quote": "the cache is fine", "point": "No."}],
             "wrong": [{"label": "B", "quote": "Model switching", "point": "Yes."},
                       {"label": "C", "quote": "made up", "point": "Hm."}]}
    ch = check_cross(notes, card(), [("work", WORK), ("answers", "A\nweakness: the cache is fine")],
                     point_max=500)
    assert ch["quotes"] == {"missed": ["answers"], "wrong": ["work", "missing"]}
    t = tally({"x": ch})
    assert t["total"] == 3 and t["quotes"]["missing"] == 1


def test_shapes_give_the_advocate_its_own_fields():
    assert list(prompts.round1_schema("critic")["properties"]) == ["strength", "weakness", "delete", "question"]
    adv = prompts.round1_schema("advocate")["properties"]
    assert list(adv) == ["strength", "double_down", "missing", "question"]
    assert adv["missing"]["required"] == ["quote", "point"]
    task = prompts.round1_task("advocate")
    assert "double_down" in task and "weakness" not in task and "delete" not in task


def test_about_line_opens_the_work():
    w = Work(title="t", source="text", text="body", tokens=1, original_tokens=1, cut=False,
             about="a build plan for a local tool, for me")
    assert prompts.work_block(w).startswith('<work title="t">\nWhat this is: a build plan for a local tool, for me\n\nbody')
    assert "What this is" not in prompts.work_block(Work("t", "text", "body", 1, 1, False))


def test_a_wrapped_quote_counts_when_its_quoted_span_is_in_the_work():
    from council.checks import quote_source
    src = [("work", WORK)]
    assert quote_source("You wrote 'run in parallel across the server's slots'.", src) == "work"
    assert quote_source("You wrote 'run in sequence across the slots'.", src) == "missing"
    assert quote_source("You wrote 'Model'.", src) == "missing"  # too short to anchor on


def test_chairman_attribution_names_the_real_owner():
    from council.checks import check_chairman, seat_words
    words = {
        "The Attacker": seat_words({"q": {"quote": "contact", "point": "I paste a 40 MB file into the form."}}, {}),
        "The Accessibility Specialist": seat_words(
            {"w": {"quote": "Images: 4", "point": "Two of your images have no alt text at all."}},
            {"missed": [{"label": "A", "quote": "x", "point": "Nobody mentioned focus order."}]}),
    }
    chair = {"singletons": [{"seat": "The Attacker", "quote": "images have no alt text", "point": "..."},
                            {"seat": "The Attacker", "quote": "paste a 40 MB file", "point": "..."}],
             "clashes": [{"about": "x", "sides": [
                 {"seat": "The Accessibility Specialist", "quote": "Nobody mentioned focus order", "position": "."},
                 {"seat": "The Attacker", "quote": "something nobody said", "position": "."}]}]}
    assert check_chairman(chair, words) == {
        "singletons": ["The Accessibility Specialist", "ok"],
        "clashes": [["ok", "missing"]],
    }


PAGE = """Transfer planner for California community-college students. Python.
Built at Cal Hacks 13.0. Exact Held-Karp routing, a 3D store, and a local model for what the catalog can't place."""


def test_points_that_only_copy_the_work_are_caught():
    from council.checks import copied
    # The two malformed answers from the live run: page text, not a point.
    assert copied("Transfer planner for California community-college students. Python. Built at Cal Hacks 13.0.",
                  "Hindsight", PAGE)
    assert copied("exact Held-Karp routing, a 3D store, and a local model for what the catalog can't place.",
                  "Grosher", PAGE)
    assert copied("Held-Karp routing", "Held-Karp routing", PAGE)
    assert copied("", "Grosher", PAGE)
    # Quoting a little and then saying something is a point.
    assert not copied("Exact Held-Karp routing on a grocery store is a flex nobody asked for; a recruiter "
                      "can't tell whether it ships or whether anyone shops with it.", "Grosher", PAGE)


def test_lone_points_that_refer_to_other_seats():
    from council.checks import lone_point_refs
    names = ["The Recruiter", "The Engineer Peer", "The Attacker", "The Technical Skeptic"]
    refs = lambda p: lone_point_refs(p, "The Engineer Peer", names)
    # Seat references flag, with any contrast word next to them.
    assert refs("Seat L argues the link is wasted, whereas other seats disagree.") == [
        "Seat L", "other seats", "whereas", "disagree"]
    assert refs("Seat C counters the recruiter perspective.") == ["Seat C", "the recruiter perspective", "counters"]
    assert refs("Contrary to the Skeptic's point, the cache holds.") == ["the Skeptic's point", "Contrary to"]
    assert refs("A nuance missed by the other voices.") == ["the other voices", "missed by"]
    # Contrast words and bare names on their own are ordinary prose.
    assert refs("A risk ignored by performance-focused critiques.") == []
    assert refs("The page says free, whereas the pricing table says $4.") == []
    assert refs("Recruiters want a title first; the recruiter has thirty seconds.") == []
    assert refs("An attacker can paste a 40 MB file and the digest still reads it.") == []
    assert refs("The browser engine signals depth; the Engineer Peer seat would star it.") == []  # its own name
    # A contrast word far from the reference isn't reported, the reference still is.
    assert refs("Other seats liked it. The plan is long and repeats the same idea three times over, whereas it could "
                "be one page.") == ["Other seats"]

SEVEN = {lab: f"The {n}" for lab, n in zip("ABCDEFG", ("Skeptic", "Auditor", "Advocate", "Outsider", "Taste",
                                                      "Investor", "Attacker"))}


def good_map():
    return {"singletons": [{"seat": "A", "quote": "q", "point": "The pricing table hides the setup fee.",
                            "ids": ["A-weakness", "A-n1"]}],
            "agreed": [{"point": "The intro is slow to reach the offer.",
                        "ids": ["A-delete", "B-weakness", "C-question", "D-weakness"]}],
            "clashes": [{"about": "The founder story", "sides": [
                {"seat": "E", "quote": "q", "position": "It is the heart of the page.", "ids": ["E-strength"]},
                {"seat": "F", "quote": "q", "position": "It delays the offer by a screen.", "ids": ["F-delete"]}]}],
            "questions": ["Who reads past the first screen?", "What does the fee buy?", "Which story is yours?"],
            "dropped": []}


def test_a_map_that_keeps_the_chairmans_rules_has_no_breaks():
    from council.checks import map_rules, rule_counts
    assert set(rule_counts(map_rules(good_map(), SEVEN)).values()) == {0}


def test_verdict_wording_anywhere_in_the_map_is_found():
    from council.checks import map_rules
    m = good_map()
    m["agreed"][0]["point"] = "On balance, the intro is slow."
    m["questions"][2] = "Is the best path to cut the story?"
    m["clashes"][0]["sides"][1]["position"] = "Overall it delays the offer."
    assert map_rules(m, SEVEN)["verdict"] == [{"where": "agreed 1", "phrases": ["on balance"]},
                                              {"where": "clash 1, side 2", "phrases": ["overall"]},
                                              {"where": "question 3", "phrases": ["the best path"]}]


def test_seat_counts_behind_agreed_singletons_and_clashes():
    from council.checks import map_rules
    m = good_map()
    m["agreed"].append({"point": "The fee is unclear.", "ids": ["A-weakness", "B-n2", "B-delete"]})
    m["singletons"][0]["ids"] = ["A-weakness", "C-n3"]
    m["clashes"][0]["sides"][1]["seat"] = "E"
    r = map_rules(m, SEVEN)
    # Four of seven is most; two of seven is not, however many IDs it lists.
    assert r["agreed_few"] == [{"entry": 2, "seats": ["A", "B"], "of": 7}]
    assert r["singleton_shared"] == [{"entry": 1, "seats": ["A", "C"]}]
    assert r["clash_one_seat"] == [1]


def test_half_the_seats_is_not_most():
    from council.checks import map_rules
    m = good_map()
    m["agreed"][0]["ids"] = ["A-delete", "B-weakness", "C-question"]
    assert map_rules(m, dict(list(SEVEN.items())[:6]))["agreed_few"] == [{"entry": 1, "seats": ["A", "B", "C"], "of": 6}]
    assert map_rules(m, dict(list(SEVEN.items())[:5]))["agreed_few"] == []


def test_agreed_points_and_clash_lines_that_refer_to_seats():
    from council.checks import map_rules
    m = good_map()
    m["agreed"][0]["point"] = "Several seats found the intro slow."
    m["clashes"][0]["sides"][1]["position"] = "Unlike the Taste seat, it calls the story a delay."
    m["clashes"][0]["sides"][0]["position"] = "The Taste view: it is the heart of the page."
    r = map_rules(m, SEVEN)
    assert [x["where"] for x in r["refs"]] == ["agreed 1", "clash 1, side 2"]
    assert "Several seats" in r["refs"][0]["refs"]


def test_verdict_words_the_work_itself_uses_are_not_counted():
    from council.checks import map_rules
    m = good_map()
    m["clashes"][0]["about"] = "The Overall Score widget"
    m["questions"][0] = "On balance, who reads the Overall Score?"
    r = map_rules(m, SEVEN, work="Our Overall Score widget leads the page.")
    assert r["verdict"] == [{"where": "question 1", "phrases": ["on balance"]}]


def test_the_chairman_cards_banned_words_are_all_checked():
    import re
    from council.checks import CHAIR_VERDICT
    card = (Path(__file__).parent.parent / "personas" / "chairman.md").read_text()
    banned = re.findall(r'"([^"]+)"', re.search(r"You never write (.*)", card).group(1))
    assert len(banned) == 4 and set(banned) <= set(CHAIR_VERDICT)


def test_old_maps_and_stray_ids_do_not_break_the_checks():
    from council.checks import map_rules, rule_counts
    old = {"singletons": [{"seat": "The Skeptic", "quote": "q", "point": "A point."}],
           "clashes": [{"about": "x", "sides": [{"seat": "The Skeptic", "quote": "q", "position": "Yes."},
                                                {"seat": "The Taste", "quote": "q", "position": "No."}]}],
           "questions": ["Why?"]}
    assert set(rule_counts(map_rules(old, SEVEN)).values()) == {0}
    m = good_map()
    m["agreed"][0]["ids"] = ["A-delete", "B-weakness", "C-question", "Z-n1"]
    assert map_rules(m, SEVEN)["agreed_few"] == [{"entry": 1, "seats": ["A", "B", "C"], "of": 7}]


def test_md_escape_keeps_model_text_literal():
    from council.checks import md_escape
    assert md_escape("a | *b*\n[c](d) <e>") == "a \\| \\*b\\* \\[c\\](d) \\<e\\>"
    assert md_escape("a\\b _x_ `c`") == "a\\\\b \\_x\\_ \\`c\\`"


def test_seat_names_the_work_uses_are_ordinary_words_there():
    from council.checks import map_rules
    names = {"A": "The Tenant", "B": "The Landlord", "C": "The Advocate"}
    m = {"singletons": [], "agreed": [], "questions": [],
         "clashes": [{"about": "The landlord's position on repairs", "sides": [
             {"seat": "A", "quote": "q", "position": "The tenant's deposit is at risk.", "ids": ["A-weakness"]},
             {"seat": "B", "quote": "q", "position": "Unlike the Advocate's view, repairs are covered.",
              "ids": ["B-weakness"]}]}]}
    r = map_rules(m, names, work="The landlord may enter with notice. The tenant pays the deposit.")
    assert [x["where"] for x in r["refs"]] == ["clash 1, side 2"]


def test_strip_echoed_labels_on_a_real_chair_map():
    import json
    from pathlib import Path

    from council.checks import strip_echoed_labels

    points = json.loads((Path(__file__).parent / "fixtures" / "chair-echoed-labels.json").read_text())["points"]
    m = {"singletons": [{"seat": "A", "quote": "q", "point": p, "ids": ["1"]} for p in points],
         "agreed": [], "clashes": [], "questions": [], "dropped": []}
    out, n = strip_echoed_labels(m)
    assert n == len(points) == 6
    for before, after in zip(points, (s["point"] for s in out["singletons"])):
        assert before.startswith("A singletons: ")
        assert after == before.removeprefix("A singletons: ")


def test_strip_echoed_labels_keeps_real_words_before_a_colon():
    from council.checks import strip_echoed_labels

    m = {"singletons": [{"seat": "B", "quote": "q", "point": "Pricing: the page never says what it costs.", "ids": ["1"]},
                        {"seat": "C", "quote": "q", "point": "About: the page has no founder names.", "ids": ["2"]}],
         "agreed": [{"point": "Agreed: the intro runs long.", "ids": ["3"]},
                    {"point": "A point: nobody says who pays.", "ids": ["4"]}],
         "clashes": [{"about": "clashes: whether to cut the demo",
                      "sides": [{"seat": "C", "quote": "q", "position": "C position: keep it.", "ids": ["5"]},
                                {"seat": "D", "quote": "q", "position": "Cut it.", "ids": ["6"]}]}],
         "questions": ["Questions: who is this for?", "A question: who pays?", "Why: now?"],
         "dropped": []}
    out, n = strip_echoed_labels(m)
    assert [s["point"] for s in out["singletons"]] == ["Pricing: the page never says what it costs.",
                                                       "About: the page has no founder names."]
    assert [a["point"] for a in out["agreed"]] == ["the intro runs long.", "A point: nobody says who pays."]
    assert out["clashes"][0]["about"] == "whether to cut the demo"
    assert [s["position"] for s in out["clashes"][0]["sides"]] == ["C position: keep it.", "Cut it."]
    assert out["questions"] == ["who is this for?", "A question: who pays?", "Why: now?"]
    assert n == 3
