import json
import re

from council import cli, marks, report, since, viewer
from council.prompts import round1_id

SERVER = {"model": "fake", "slots": 4, "ctx_per_slot": 8192, "model_path": "/m/fake.gguf", "build": "b1"}
PLAN_1 = ("# Plan\n\nShip on Friday.\n\nNo tests before launch.\n\nPricing is free forever.\n\n"
          "Support is by email only.\n")
PLAN_2 = ("# Plan\n\nShip on Monday.\n\nNo tests before launch.\n\nPricing starts at five dollars.\n\n"
          "Support is by email only.\n\nWe hire two people in March.\n")


def make_run(runs, name, work, answers, amap, created, cross=None, **meta_extra):
    """A finished run folder written by hand: answers maps seat id -> {field: (quote, point)}, in label order."""
    d = runs / name
    (d / "round1").mkdir(parents=True)
    labels = {chr(65 + i): sid for i, sid in enumerate(answers)}
    meta = {"id": name, "created": created, "status": "done", "title": "Plan", "about": "a plan, for me",
            "source": "/x/plan.md", "seed": 7, "server": SERVER, "stages": {}, "cross_review": bool(cross),
            "input": {"tokens": 100, "original_tokens": 100, "cut": False, "budget": 6000,
                      "digest": {"kind": "text", "version": 4}},
            "seats": [{"id": s, "name": f"The {s.title()}", "kind": "seat", "revision": "r"} for s in answers],
            "labels": labels, **meta_extra}
    (d / "run.json").write_text(json.dumps(meta))
    for sid, parts in answers.items():
        content = {f: {"quote": q, "point": p} for f, (q, p) in parts.items()}
        (d / "round1" / f"{sid}.json").write_text(json.dumps({"result": {"content": content}}))
    if cross:
        (d / "cross").mkdir()
        for sid in answers:
            notes = cross.get(sid, {"missed": [], "wrong": []})
            (d / "cross" / f"{sid}.json").write_text(json.dumps({"result": {"content": notes}}))
    if amap is not None:
        full = {"agreed": [], "clashes": [], "singletons": [], "questions": [], "dropped": [], **amap}
        (d / "angle-map.json").write_text(json.dumps(full))
    (d / "input.md").write_text(work)
    return d


def lone(label, field, point):
    return {"seat": label, "point": point, "quote": "", "ids": [round1_id(label, field)]}


def two_versions(tmp_path, link="like"):
    runs = tmp_path / "runs"
    first = make_run(runs, "2026-12-04-090000-plan", PLAN_1, {
        "skeptic": {"weakness": ("No tests before launch", "Launching untested risks a bad first week.")},
        "realist": {"weakness": ("Ship on Friday", "A Friday launch leaves no one to fix things.")},
        "taste": {"delete": ("Pricing is free forever", "Free forever is a promise that can't be kept."),
                  "question": ("Support is by email only", "Who answers the email?")},
    }, {"singletons": [lone("A", "weakness", "Untested launch"), lone("B", "weakness", "Friday launch"),
                       lone("C", "delete", "Free forever can't be kept"), lone("C", "question", "Email support")]},
        "2026-12-04T09:00:00+00:00")
    pid = {sid: round1_id(lab, f) for lab, sid, f in (("A", "skeptic", "weakness"), ("C", "taste", "delete"))}
    marks.merge(first, {"run": first.name, "marks": {
        pid["skeptic"]: {"mark": "deliberate", "at": "2026-12-08T12:00:00Z"},
        pid["taste"]: {"mark": "useful", "at": "2026-12-08T12:00:00Z"}}}, set(pid.values()))
    # The same seats under other labels: ids are per run, so the comparison must go by quote.
    second = make_run(runs, "2026-12-11-090000-plan", PLAN_2, {
        "realist": {"weakness": ("We hire two people in March", "Two hires in March is before any revenue.")},
        "skeptic": {"weakness": ("No tests before launch", "Launching untested still risks a bad first week.")},
        "taste": {"strength": ("Ship on Monday", "Monday gives the week to fix things.")},
    }, {"singletons": [lone("A", "weakness", "Hiring before revenue"), lone("B", "weakness", "Still untested"),
                       lone("C", "strength", "A Monday launch")]},
        "2026-12-11T09:00:00+00:00", **{link: first.name})
    return first, second


