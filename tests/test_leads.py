import asyncio
import json

import pytest

from council import leads, prompts
from council.cards import council, load_cards
from council.inputs import Work
from council.leads import Fact, clash, value_of
from council.llm import Server
from council.review import Progress, new_run, review

from .fake_server import FakeServer, fill

TEXT = ("# Walking weekend\n\nWe meet at the station at 9:30am on Saturday 14 March.\n\n"
        "The coach costs £12 each and leaves from the town hall.\n\n"
        "Reminder: be at the station by 10:15 on Saturday. Coach tickets are £12.\n\n"
        "Lunch is at the Red Lion, about three miles in.")


@pytest.mark.parametrize("a, b, expected", [
    ("9:30am", "10:15", True),
    ("3pm", "15:00", False),
    ("10.30am", "10:30", False),
    ("£12", "£12.00", False),
    ("£12", "£15", True),
    ("£2,500", "$2,500", True),
    ("14 March", "March 14", False),
    ("Saturday 14 March", "Sunday 14 March", True),
    ("14 March 2026", "14 March 2027", True),
    ("Saturday", "14 March", False),
    ("twelve", "12", False),
    ("9 volunteers", "12 volunteers", True),
    ("40%", "45 per cent", True),
    ("Hall A", "Hall B", True),
    ("Dr Patel", "Patel", False),
    ("the town hall", "village hall", True),
    ("2.50", "2.5", False),
    ("6 months", "12 months", True),
    ("Sunrise Hall", "Sunset Hall", True),
    ("Friends House", "Friends House", False),
    ("3 markets", "three markets", False),
    ("2 decks", "three decks", True),
    ("Junction 12", "Junction 14", True),
    ("Saturday 14th March at 10am", "Saturday 14 March at 11am", True),
    ("Saturday 14th March at 10am", "14 March, 10:00", False),
    ("10am-4pm", "10am-5pm", True),
    ("10 am to 4 pm", "10am - 4pm", False),
    ("Gate 5 at 10am", "10am", False),
    ("£1.2 million", "£1,200,000", False),
    ("£1.2bn", "£1.2 billion", False),
    ("£2.50pp", "£2.50", False),
    ("£5 more", "£5", False),
    ("£12", "£12 or £20 for two", False),
    ("1 hour", "2 hours", True),
    ("2 hours", "two hours", False),
    ("room 1", "room 12", True),
    ("14/03/2026", "14 March 2026", False),
    ("2026-03-14", "March 14, 2026", False),
    ("14/03/2026", "15 March 2026", True),
    ("noon", "12pm", False),
    ("every day", "Wednesday to Sunday", True),
    ("daily", "Monday to Sunday", False),
    ("Mon-Fri", "Monday to Friday", False),
    ("250g", "400g", True),
    ("250g", "250 g", False),
    ("about 400", "600", True),
    ("3.12", "3.8+", True),
    ("3.8+", "4", False),
    ("Saturday", "Saturdays and Sundays", False),
    ("Monday", "Mon-Fri", False),
    ("Saturday", "Mon-Fri", True),
    ("within seven days", "within 14 days", True),
    ("every day except Monday", "Tuesday to Sunday", False),
    ("every day except Monday", "every day", True),
    ("2nd floor", "3rd floor", True),
    ("10-12", "11", False),
    ("10-12", "14", True),
    ("1.5-2 hours", "3 hours", True),
    ("over 100", "under 100", False),
    ("over 100", "50", True),
    ("one hundred", "100", False),
    ("two to three hours", "4 hours", True),
    ("two to three hours", "3 hours", False),
    ("about 400", "420", False),
    ("over 100", "120", False),
    ("up to 30 people", "30 people", False),
    ("14 March 2026", "14 March and 21 March", False),
    ("Gate 5 at 10am", "Gate 6 at 10am", True),
    ("Sun Inn", "Moon Inn", True),
    ("Sunday at 10am", "Sun 10am", False),
    ("5 buses", "6 bus", True),
    ("doors 7pm, start 7:30pm", "7:30pm start", False),
])
def test_values_clash_only_when_the_same_kind_differs(a, b, expected):
    assert clash(value_of(a), value_of(b)) is expected


