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