import asyncio
import html
import json
import re

from council import viewer

from .test_review import FakeServer, run_review

PARTS = ("strength", "weakness", "delete", "question", "double_down", "missing")

VERDICTS = re.compile(r"\b(verdict is|score|rating|ready to ship|not ready|recommend(?:ed)? (?:ship|launch)|"
                      r"great|excellent|strong work|weak work|pass|fail)\b", re.I)


def page_for(tmp_path):
    run_dir, _, _ = asyncio.run(run_review(tmp_path, FakeServer(slots=4)))
    return run_dir, viewer.render(run_dir)


def test_page_is_self_contained_and_has_three_views(tmp_path):
    _, page = page_for(tmp_path)
    assert not re.findall(r'(?:src|href)\s*=\s*["\']?(?:https?:)?//', page)
    assert not re.findall(r"url\((?!data:)", page)
    assert not re.findall(r"@import", page)
    for view in ("view-letter", "view-notes", "view-run"):
        assert f'id="{view}"' in page
    assert "{{" not in page


def test_headings_never_give_a_verdict(tmp_path):
    _, page = page_for(tmp_path)
    headings = re.findall(r"<h[12][^>]*>(.*?)</h[12]>", page, re.S)
    assert headings
    for h in headings:
        assert not VERDICTS.search(re.sub(r"<[^>]+>", "", h)), h
    assert "Not a verdict" in page


def test_text_from_the_work_is_never_read_as_a_placeholder(tmp_path):
    run_dir, _ = page_for(tmp_path)
    work = run_dir / "input.md"
    work.write_text(work.read_text() + "\n\nA line that says {{js}} and </script><script>alert(1)</script>.\n")
    page = viewer.render(run_dir)
    assert "{{js}}" in page and page.count("<script>") == 1
    assert "&lt;/script&gt;&lt;script&gt;alert(1)" in page


def test_quotes_are_found_across_ellipses_and_curly_quotes():
    text = "We don’t ship on Fridays. Everything else waits for review, then goes out Monday."
    spans = viewer.spans_in(text, "We don't ship ... goes out Monday")
    assert [text[a:b] for a, b in spans] == ["We don’t ship", "goes out Monday"]
    assert viewer.spans_in(text, "we ship on Fridays") is None


def test_blocks_split_digest_headings_and_items():
    work = "Page: x\nWords: 3\n\n## Page text\n# Title\n\nOne [link](http://a) here.\n- first\n- second\n"
    bl = viewer.blocks(work)
    assert [b["kind"] for b in bl] == ["digest", "heading", "para", "item", "item"]
    assert bl[2]["text"] == "One link here."


def run_with(amap, points):
    return {"map": amap, "points": points,
            "voices": [{"sid": l, "label": l, "name": s, "listener": False} for l, s in
                       (("A", "skeptic"), ("B", "realist"), ("C", "taste"), ("D", "aunt"))]}


def p(label, field, quote, point="a point"):
    return {"id": f"{label}-{field}", "label": label, "sid": label, "kind": "round1", "field": field,
            "quote": quote, "point": point}


def test_the_minority_side_is_the_one_with_fewer_seats():
    pts = [p("A", "weakness", "x"), p("B", "weakness", "x"), p("C", "strength", "x"), p("D", "delete", "x")]
    amap = {"agreed": [], "singletons": [], "questions": [], "dropped": [],
            "clashes": [{"about": "x", "sides": [{"seat": "C", "position": "keep", "ids": ["C-strength"]},
                                                 {"seat": "A", "position": "cut",
                                                  "ids": ["A-weakness", "B-weakness", "D-delete"]}]}]}
    ent = viewer.entries(run_with(amap, pts))
    assert ent["clashes"][0]["minority"] == 0
    assert [len(s["labels"]) for s in ent["clashes"][0]["sides"]] == [1, 3]
    items, _ = viewer.cluster(run_with(amap, pts), ent)
    assert items[0]["sub"] == "3 against 1"