def test_since_last_time_sorts_the_earlier_map_by_whether_its_lines_are_still_there(tmp_path):
    _, second = two_versions(tmp_path)
    c = since.compare(second)
    assert c["date"] == "4 December"
    assert [u["text"] for u in c["gone"]] == ["Friday launch", "Free forever can't be kept"]
    assert [u["text"] for u in c["still"]] == ["Untested launch", "Email support"]
    assert [u["text"] for u in c["new"]] == ["Hiring before revenue", "A Monday launch"]
    assert c["still"][0]["mark"]["mark"] == "deliberate" and c["gone"][1]["mark"]["mark"] == "useful"
    # The same kind of point, worded alike, re-raises the line, so the owner's mark goes onto this run's own id.
    assert {k: (m["mark"], m["same"]) for k, m in c["carried"].items()} == {round1_id("B", "weakness"): ("deliberate", True)}
    assert c["unfollowed"] == []


def test_the_since_block_sits_at_the_top_of_both_reports_with_the_marks(tmp_path):
    _, second = two_versions(tmp_path, link="since")
    page = viewer.render(second)
    letter = page[page.index('id="view-letter"'):page.index('id="view-notes"')]
    block = letter[letter.index('id="since"'):letter.index("</section>", letter.index('id="since"'))]
    assert letter.index('id="since"') < letter.index('class="clusterbox"')
    assert "<h2>Since 4 December</h2>" in block and "still there," not in block
    # Every line linked to is there to land on, a line no point quotes this time too.
    assert all(f'id="notes-p{n}"' in page for n in re.findall(r'href="#notes-p(\d+)"', page))
    assert "You marked this deliberate on 8 December." in block
    assert re.search(r"Untested launch <a class=\"see\" href=\"#notes-p\d+\">See the line</a>", block)
    # In the map itself the re-raised point shows the mark, so it doesn't read as a fresh finding.
    prose = letter[letter.index('class="letterprose"'):]
    assert re.search(r"Still untested <a class=\"see\"[^>]*>See the line</a><span class=\"yours\">You marked this "
                     r"deliberate on 8 December\.</span>", prose)
    md = report.render(second)
    top = md[:md.index("## Raised by one seat only")]
    assert "## Since 4 December" in top and "- Untested launch (You marked this deliberate on 8 December)" in top
    assert "Gone or changed:" in top and "- Free forever can't be kept (You marked this useful on 8 December)" in top
    assert "- **The Skeptic:** Still untested (You marked this deliberate on 8 December)" in md


def test_a_run_compared_with_nothing_has_no_since_block_and_a_lost_one_says_so(tmp_path):
    first, second = two_versions(tmp_path)
    assert since.compare(first) is None and 'id="since"' not in viewer.render(first)
    for f in first.iterdir():
        f.unlink() if f.is_file() else None
    page = viewer.render(second)
    assert "The earlier run, 2026-12-04-090000-plan, is no longer in runs/ to compare with." in page


def test_the_since_flag_and_a_like_rerun_record_the_earlier_run(tmp_path, monkeypatch):
    from .test_like import runs_in, serve

    _, runs = serve(tmp_path, monkeypatch)
    work = tmp_path / "plan.md"
    work.write_text("# Plan\n\nShip the tool on Friday.\n")
    assert cli.main(["review", str(work), "--about", "a build plan, for me", "--seats", "skeptic,realist",
                     "--bench", "none"]) == 0
    first = runs_in(runs)[0]
    work.write_text("# Plan\n\nShip the tool on Monday.\n")
    assert cli.main(["review", str(work), "--about", "a build plan, for me", "--seats", "skeptic,taste",
                     "--bench", "none", "--since", first.name]) == 0
    second = next(d for d in runs_in(runs) if d != first)
    assert json.loads((second / "run.json").read_text())["since"] == first.name
    assert 'id="since"' in (second / "report.html").read_text()
    assert cli.main(["review", "--like", first.name]) == 0
    third = next(d for d in runs_in(runs) if d not in (first, second))
    assert json.loads((third / "run.json").read_text())["since"] == first.name