def test_subjects_match_across_word_order_and_plurals_but_not_different_things():
    s = leads.subject
    assert leads.same_subject(s("date of the trip"), s("trip date"))
    assert leads.same_subject(s("application deadline"), s("deadline for applications"))
    assert not leads.same_subject(s("person name"), s("person name")), "a shared type word isn't a subject"
    assert leads.same_subject(s("amount of lentils"), s("amount of lentils added"))
    assert leads.same_subject(s("warm-up arrival time"), s("warm-up start aim time"))
    for x, y in [("adult ticket price", "child ticket price"), ("first rehearsal date", "last rehearsal date"),
                 ("morning session start", "afternoon session start"), ("basic plan price", "pro plan price"),
                 ("plus plan price", "basic plan price")]:
        assert not leads.same_subject(s(x), s(y)), (x, y)
    assert not leads.same_subject(s("the"), s("the"))
    assert not leads.same_subject(s("price each"), s("total price"))


def test_a_row_counts_only_when_its_quote_is_in_the_work_and_its_value_in_the_quote():
    assert leads.grounded(Fact("coach price", "£12", "The coach costs £12 each"), TEXT)
    assert not leads.grounded(Fact("coach price", "£14", "The coach costs £12 each"), TEXT)
    assert not leads.grounded(Fact("coach price", "£12", "The coach costs £12 per head"), TEXT)


def test_find_flags_two_statements_with_different_values_and_nothing_else():
    facts = [
        Fact("meeting time", "9:30am", "We meet at the station at 9:30am on Saturday 14 March."),
        Fact("meeting time", "10:15", "Reminder: be at the station by 10:15 on Saturday."),
        Fact("coach price", "£12", "The coach costs £12 each and leaves from the town hall."),
        Fact("coach price", "£12", "Coach tickets are £12."),
        Fact("lunch place", "Red Lion", "Lunch is at the Red Lion, about three miles in."),
        Fact("lunch place", "Crown", "Lunch is at the Crown."),  # not in the work
    ]
    found, counts = leads.find(facts, TEXT)
    assert counts == {"facts": 6, "ungrounded": 1, "leads": 1}
    assert found[0]["says"] == "two values for 'meeting time': 9:30am and 10:15"
    assert "9:30am" in found[0]["quote"] and "10:15" in found[0]["quote"]


def test_one_statement_listed_twice_or_a_repeat_pair_is_one_lead_at_most():
    a = Fact("meeting time", "9:30am", "We meet at the station at 9:30am")
    b = Fact("meeting time", "10:15", "be at the station by 10:15")
    found, counts = leads.find([a, b, a, b, Fact("meeting time", "9:30am", "the station at 9:30am")], TEXT)
    assert counts["leads"] == 1


def test_leads_past_the_cap_are_cut_and_counted(monkeypatch):
    monkeypatch.setattr(leads, "MAX_LEADS", 1)
    facts = [Fact("meeting time", "9:30am", "at 9:30am on Saturday"), Fact("meeting time", "10:15", "by 10:15 on"),
             Fact("coach price", "£12", "The coach costs £12 each"), Fact("coach price", "12", "Coach tickets are £12")]
    text = TEXT + "\n\nThe coach costs £15 now."
    facts.append(Fact("coach price", "£15", "The coach costs £15 now."))
    found, counts = leads.find(facts, text)
    assert len(found) == 1 and counts["leads"] == 2 and counts["leads_cut"] == 1


def test_chunks_cut_between_paragraphs_and_keep_everything():
    text = "\n\n".join(f"Paragraph {i}. " + "word " * 30 for i in range(20))
    parts = leads.chunks(text, limit=500)
    assert len(parts) > 1 and all(len(p) <= 500 for p in parts)
    assert "".join(parts) == text


def test_the_block_comes_after_the_work_and_says_the_seats_judge():
    w = Work(title="t", source="text", text=TEXT, tokens=1, original_tokens=1, cut=False,
             leads=[{"kind": "two statements", "quote": "a / b", "says": "two values for 'x': 1 and 2"}])
    block = prompts.work_block(w)
    assert block.index("</work>") < block.index("<leads>") < block.index("Possible inconsistencies") < block.index("</leads>")
    assert "- a / b: two values for 'x': 1 and 2" in block and "for you to judge" in block
    assert "facts check" not in prompts.work_block(Work(title="t", source="text", text=TEXT, tokens=1,
                                                        original_tokens=1, cut=False))


def test_the_prompt_takes_only_the_work():
    msg = leads.messages("PART", "a trip plan", 1, 3)[0]["content"]
    assert "This is part 2 of 3 of the work." in msg and "What this is: a trip plan" in msg and "PART" in msg


def answer(body):
    schema = body["response_format"]["json_schema"]["schema"]
    if "facts" in schema["properties"]:
        return {"facts": [
            {"about": "meeting time", "value": "9:30am", "quote": "We meet at the station at 9:30am"},
            {"about": "meeting time", "value": "10:15", "quote": "be at the station by 10:15 on Saturday"},
            {"about": "coach price", "value": "£14", "quote": "The coach costs £14"},
        ]}
    return fill(schema)