def test_old_maps_without_ids_still_find_their_points():
    pts = [p("A", "weakness", "ships on Fridays", "Fridays are risky"), p("B", "strength", "review first"),
           p("A", "question", "the changelog", "Who reads the changelog?")]
    amap = {"singletons": [{"seat": "A", "quote": "the changelog", "point": "Changelog"}],
            "clashes": [{"about": "review", "sides": [{"seat": "B", "quote": "review first", "position": "good"},
                                                      {"seat": "A", "quote": "ships on Fridays", "position": "bad"}]}],
            "questions": ["Why Fridays?"]}
    ent = viewer.entries(run_with(amap, pts))
    assert ent["lone"][0]["ids"] == ["A-question"]
    assert ent["clashes"][0]["minority"] is None  # one seat each: evenly split
    assert ent["agreed"] == [] and ent["dropped"] == []


def test_cluster_circles_and_labels_never_overlap():
    pts = [p(l, f, "q") for l in "ABCD" for f in PARTS]
    ids = [x["id"] for x in pts]
    amap = {"agreed": [{"point": f"Agreed point number {k} about something long enough to wrap", "ids": ids[k::5]}
                       for k in range(5)],
            "clashes": [{"about": f"Clash {k} about a thing", "sides": [{"seat": "A", "position": "a", "ids": ids[:3]},
                                                                   {"seat": "B", "position": "b", "ids": ids[3:4]}]}
                        for k in range(3)],
            "singletons": [{"seat": "C", "point": f"Lone point {k}, seen by one", "ids": [ids[k]]} for k in range(6)],
            "questions": [], "dropped": []}
    items, height = viewer.cluster(run_with(amap, pts), viewer.entries(run_with(amap, pts)))
    circles = [it["c"] for it in items]
    boxes = [it["box"] for it in items]
    for i, a in enumerate(circles):
        for b in circles[i + 1:]:
            assert ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5 >= a[2] + b[2]
        for bx in boxes:
            assert not viewer._hits_circle(bx, a, 0)
        assert a[0] - a[2] >= 0 and a[0] + a[2] <= viewer.W
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            assert not viewer._overlaps(a, b, 0)
        assert a[1] + a[3] <= height