def test_marks_can_be_counted_across_a_chain_of_versions(tmp_path, monkeypatch, capsys):
    first, second = two_versions(tmp_path)
    monkeypatch.setattr(cli, "RUNS", first.parent)
    assert since.chain(second) == [second, first]
    assert cli.main(["marks", second.name, "--chain"]) == 0
    out = capsys.readouterr().out
    assert "across 2 versions" in out and re.search(r"Skeptic\s+useful 0  wrong 0  knew it 0  deliberate 1", out)
    assert cli.main(["marks", second.name]) == 0 and "no marks yet" in capsys.readouterr().out


def test_the_top_line_says_how_much_was_read(tmp_path):
    meta = {"input": {"cut": False, "digest": {"kind": "text"}}}
    assert report.read_line(meta) == "Read in full."
    meta["input"]["digest"]["kind"] = "page"
    assert report.read_line(meta) == ("Read in full. Text only: the page's pictures and layout weren't seen, "
                                      "and its links weren't opened.")
    doc = {"input": {"cut": True, "cut_pct": 40, "digest": {"kind": "document"}},
           "stages": {"chairman": {"work_cut": True, "work_tokens": 3000}}}
    work = "Read from a PDF. Not shown: layout and formatting, 3 images.\n\n## Text\nHello.\n"
    assert report.read_line(doc, work) == ("About 40% of the work was cut to fit and not reviewed. Text only, so not "
                                           "seen: layout and formatting, 3 images. The chair saw only the first 3000 "
                                           "tokens of it.")
    for kind in ("question", "decision", "image"):
        assert report.read_line({"input": {"digest": {"kind": kind}}}) == ""
    _, second = two_versions(tmp_path)
    page = viewer.render(second)
    assert page.index('<p class="hint readline">Read in full.</p>') < page.index('class="clusterbox"')
    assert "\nRead in full.\n" in report.render(second)


def test_every_point_left_off_the_map_is_listed_with_its_voice_and_line(tmp_path):
    runs = tmp_path / "runs"
    a, b, c = "skeptic", "realist", "taste"
    work = "# Plan\n\nShip on Friday.\n\nNo tests before launch.\n\nPricing is free forever.\n"
    d = make_run(runs, "2026-12-04-090000-plan", work, {
        a: {"weakness": ("No tests before launch", "Untested."), "delete": ("Ship on Friday", "Drop Friday.")},
        b: {"weakness": ("No tests before launch", "No tests, again."), "question": ("a line not in it", "Why?")},
        c: {"delete": ("Pricing is free forever", "Free forever can't last.")},
    }, {"singletons": [lone("A", "weakness", "Untested")],
        "dropped": [{"ids": [round1_id("B", "weakness")], "reason": "duplicate of another point"},
                    {"ids": [round1_id("A", "delete"), "C-n1"], "reason": "outside the work's scope"}]},
        "2026-12-04T09:00:00+00:00",
        cross={c: {"missed": [{"label": "A", "quote": "Pricing is free forever", "point": "Nobody priced it."}],
                   "wrong": []}},
        checks={"chairman": {"lone": {"removed": [{"seat": "C", "point": "Unlike the others, pricing",
                                                  "ids": [round1_id("C", "delete")]}]}}})
    page = viewer.render(d)
    also = page[page.index('id="also"'):page.index("</section>", page.index('id="also"'))]
    head = lambda h: also.index(f"<h3>{h}</h3>")  # noqa: E731
    assert (head("Outside the work&#x27;s scope") < head("Cut for naming other voices")
            < head("Never placed by the chair"))
    assert re.search(r"Skeptic\.</span> Drop Friday\. <a class=\"see\" href=\"#notes-p\d+\">", also)
    assert re.search(r"Taste, in cross-review\.</span> Nobody priced it\. <a class=\"see\" href=\"#notes-p\d+\">", also)
    assert "Taste.</span> Free forever can&#x27;t last." in also
    assert 'Realist.</span> Why? <a class="see" href="#notes-loose">' in also and 'id="notes-loose"' in page
    dupes = also[also.index("<details"):]
    assert "One duplicate of points on the map" in dupes and "No tests, again." in dupes
    # Each of the six points is on the map or in this list, exactly once.
    assert sum(also.count(t) for t in ("Drop Friday.", "Nobody priced it.", "Free forever can&#x27;t last.", "Why?",
                                       "No tests, again.")) == 5 and "Untested.<" not in also