async def run(tmp_path, fake, on: bool, monkeypatch):
    import council.review as rv
    monkeypatch.setattr(rv, "review_settings", lambda: {"endorse": False, "leads": on})
    seats, chair = council(load_cards(), ["attacker", "advocate", "realist"])
    w = Work(title="Walking weekend", source="text", text=TEXT, tokens=len(TEXT) // 4,
             original_tokens=len(TEXT) // 4, cut=False, about="a trip plan, for the walkers")
    async with Server("http://fake:8080", transport=fake.transport()) as server:
        settings = await server.connect()
        run_dir = new_run(tmp_path, w, seats, chair, settings, seed=7, budget=6000)
        meta = await review(server, run_dir, seats, chair, Progress(open("/dev/null", "w")))
    return run_dir, meta


def test_leads_are_off_by_default_and_cost_no_call(tmp_path, monkeypatch):
    fake = FakeServer(slots=2, answer=answer)
    run_dir, meta = asyncio.run(run(tmp_path, fake, False, monkeypatch))
    assert meta["leads"] == {"on": False}
    assert not any("facts" in b["response_format"]["json_schema"]["schema"]["properties"] for b in fake.chats())
    assert not (run_dir / "leads.json").exists()


def test_with_leads_on_every_seat_and_the_chair_sees_them(tmp_path, monkeypatch):
    fake = FakeServer(slots=2, answer=answer)
    run_dir, meta = asyncio.run(run(tmp_path, fake, True, monkeypatch))
    assert meta["status"] == "done"
    assert meta["leads"]["on"] is True and meta["leads"]["leads"] == 1 and meta["leads"]["ungrounded"] == 1
    assert meta["leads"]["prompt"] == leads.prompt_hash() and meta["stages"]["leads"]["calls"] == 1
    assert json.loads((run_dir / "leads.json").read_text())[0]["says"].startswith("two values for 'meeting time'")
    others = [b for b in fake.chats() if "facts" not in b["response_format"]["json_schema"]["schema"]["properties"]]
    assert others and all("two values for 'meeting time': 9:30am and 10:15" in b["messages"][-1]["content"]
                          for b in others)


async def resume(run_dir, fake):
    seats, chair = council(load_cards(), ["attacker", "advocate", "realist"])
    async with Server("http://fake:8080", transport=fake.transport()) as server:
        await server.connect()
        return await review(server, run_dir, seats, chair, Progress(open("/dev/null", "w")))


def seat_chats(fake):
    return [b for b in fake.chats() if "facts" not in b["response_format"]["json_schema"]["schema"]["properties"]]


def test_a_resumed_run_rebuilds_the_leads_from_the_saved_call(tmp_path, monkeypatch):
    run_dir, _ = asyncio.run(run(tmp_path, FakeServer(slots=2, answer=answer), True, monkeypatch))
    for f in (run_dir / "round1").glob("*.json"):
        f.unlink()
    fake = FakeServer(slots=2, answer=answer)
    meta = asyncio.run(resume(run_dir, fake))
    assert meta["status"] == "done" and meta["leads"]["leads"] == 1
    assert len(seat_chats(fake)) == 3 and len(fake.chats()) == 3, "round one again, no new facts call"
    assert all("two values for 'meeting time'" in b["messages"][-1]["content"] for b in seat_chats(fake))


def test_a_failed_facts_call_leaves_a_review_without_leads(tmp_path, monkeypatch):
    def broken(body):
        if "facts" in body["response_format"]["json_schema"]["schema"]["properties"]:
            raise RuntimeError("facts call broke")
        return fill(body["response_format"]["json_schema"]["schema"])
    fake = FakeServer(slots=2, answer=broken)
    run_dir, meta = asyncio.run(run(tmp_path, fake, True, monkeypatch))
    assert meta["status"] == "done" and "facts call broke" in meta["leads"]["failed"]
    assert not any("<leads>" in b["messages"][-1]["content"] for b in seat_chats(fake))
    fake2 = FakeServer(slots=2, answer=answer)
    assert "failed" in asyncio.run(resume(run_dir, fake2))["leads"] and fake2.chats() == [], \
        "no retry once seats have answered"
    for f in (run_dir / "round1").glob("*.json"):
        f.unlink()
    fake3 = FakeServer(slots=2, answer=answer)
    meta3 = asyncio.run(resume(run_dir, fake3))
    assert "failed" not in meta3["leads"] and meta3["leads"]["leads"] == 1, "retried before any seat answered"


def test_a_run_from_before_leads_resumes_without_them(tmp_path, monkeypatch):
    run_dir, _ = asyncio.run(run(tmp_path, FakeServer(slots=2, answer=answer), False, monkeypatch))
    meta = json.loads((run_dir / "run.json").read_text())
    del meta["leads"]
    (run_dir / "run.json").write_text(json.dumps(meta))
    for f in (run_dir / "round1").glob("*.json"):
        f.unlink()
    import council.review as rv
    monkeypatch.setattr(rv, "review_settings", lambda: {"endorse": False, "leads": True})
    fake = FakeServer(slots=2, answer=answer)
    assert asyncio.run(resume(run_dir, fake))["leads"] == {"on": False}
    assert not any("facts" in b["response_format"]["json_schema"]["schema"]["properties"] for b in fake.chats())


def test_a_picture_gets_no_facts_call(tmp_path, monkeypatch):
    import council.review as rv
    from .test_images import png
    monkeypatch.setattr(rv, "review_settings", lambda: {"endorse": False, "leads": True})
    seats, chair = council(load_cards(), ["attacker", "advocate", "realist"])
    w = Work(title="Poster", source="poster.png", text="[The work is the picture poster.png, shown above.]",
             tokens=10, original_tokens=10, cut=False, about="a poster", image=str(png(tmp_path / "poster.png")))
    fake = FakeServer(slots=2, answer=answer)

    async def go():
        async with Server("http://fake:8080", transport=fake.transport()) as server:
            settings = await server.connect()
            run_dir = new_run(tmp_path / "runs", w, seats, chair, settings, seed=7, budget=6000)
            return await review(server, run_dir, seats, chair, Progress(open("/dev/null", "w")))
    meta = asyncio.run(go())
    assert meta["leads"] == {"on": True} and not any(
        "facts" in b["response_format"]["json_schema"]["schema"]["properties"] for b in fake.chats())


def test_the_warm_up_stops_after_the_leads_too():
    from council.review import warm_steps
    prefix = "sys <work>w</work>\n\n<leads>\nx\n</leads>\n\nrules"
    assert warm_steps(prefix)[-1].endswith("</leads>\n\n")


def test_list_items_differ_freely_but_a_mention_outside_the_list_is_a_lead():
    text = ("Rehearsals:\n- 5 March\n- 12 March\n\nBring tickets to the 12 March rehearsal.\n\n"
            "The final rehearsal is on 26 March.")
    items = [Fact("rehearsal date", "5 March", "5 March", True), Fact("rehearsal date", "12 March", "12 March", True)]
    assert leads.find(items + [Fact("rehearsal date", "12 March", "Bring tickets to the 12 March rehearsal.")],
                      text)[0] == []
    found, _ = leads.find(items + [Fact("rehearsal date", "26 March", "The final rehearsal is on 26 March.")], text)
    assert len(found) == 1 and found[0]["kind"] == "not in the list"
    assert found[0]["says"] == "'26 March' is none of the values listed for 'rehearsal date': 5 March, 12 March"
    other = [Fact("concert time", "7pm", "The final rehearsal is on 26 March.")]
    assert leads.find(items + other, text)[0] == [], "a different subject is never compared with the list"
    assert leads.parse({"facts": [{"about": "a", "value": "1", "quote": "q", "one_of_several": True}]})[0].several


def test_an_unmarked_item_of_a_list_is_not_a_lead():
    text = "Rehearsals are on 5 March, 12 March and 19 March.\n\nRehearsals:\n- 2 April\n- 9 April\n- 16 April"
    sentence = "Rehearsals are on 5 March, 12 March and 19 March."
    rows = [Fact("rehearsal date", "5 March", sentence, True), Fact("rehearsal date", "12 March", sentence, True),
            Fact("rehearsal date", "19 March", sentence)]
    assert leads.find(rows, text)[0] == []
    bullets = [Fact("practice date", "2 April", "2 April", True), Fact("practice date", "9 April", "9 April", True),
               Fact("practice date", "16 April", "16 April")]
    assert leads.find(bullets, text)[0] == []


def test_two_plans_prices_are_kept_apart_by_the_list_flag_not_the_subject():
    text = "Basic is £5 a month.\n\nPro is £10 a month."
    rows = [Fact("price of basic plan", "£5", "Basic is £5 a month.", True),
            Fact("price of pro plan", "£10", "Pro is £10 a month.", True)]
    assert leads.find(rows, text)[0] == []