def _lum(h):
    c = [int(h[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    c = [x / 12.92 if x <= 0.03928 else ((x + 0.055) / 1.055) ** 2.4 for x in c]
    return 0.2126 * c[0] + 0.7152 * c[1] + 0.0722 * c[2]


def contrast(a, b):
    x, y = sorted([_lum(a), _lum(b)])
    return (y + 0.05) / (x + 0.05)


def test_text_colours_pass_on_every_surface():
    css = viewer.CSS
    var = dict(re.findall(r"--(ink|ink2|link|paper|warm|forest):(#[0-9A-Fa-f]{6})", css))
    mist = re.findall(r"(#[0-9A-Fa-f]{6}) \d+%", css)
    assert len(mist) == 3
    for fg in (var["ink"], var["ink2"], var["link"], "#8F4420"):
        for bg in mist + [var["paper"], var["warm"]]:
            assert contrast(fg, bg) >= 4.5, (fg, bg)
    assert contrast("#F1ECDF", var["forest"]) >= 4.5
    ghost = re.search(r"--ghost:(#[0-9A-Fa-f]{6})", css).group(1)  # the lines nobody stopped at: faded, still legible
    for bg in mist:
        assert contrast(ghost, bg) >= 3, (ghost, bg)
    assert contrast(ghost, var["ink"]) >= 3


def test_reduced_motion_turns_every_animation_off():
    animated = set(re.findall(r"\.([\w-]+)\{[^}]*animation:", viewer.CSS))
    reduced = re.search(r"prefers-reduced-motion:reduce\)\{([^}]*)\{animation:none\}", viewer.CSS).group(1)
    assert animated and animated <= set(re.findall(r"\.([\w-]+)", reduced))


def test_written_beside_the_report(tmp_path):
    run_dir, _ = page_for(tmp_path)
    out = viewer.write(run_dir)
    assert out == run_dir / "report.html" and out.read_text().startswith("<!doctype html>")
    assert json.loads((run_dir / "run.json").read_text())["status"] == "done"


def test_a_point_never_folds_into_a_clash_where_its_seat_has_no_side():
    work = "Drafts only; you send. Everything else is automatic."
    pts = [p("A", "weakness", "Drafts only; you send"), p("B", "delete", "Drafts only; you send"),
           p("C", "strength", "Drafts only; you send"), p("D", "double-down", "Drafts only; you send.")]
    amap = {"agreed": [{"point": "The drafts line weakens it", "ids": ["A-weakness", "B-delete"]}],
            "clashes": [{"about": "the drafts line", "sides": [
                {"seat": "A", "position": "cut it", "ids": ["A-weakness"]},
                {"seat": "C", "position": "keep it", "ids": ["C-strength"]}]}],
            "singletons": [{"seat": "D", "point": "It is a trust signal", "ids": ["D-double-down"]},
                           {"seat": "C", "point": "Something else", "ids": ["C-question"]}],
            "questions": [], "dropped": []}
    run = {**run_with(amap, pts), "work": work}
    ent = viewer.entries(run)
    # B and D are on neither side of the drafts clash, so folding their points into it would lose them. A's
    # point stays in the clash only, which leaves B's half of the agreement as B's own point.
    assert ent["agreed"] == [] and ent["merged"] == 0
    assert [(s["seat"], s["text"]) for s in ent["lone"]] == [
        ("D", "It is a trust signal"), ("C", "Something else"), ("B", "The drafts line weakens it")]
    shown = [i for s in ent["clashes"][0]["sides"] for i in s["ids"]] + [i for s in ent["lone"] for i in s["ids"]]
    assert sorted(shown) == sorted(set(shown))


def test_a_point_whose_seat_is_on_a_side_folds_into_the_clash():
    work = "Drafts only; you send. Everything else is automatic."
    pts = [p("A", "weakness", "Drafts only; you send"), p("C", "strength", "Drafts only; you send"),
           p("C", "trust", "Drafts only; you send.")]
    amap = {"agreed": [], "clashes": [{"about": "the drafts line", "sides": [
                {"seat": "A", "position": "cut it", "ids": ["A-weakness"]},
                {"seat": "C", "position": "keep it", "ids": ["C-strength"]}]}],
            "singletons": [{"seat": "C", "point": "It is a trust signal", "ids": ["C-trust"]}],
            "questions": [], "dropped": []}
    ent = viewer.entries({**run_with(amap, pts), "work": work})
    assert ent["lone"] == [] and ent["merged"] == 1
    assert ent["clashes"][0]["sides"][1]["ids"] == ["C-strength", "C-trust"]


def test_quotes_from_other_seats_never_merge_entries():
    pts = [p("A", "weakness", "x"), p("B", "delete", "y")]
    for q in pts:
        q["quote"] = "Pick one and kill the rest of them"  # a cross note quoting a seat, not the work
    amap = {"agreed": [{"point": "one", "ids": ["A-weakness"]}, {"point": "two", "ids": ["B-delete"]}],
            "clashes": [], "singletons": [], "questions": [], "dropped": []}
    ent = viewer.entries({**run_with(amap, pts), "work": "A page about something else entirely."})
    assert len(ent["agreed"]) == 2 and ent["merged"] == 0


def notes_for(points, work, amap=None):
    amap = amap or {"agreed": [], "clashes": [], "singletons": [], "questions": [], "dropped": []}
    run = {**run_with(amap, points), "work": work}
    bl = viewer.blocks(work)
    where = viewer.locate(points, bl)
    return viewer.notes_html(run, viewer.entries(run), bl, where)


def test_notes_on_the_same_words_share_a_bubble_and_a_passage_shows_three():
    work = "## Text\nThe headline claims three systems. The footer is long. The logo is green. The font is small. The date is old."
    quotes = ["The headline claims three systems", "headline claims three systems", "The footer is long",
              "The logo is green", "The font is small", "The date is old"]
    pts = [p(l, f, q) for (l, f), q in zip([("A", "weakness"), ("B", "weakness"), ("C", "delete"),
                                             ("D", "delete"), ("A", "question"), ("B", "question")], quotes)]
    _, notes = notes_for(pts, work)
    shown, _, hidden = notes.partition('<div class="morenotes" hidden>')
    assert shown.count('class="bubble') == 3 and hidden.count('class="bubble') == 2
    assert 'data-voices="A B"' in shown and "Two more on this line" in notes


def test_the_digest_preamble_is_a_line_under_the_title_not_the_work():
    work = "Page: https://example.com\nHeadings:\nh1 Ada Lovelace adalovelace\n\n## Page text\n# Ada Lovelace adalovelace\n\nHello."
    pts = [p("A", "weakness", "https://example.com")]
    saw, notes = notes_for(pts, work)
    assert saw.startswith('<details class="saw"') and "What the council saw" in saw and "1 note on it" in saw
    assert "Page:" not in notes and "example.com" in saw
    assert "h1 Ada Lovelace" in saw and "adalovelace" not in saw + notes


def test_an_even_split_has_no_warm_half():
    pts = [p("A", "weakness", "x"), p("B", "weakness", "x"), p("C", "strength", "x"), p("D", "delete", "x")]
    amap = {"agreed": [], "singletons": [], "questions": [], "dropped": [],
            "clashes": [{"about": "the drafts line", "sides": [
                {"seat": "A", "position": "cut", "ids": ["A-weakness", "B-weakness"]},
                {"seat": "C", "position": "keep", "ids": ["C-strength", "D-delete"]}]}]}
    run = run_with(amap, pts)
    ent = viewer.entries(run)
    assert ent["clashes"][0]["minority"] is None
    items, height = viewer.cluster(run, ent)
    assert items[0]["sub"] == "evenly split"
    html = viewer.cluster_html(items, height)
    assert "warm" not in html and "evenly split" in html


def test_the_cluster_layout_is_the_same_every_build():
    pts = [p(l, f, "q") for l in "ABCD" for f in PARTS]
    ids = [x["id"] for x in pts]
    amap = {"agreed": [{"point": f"Agreed {k}", "ids": ids[4 + k::3]} for k in range(3)],
            "clashes": [{"about": "A clash", "sides": [{"seat": "A", "position": "a", "ids": ids[:3]},
                                                     {"seat": "B", "position": "b", "ids": ids[3:4]}]}],
            "singletons": [{"seat": "C", "point": f"Lone {k}", "ids": []} for k in range(3)],
            "questions": [], "dropped": []}
    first = viewer.cluster(run_with(amap, pts), viewer.entries(run_with(amap, pts)))
    again = viewer.cluster(run_with(amap, pts), viewer.entries(run_with(amap, pts)))
    assert [(it["c"], it["box"]) for it in first[0]] == [(it["c"], it["box"]) for it in again[0]]
    xs = {k: [it["c"][0] for it in first[0] if it["kind"] == k] for k in ("agreed", "clash", "lone")}
    assert max(xs["agreed"]) < min(xs["clash"]) and max(xs["clash"]) < min(xs["lone"])


def test_review_again_copies_a_command_with_no_local_paths(tmp_path):
    import html
    import shlex
    run_dir, _ = page_for(tmp_path)
    meta = json.loads((run_dir / "run.json").read_text())
    meta["source"] = "/Users/someone/my plan.md"
    (run_dir / "run.json").write_text(json.dumps(meta))
    cmd = html.unescape(re.search(r'data-cmd="([^"]*)"', viewer.render(run_dir)).group(1))
    assert shlex.split(cmd) == ["uv", "run", "council", "review", "--like", meta["id"]] and "someone" not in cmd


def test_the_council_is_counted_the_same_way_in_every_view(tmp_path):
    vs = [{"listener": False}] * 11 + [{"listener": True}] * 3
    assert viewer.council(vs) == "fourteen voices: eleven seats, three listeners"
    assert viewer.council(vs[:2] + vs[-1:], cap=True) == "Three voices: two seats, one listener"
    run_dir, page = page_for(tmp_path)
    said = viewer.council(viewer.load(run_dir)["voices"])
    letter, notes, run = (re.search(rf'id="view-{v}".*?</section>', page, re.S).group(0) for v in ("letter", "notes", "run"))
    for view in (letter, notes, run):
        assert said.lower() in view.lower()
    assert not re.search(r"\b\w+ seats and \w+ listeners|\w+ voices, \d{4}-", page)


def test_map_labels_are_whole_or_end_at_a_phrase():
    text = ("The description of the project contains ambiguous phrasing regarding methodology and testing "
            "that creates confusion about the project's validity.")
    label = viewer.short(text)
    assert label == "The description of the project contains ambiguous phrasing regarding methodology and testing…"
    assert viewer.short("The strategic value of the 'browser engine' project.") == "The strategic value of the 'browser engine' project"
    assert viewer.short("The agent lacks a security layer to detect malicious input streams, creating a risk where "
                        "it could execute harmful commands.") == "The agent lacks a security layer to detect malicious input streams…"
    for t in (text, "x" * 30 + " " + "word " * 40):
        cut = viewer.short(t).rstrip("…")
        assert t.startswith(cut) and t[len(cut)] in " ,;:"


def test_answer_parts_are_named_in_sentence_case(tmp_path):
    assert [viewer.part_name(f) for f in PARTS] == ["Strength", "Weakness", "Delete", "Question", "Double down", "Missing"]
    _, page = page_for(tmp_path)
    names = re.findall(r'<span class="pn">([^<]*)</span>', page)
    assert names and all(n[0].isupper() and not n.isupper() for n in names)


def test_the_voice_filter_names_every_voice_in_plain_text(tmp_path):
    run_dir, page = page_for(tmp_path)
    picks = re.findall(r'<button type="button" class="pick" data-sid="([^"]+)" aria-pressed="false">([^<]+)</button>', page)
    assert [(v["sid"], v["name"]) for v in viewer.load(run_dir)["voices"]] == [(s, html.unescape(n)) for s, n in picks]
    assert 'class="everyone" aria-pressed="true"' in page and "focusname" not in page


def test_a_still_page_has_no_blinking_bar_and_no_filler_lines(tmp_path):
    _, page = page_for(tmp_path)
    assert "caret" not in page and "blink" not in page
    assert "No one stopped here" not in page


def test_more_in_a_note_opens_like_a_disclosure_under_its_control():
    work = "## Text\nThe headline claims three systems."
    pts = [p("A", "weakness", "The headline claims three systems"), p("B", "weakness", "headline claims three systems")]
    _, notes = notes_for(pts, work)
    first, button, rest = re.search(r'(<div class="entry".*?</div>)(<button[^>]*class="expand"[^>]*>[^<]*</button>)'
                                    r'(<div class="entry"[^>]* hidden>)', notes).groups()
    assert 'aria-expanded="false"' in button and "One more on these words" in button
    assert ".expand[aria-expanded=true]::before" in viewer.CSS and "Show less" not in viewer.JS


def test_the_minority_half_is_tinted_with_the_split_marks_rust():
    pts = [p("A", "weakness", "x"), p("B", "weakness", "x"), p("C", "strength", "x")]
    amap = {"agreed": [], "singletons": [], "questions": [], "dropped": [],
            "clashes": [{"about": "x", "sides": [{"seat": "A", "position": "cut", "ids": ["A-weakness", "B-weakness"]},
                                                 {"seat": "C", "position": "keep", "ids": ["C-strength"]}]}]}
    run = run_with(amap, pts)
    html_ = viewer.cluster_html(*viewer.cluster(run, viewer.entries(run)))
    assert html_.count('class="half warm"') == 1
    rust = re.search(r"--rust:(#[0-9A-Fa-f]{6})", viewer.CSS).group(1)
    assert rust in viewer.SPLIT_MARK


def test_a_label_never_stops_inside_parentheses_or_mid_link():
    label = viewer.short("The agent (which, notably, runs code) lacks a layer " + "word " * 25)
    assert label.count("(") <= label.count(")")
    url = "https://example.org/" + "a" * 120
    assert viewer.short(url + " and more words after it") == url + "…"
    assert viewer.short(url) == url


def test_the_label_estimate_wraps_long_words_as_the_browser_does():
    text = "Interoperability, maintainability, responsibilities, misrepresentation and accountability matter here"
    w, h = viewer._label_box(text, 196)
    assert h >= 14 + 6 * 21 + 21, "six lines at this width, not the five a character count gives"


def test_a_council_without_listeners_says_so():
    assert viewer.council([{"listener": False}] * 11) == "eleven voices: eleven seats, no listeners"


def test_the_letter_says_first_what_the_council_did_not_read():
    from council.report import read_note
    assert read_note({"input": {"cut": False, "tokens": 900, "original_tokens": 900}}) == ""
    assert read_note({"input": {"cut": True, "cut_pct": 71, "tokens": 6000, "original_tokens": 20000}}) == \
        "About 71% of the work was cut to fit and not reviewed."
    # Runs from before cut_pct was saved fall back to token counts.
    assert read_note({"input": {"cut": True, "tokens": 6000, "original_tokens": 20000}}).startswith("About 70%")
    assert read_note({"input": {"cut": False, "left_out": 1}}) == "1 file didn't fit and wasn't reviewed."
    assert read_note({"input": {"left_out": 2, "partial": True}}) == \
        "2 files didn't fit and weren't reviewed, and one was read only in part."
    assert read_note({"input": {"partial": True}}) == "One file was read only in part."


def test_a_cut_run_says_so_at_the_top_of_both_reports(tmp_path):
    run_dir, _ = page_for(tmp_path)
    meta = json.loads((run_dir / "run.json").read_text())
    meta["input"].update(cut=True, cut_pct=75, tokens=3000, original_tokens=12000, left_out=4)
    (run_dir / "run.json").write_text(json.dumps(meta))
    page = viewer.render(run_dir)
    letter = page[page.index('id="view-letter"'):page.index('id="view-notes"')]
    assert "About 75% of the work was cut" in letter and "4 files didn&#x27;t fit" in letter
    from council import report
    assert "About 75% of the work was cut" in report.render(run_dir).split("## ", 1)[0]


def test_page_carries_the_site_favicon_inline(tmp_path):
    import base64
    from pathlib import Path

    _, page = page_for(tmp_path)
    m = re.search(r'<link rel="icon" type="image/svg\+xml" href="data:image/svg\+xml;base64,([A-Za-z0-9+/=]+)">', page)
    assert m, "no inline favicon in the report's head"
    assert m.start() < page.index("</head>")
    site = Path(__file__).resolve().parents[1] / "docs" / "favicon.svg"
    assert base64.b64decode(m.group(1)) == site.read_bytes()


def test_the_advocates_double_down_is_on_the_page(tmp_path):
    _, page = page_for(tmp_path)
    assert "Double down." in re.findall(r'<span class="pn">([^<]*)</span>', page)