WORK = "# Plan\n\nNo tests before launch.\n\nShip it.\n\nPricing is free forever.\n"
MARKED = "2026-12-08T12:00:00Z"


def versions(tmp_path, steps, marked=None):
    """Runs one after another, each compared with the one before: steps are (work, answers, map); marked is
    {(step, label, field): mark}."""
    runs, out = tmp_path / "runs", []
    for n, (work, answers, amap) in enumerate(steps):
        extra = {"since": out[-1].name} if out else {}
        out.append(make_run(runs, f"2026-12-{4 + 7 * n:02d}-090000-plan", work, answers, amap,
                            f"2026-12-{4 + 7 * n:02d}T09:00:00+00:00", **extra))
        given = {round1_id(lab, f): {"mark": m, "at": MARKED} for (k, lab, f), m in (marked or {}).items() if k == n}
        if given:
            marks.merge(out[-1], {"run": out[-1].name, "marks": given}, set(given))
    return out


def test_a_mark_stays_on_its_point_and_another_point_on_the_line_only_hears_the_line_was_marked(tmp_path):
    first, second = versions(tmp_path, [
        (WORK, {"skeptic": {"weakness": ("No tests before launch", "Untested launches break on day one.")}},
         {"singletons": [lone("A", "weakness", "Untested launch")]}),
        (WORK, {"realist": {"delete": ("No tests before launch", "Drop the launch date from the plan.")},
                "skeptic": {"strength": ("Ship it.", "Shipping early is good.")}},
         {"singletons": [lone("A", "delete", "Drop the date")]}),
    ], marked={(0, "A", "weakness"): "wrong"})
    c = since.compare(second)
    assert c["carried"][round1_id("A", "delete")]["same"] is False
    assert [u["text"] for u in c["new"]] == ["Drop the date"], "a different point on a marked line is still new"
    page = viewer.render(second)
    block = page[page.index('id="since"'):page.index("</section>", page.index('id="since"'))]
    # The earlier point itself is still there with its own mark; the new point is listed as new.
    assert re.search(r"Untested launch <a [^>]+>See the line</a><span class=\"yours\">You marked this wrong", block)
    assert "Drop the date" in block[block.index("<h3>Raised this time</h3>"):]
    md = report.render(second)
    assert "- Drop the date" in md[md.index("Raised this time:"):]
    prose = page[page.index('class="letterprose"'):]
    assert "On a line you marked wrong on 8 December." in prose and "You marked this wrong" not in prose


def test_a_point_worded_alike_by_another_seat_counts_as_the_same_point(tmp_path):
    _, second = versions(tmp_path, [
        (WORK, {"skeptic": {"weakness": ("No tests before launch", "Untested launches break on day one.")}},
         {"singletons": [lone("A", "weakness", "Untested launch")]}),
        (WORK, {"realist": {"weakness": ("No tests before launch", "Untested launches break on day one, surely.")}},
         {"singletons": [lone("A", "weakness", "Untested, again")]}),
    ], marked={(0, "A", "weakness"): "deliberate"})
    c = since.compare(second)
    assert c["new"] == [] and c["carried"][round1_id("A", "weakness")]["same"] is True


def test_the_same_words_in_another_kind_of_point_are_not_the_same_point(tmp_path):
    _, second = versions(tmp_path, [
        (WORK, {"skeptic": {"weakness": ("No tests before launch", "Untested launches break on day one.")}},
         {"singletons": [lone("A", "weakness", "Untested launch")]}),
        (WORK, {"realist": {"delete": ("No tests before launch", "Untested launches break on day one, surely.")}},
         {"singletons": [lone("A", "delete", "Untested, again")]}),
    ], marked={(0, "A", "weakness"): "deliberate"})
    c = since.compare(second)
    assert c["carried"][round1_id("A", "delete")]["same"] is False
    assert [u["text"] for u in c["new"]] == ["Untested, again"]


ORB = "needs macOS with OrbStack (the host reaches Gitea on an internal network, which OrbStack routes)"
REFEREE = "The referee model estimates the odds and never sees the goal."


def test_the_same_seats_same_part_about_something_else_does_not_carry_a_mark(tmp_path):
    # From two real reruns: the simplicity seat's delete was about OrbStack, then about the referee. Neither quotes a
    # line here, so only the points themselves can match them, as the old same-seat, same-part rule wrongly did.
    _, second = versions(tmp_path, [
        (f"# Run it\n\n{ORB}\n\n{REFEREE}\n", {"simplicity": {"delete": ("", (
            "Remove the OrbStack requirement entirely. It forces users to install proprietary, non-standard software "
            "just to run a Python script. This constraint should be a footnote about the author's setup, not a "
            "gatekeeper in the 'Run it' instructions."))}},
         {"singletons": [lone("A", "delete", "Drop OrbStack")]}),
        (f"# Run it\n\n{ORB}\n\n{REFEREE}\n", {"simplicity": {"delete": ("", (
            "Remove the entire 'Referee' concept from the architecture diagrams and text. Replace 'Referee model' with "
            "'Keyed Dice' everywhere. The system does not have a referee; it has a seeded hash function."))}},
         {"singletons": [lone("A", "delete", "Drop the referee")]}),
    ], marked={(0, "A", "delete"): "wrong"})
    c = since.compare(second)
    assert c["carried"] == {}
    assert [(u["text"], u["earlier"]) for u in c["unfollowed"]] == [("Drop OrbStack", True), ("Drop the referee", False)]
    page = viewer.render(second)
    prose = page[page.index('class="letterprose"'):]
    assert "You marked this" not in prose and "On a line you marked" not in prose


MERCURY = ("neptune-fork: Le Verrier's 1846 prediction of Neptune refitted from his Uranus observations, and a study "
           "of the British search; a pre-registered Mercury test stopped at its validation gates.")


def test_a_reworded_question_on_the_same_line_is_a_known_miss(tmp_path):
    # Accepted: the same question, reworded (word overlap 0.25), only hears that its line was marked; the owner
    # marks it again rather than risk a mark landing on a different criticism.
    work = f"# Projects\n\n{MERCURY}\n"
    _, second = versions(tmp_path, [
        (work, {"attacker": {"question": (MERCURY, (
            "You mention a 'pre-registered Mercury test stopped at its validation gates'. I cannot see what that test "
            "is or why it stopped. If I clone this repo and run the test locally, do I get the same failure message? "
            "Or does the code silently pass because the validation logic is missing? Show me the gate, or admit the "
            "test is hypothetical."))}},
         {"singletons": [lone("A", "question", "What is the Mercury test?")]}),
        (work, {"attacker": {"question": (MERCURY, (
            "You mention a 'pre-registered Mercury test stopped at its validation gates.' I don't see the registration "
            "or the specific validation rules in your README. If I ask you to show me the test, you can't. If I ask "
            "you to run it again, how do I know the new results aren't just you tweaking the code until it passes? "
            "How do I verify the 'stopped' status?"))}},
         {"singletons": [lone("A", "question", "Show the Mercury test")]}),
    ], marked={(0, "A", "question"): "wrong"})
    c = since.compare(second)
    assert c["carried"][round1_id("A", "question")]["same"] is False
    assert [u["text"] for u in c["new"]] == ["Show the Mercury test"]
    prose = viewer.render(second)
    prose = prose[prose.index('class="letterprose"'):]
    assert "On a line you marked wrong on 8 December." in prose and "You marked this wrong" not in prose


def test_a_mark_lasts_across_versions_until_the_owner_changes_it(tmp_path):
    skeptic = {"skeptic": {"weakness": ("No tests before launch", "Untested launches break on day one.")}}
    amap = {"singletons": [lone("A", "weakness", "Untested launch")]}
    runs = versions(tmp_path, [(WORK, skeptic, amap)] * 3, marked={(0, "A", "weakness"): "deliberate"})
    c = since.compare(runs[2])
    assert since.marked(c["still"][0]["mark"], "2026") == "You marked this deliberate on 8 December."
    assert c["new"] == []
    # A mark given in the middle version wins over the one it carried.
    marks.merge(runs[1], {"run": runs[1].name, "marks": {round1_id("A", "weakness"): {
        "mark": "useful", "at": "2026-12-12T12:00:00Z"}}}, {round1_id("A", "weakness")})
    assert since.compare(runs[2])["still"][0]["mark"]["mark"] == "useful"


def test_what_cant_be_followed_is_listed_not_dropped(tmp_path):
    _, second = versions(tmp_path, [
        (WORK, {"skeptic": {"missing": ("", "No rollback plan.")}}, {"singletons": [lone("A", "missing", "No rollback")]}),
        (WORK, {"realist": {"question": ("a line that isn't there", "Who signs off on the budget?")}},
         {"singletons": [lone("A", "question", "Rollback, still")]}),
    ])
    c = since.compare(second)
    assert [(u["text"], u["earlier"]) for u in c["unfollowed"]] == [("No rollback", True), ("Rollback, still", False)]
    md = report.render(second)
    assert "Couldn't be followed:" in md and "- No rollback (On the 4 December map)" in md
    assert "- Rollback, still (On this map)" in md
    page = viewer.render(second)
    assert "<h3>Couldn&#x27;t be followed</h3>" in page and "Rollback, still" in page


def test_a_repeated_line_is_gone_when_a_copy_goes_and_unfollowed_when_it_multiplies(tmp_path):
    one, two = "# Plan\n\nShip it.\n\nMore.\n", "# Plan\n\nShip it.\n\nMore.\n\nShip it.\n"
    answers = {"skeptic": {"weakness": ("Ship it", "Too soon.")}}
    amap = {"singletons": [lone("A", "weakness", "Too soon")]}
    _, second = versions(tmp_path, [(one, answers, amap), (two, answers, amap)])
    c = since.compare(second)
    assert c["still"] == [] and c["unfollowed"][0]["text"] == "Too soon"
    _, second = versions(tmp_path / "back", [(two, answers, amap), (one, answers, amap)])
    assert [u["text"] for u in since.compare(second)["gone"]] == ["Too soon"]


def test_each_side_of_a_split_shows_its_own_mark(tmp_path):
    split = {"clashes": [{"about": "Testing", "sides": [
        {"seat": "A", "position": "Test first", "quote": "", "ids": [round1_id("A", "weakness")]},
        {"seat": "B", "position": "Ship first", "quote": "", "ids": [round1_id("B", "strength")]}]}]}
    answers = {"skeptic": {"weakness": ("No tests before launch", "Untested launches break on day one.")},
               "realist": {"strength": ("Ship it.", "Shipping early teaches the most.")}}
    _, second = versions(tmp_path, [(WORK, answers, split), (WORK, answers, split)],
                         marked={(0, "B", "strength"): "knew"})
    prose = viewer.render(second)
    prose = prose[prose.index('class="letterprose"'):]
    test_first = prose[prose.index("Test first"):prose.index("Ship first")]
    assert "You marked" not in test_first
    assert "You marked this as known on 8 December." in prose[prose.index("Ship first"):]
    md = report.render(second)
    assert "Ship first (You marked this as known on 8 December)" in md and "Test first (" not in md


def test_since_is_recorded_by_folder_name_and_needs_a_map(tmp_path, monkeypatch, capsys):
    import argparse
    from types import SimpleNamespace

    import pytest

    runs = tmp_path / "runs"
    named = make_run(runs, "2026-12-04-090000-plan", WORK, {"skeptic": {}}, {}, "2026-12-04T09:00:00+00:00")
    meta = json.loads((named / "run.json").read_text())
    (named / "run.json").write_text(json.dumps({**meta, "id": "an-older-id"}))
    bare = make_run(runs, "2026-12-05-090000-plan", WORK, {"skeptic": {}}, None, "2026-12-05T09:00:00+00:00")
    monkeypatch.setattr(cli, "RUNS", runs)
    p = argparse.ArgumentParser()
    args = SimpleNamespace(since=named.name, resume=None, like_dir=None)
    cli.since_default(p, args)
    assert args.since_id == named.name
    with pytest.raises(SystemExit):
        cli.since_default(p, SimpleNamespace(since=bare.name, resume=None, like_dir=None))
    assert "has no map to compare with" in capsys.readouterr().err
    args = SimpleNamespace(since=None, resume=None, like_dir=bare)
    cli.since_default(p, args)
    assert args.since_id is None and "The earlier run has no map to compare with." in capsys.readouterr().err


def test_a_recorded_empty_since_is_not_compared_and_odd_ids_still_head_the_block(tmp_path):
    first, second = two_versions(tmp_path)
    meta = json.loads((second / "run.json").read_text())
    (second / "run.json").write_text(json.dumps({**meta, "since": None}))
    assert since.compare(second) is None
    (second / "run.json").write_text(json.dumps({**meta, "since": "elsewhere-plan"}))
    assert "<h2>Since elsewhere-plan</h2>" in viewer.render(second)


def test_a_broken_earlier_run_still_leaves_a_report(tmp_path):
    first, second = two_versions(tmp_path, link="since")
    (first / "round1" / "skeptic.json").write_text("{not json")
    page, md = viewer.render(second), report.render(second)
    assert f"Couldn&#x27;t compare with {first.name}: " in page and f"Couldn't compare with {first.name}: " in md


def test_a_run_with_no_map_lists_nothing_as_also_raised(tmp_path):
    d = make_run(tmp_path / "runs", "2026-12-04-090000-plan", WORK,
                 {"skeptic": {"weakness": ("Ship it.", "Too soon.")}}, None, "2026-12-04T09:00:00+00:00")
    assert 'id="also"' not in viewer.render(d)


def identical_copy(tmp_path):
    work = ("Page: x\nDates: 2026 to 2027\n\n## Text\n# Plan\n\nDates: 2026 to 2027\n\nNo tests before launch.\n\n"
            "Ship it.\n\nShip it.\n")
    answers = {"skeptic": {"weakness": ("Dates: 2026 to 2027", "The dates are vague."),
                           "missing": ("", "No rollback plan.")},
               "realist": {"delete": ("Ship it.", "Twice the same line."),
                           "strength": ("No tests before launch", "At least it's honest.")}}
    amap = {"singletons": [lone("A", "weakness", "Vague dates"), lone("A", "missing", "No rollback"),
                           lone("B", "delete", "A repeated line"),
                           # An entry made only of a cross-review "wrong" note, and one from a map without ids
                           # whose quote finds no point.
                           {"seat": "B", "point": "The skeptic misread the dates", "quote": "", "ids": ["B-n1"]},
                           {"seat": "A", "point": "Launch planning is thin overall", "quote": "nothing like this"}],
            "dropped": [{"ids": [round1_id("B", "strength")], "reason": "fits no entry"}]}
    cross = {"realist": {"missed": [], "wrong": [
        {"label": "A", "quote": "The dates are vague", "point": "The dates are exact years, not vague."}]}}
    runs, out = tmp_path / "runs", []
    for n in range(3):
        extra = {"since": out[-1].name} if out else {}
        out.append(make_run(runs, f"2026-12-{4 + 7 * n:02d}-090000-plan", work, answers, amap,
                            f"2026-12-{4 + 7 * n:02d}T09:00:00+00:00", cross=cross, **extra))
    pid = round1_id("B", "strength")
    marks.merge(out[0], {"run": out[0].name, "marks": {pid: {"mark": "useful", "at": MARKED}}}, {pid})
    return out


def test_a_run_compared_with_an_identical_copy_has_nothing_gone_or_lost(tmp_path):
    _, second, _ = identical_copy(tmp_path)
    c = since.compare(second)
    assert c["gone"] == [] and c["new"] == [] and c["unfollowed"] == []
    page = viewer.render(second)
    assert "B-n1" in {p["id"] for p in viewer.load(second)["points"]} and "Couldn&#x27;t be followed" not in page
    assert [(u["text"], u["line"] is None) for u in c["still"]] == [
        ("Vague dates", False), ("A repeated line", False), ("At least it's honest.", False),
        ("No rollback", True), ("The skeptic misread the dates", True), ("Launch planning is thin overall", True)]


def test_a_mark_on_an_off_map_point_lasts_across_versions(tmp_path):
    _, _, third = identical_copy(tmp_path)
    still = {u["text"]: u for u in since.compare(third)["still"]}
    assert since.marked(still["At least it's honest."]["mark"], "2026") == "You marked this useful on 8 December."


def test_a_map_with_no_quotable_entries_is_all_still_there_on_an_identical_copy(tmp_path):
    answers = {"skeptic": {"missing": ("", "No rollback plan.")}, "realist": {"question": ("", "Who pays?")}}
    amap = {"singletons": [lone("A", "missing", "No rollback"), lone("B", "question", "Who pays"),
                           {"seat": "A", "point": "Launch planning is thin", "quote": "nothing like this"}]}
    _, second = versions(tmp_path, [(WORK, answers, amap)] * 2, marked={(0, "A", "missing"): "deliberate"})
    c = since.compare(second)
    assert [u["text"] for u in c["still"]] == ["No rollback", "Who pays", "Launch planning is thin"]
    assert c["gone"] == c["new"] == c["unfollowed"] == [] and since.gap_line(c) == ""
    assert since.marked(c["still"][0]["mark"], "2026") == "You marked this deliberate on 8 December."
    page = viewer.render(second)
    block = page[page.index('id="since"'):page.index("</section>", page.index('id="since"'))]
    assert "See the line" not in block and "No rollback" in block and "Neither map" not in block


def test_an_identical_copy_matches_points_too_short_to_overlap(tmp_path):
    answers = {"skeptic": {"question": ("", "Why?")}, "realist": {"weakness": ("No tests before launch", "Is it?")}}
    amap = {"singletons": [lone("A", "question", "Why"), lone("B", "weakness", "Is it")]}
    _, second = versions(tmp_path, [(WORK, answers, amap), (WORK, answers, amap)],
                         marked={(0, "A", "question"): "wrong", (0, "B", "weakness"): "wrong"})
    c = since.compare(second)
    assert c["new"] == [] and c["unfollowed"] == [] and c["gone"] == []
    assert all(m["same"] for m in c["carried"].values()) and len(c["carried"]) == 2
