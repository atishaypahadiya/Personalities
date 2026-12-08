import asyncio
from pathlib import Path

import httpx
import pytest

from council.digest import (DIGEST_VERSION, DigestError, claims, folder_input, page_digest, parse_page,
                            text_digest, url_input)
from council.inputs import InputError, load

PAGES = Path(__file__).parent / "pages"


async def count(text: str) -> int:
    return len(text) // 4


def serve(pages: dict[str, tuple[int, str, str]]) -> httpx.MockTransport:
    """path -> (status, content type, body)"""
    def handler(request: httpx.Request) -> httpx.Response:
        status, kind, body = pages.get(request.url.path, (404, "text/plain", "not found"))
        return httpx.Response(status, headers={"content-type": kind}, text=body)
    return httpx.MockTransport(handler)


def test_portfolio_page_structure():
    p = parse_page("https://rowan.example/", (PAGES / "portfolio.html").read_text())
    assert p.title == "Rowan Hale — Design Engineer"
    assert p.description == "" and p.lang == "en" and not p.viewport
    assert p.headings[0] == (1, "Crafting delightful digital experiences that matter")
    assert (3, "Tidepool") in p.headings
    assert (p.images, p.images_alt, p.images_empty_alt) == (4, 1, 1)
    # Counted inside <main> only: the header navigation is furniture. mailto doesn't count.
    assert p.links_here == 2 and p.links_away == 3
    assert "site header and footer" in p.furniture and "navigation" in p.furniture
    assert "4,000 weekly users" in p.text and "window.dataLayer" not in p.text
    assert not p.scripted


def test_url_digest_says_what_it_is_and_what_it_misses():
    t = serve({"/": (200, "text/html; charset=utf-8", (PAGES / "portfolio.html").read_text())})
    title, source, text, _ = asyncio.run(url_input("https://rowan.example/", t))
    assert title == "Rowan Hale — Design Engineer" and source == "https://rowan.example/"
    assert "Images: 4 (1 with alt text, 1 with empty alt, 2 without any alt)" in text
    assert "Mobile viewport tag: no" in text and "Description: (none)" in text
    assert "text only" in text and "## Page text" in text


def test_javascript_page_is_flagged():
    t = serve({"/": (200, "text/html", (PAGES / "spa.html").read_text())})
    _, _, text, _ = asyncio.run(url_input("https://wander.example/", t))
    assert "builds its content with JavaScript" in text


@pytest.mark.parametrize("pages, match", [
    ({"/": (500, "text/html", "oops")}, "HTTP 500"),
    ({"/": (200, "application/pdf", "%PDF")}, "not a web page"),
    ({"/": (200, "text/html", "   ")}, "empty page"),
    ({}, "HTTP 404"),
])
def test_fetch_failures_are_plain(pages, match):
    with pytest.raises(DigestError, match=match):
        asyncio.run(url_input("https://x.example/", serve(pages)))


def test_load_turns_digest_errors_into_input_errors():
    with pytest.raises(InputError, match="HTTP 404"):
        asyncio.run(load("https://x.example/", 6000, count, transport=serve({})))


def make_project(root: Path) -> None:
    (root / "src" / "app").mkdir(parents=True)
    (root / "README.md").write_text("# Tool\n\nDoes one thing.\n")
    (root / "pyproject.toml").write_text("[project]\nname = 'tool'\n")
    (root / "src" / "app" / "main.py").write_text("def main():\n    print('hi')\n")
    (root / "src" / "app" / "util.py").write_text("X = 1\n" * 50)
    (root / "tests").mkdir()
    (root / "tests" / "test_main.py").write_text("def test(): pass\n")
    (root / ".gitignore").write_text("ignored/\n*.log\n")
    (root / "ignored").mkdir()
    (root / "ignored" / "x.py").write_text("secret = 1\n")
    (root / "debug.log").write_text("log\n")
    (root / ".env").write_text("API_KEY=do-not-read\n")
    (root / "deploy.pem").write_text("-----BEGIN PRIVATE KEY-----\n")
    (root / "uv.lock").write_text("lock\n")
    (root / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n\0\0")
    (root / "node_modules" / "a").mkdir(parents=True)
    (root / "node_modules" / "a" / "index.js").write_text("x\n")
    (root / "src" / "app" / "big.py").write_text("y = 2\n" * 3000)


def test_folder_digest_reads_the_right_files(tmp_path):
    make_project(tmp_path)
    title, source, text, room = asyncio.run(folder_input(tmp_path, 6000, count))
    assert title == tmp_path.name and source == str(tmp_path.resolve())
    # Everything here fits; files skipped on purpose (secrets, ignored, lockfiles, binaries) aren't counted.
    assert room == {"left_out": 0, "partial": False}
    assert "do-not-read" not in text and "BEGIN PRIVATE KEY" not in text and "secret = 1" not in text
    assert "possible secrets, not opened (2): .env, deploy.pem" in text
    assert "ignored by .gitignore (2): ignored/, debug.log" in text
    assert "lockfiles (1): uv.lock" in text and "binary files (1): logo.png" in text
    assert "node_modules/" in text and "index.js" not in text
    # README first, then the manifest and entry point, tests last.
    order = [text.index(f"## {p}") for p in ("README.md", "pyproject.toml", "src/app/main.py", "tests/test_main.py")]
    assert order == sorted(order)


def test_folder_digest_uses_git_ignores_when_it_is_a_repo(tmp_path):
    import subprocess
    make_project(tmp_path)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / ".git" / "info" / "exclude").write_text("NOTES.md\n")
    (tmp_path / "NOTES.md").write_text("private notes\n")
    _, _, text, _ = asyncio.run(folder_input(tmp_path, 6000, count))
    assert "private notes" not in text and "NOTES.md" in text.split("## Tree")[0]
    assert "ignored by .gitignore (3): ignored/, NOTES.md, debug.log" in text
    assert "do-not-read" not in text and "## src/app/main.py" in text


def test_folder_digest_fits_the_budget_and_lists_what_it_dropped(tmp_path):
    make_project(tmp_path)
    for i in range(20):
        (tmp_path / "src" / "app" / f"mod{i:02}.py").write_text(f"# module {i}\n" + "z = 3\n" * 400)
    _, _, text, _ = asyncio.run(folder_input(tmp_path, 3000, count))
    assert len(text) // 4 <= 3000
    assert "didn't fit in the budget" in text
    assert "(first " in text and " lines)" in text  # one file shown in part
    head = text[: text.index("## Tree")]
    assert "Left out, so not reviewed:" in head, "the left-out list must come before any file"


def test_empty_folder_is_an_error(tmp_path):
    (tmp_path / "a.png").write_bytes(b"\0\0")
    with pytest.raises(DigestError, match="no readable text files"):
        asyncio.run(folder_input(tmp_path, 6000, count))


def test_a_reviewed_repo_cannot_make_git_run_its_commands(tmp_path):
    import subprocess
    make_project(tmp_path)
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    marker = tmp_path.parent / f"{tmp_path.name}-pwned"
    hook = tmp_path / "fsmon.sh"
    hook.write_text(f"#!/bin/sh\ntouch {marker}\n")
    hook.chmod(0o755)
    subprocess.run(["git", "-C", str(tmp_path), "config", "core.fsmonitor", str(hook)], check=True)
    _, _, text, _ = asyncio.run(folder_input(tmp_path, 6000, count))
    assert not marker.exists(), "git ran the repo's fsmonitor command"
    assert "## src/app/main.py" in text


def test_platform_furniture_is_left_out_and_the_owner_content_kept():
    p = parse_page("https://github.com/sample", (PAGES / "profile.html").read_text())
    text = p.text + "\n" + "\n".join(t for _, t in p.headings)
    for chrome in ("Navigation Menu", "Product", "cookies", "Follow", "followers", "UTC", "Achievements",
                   "Pull Shark", "Highlights", "Pro", "Block or report", "Loading", "Public", "Uh oh",
                   "error while loading", "Footer", "Terms"):
        assert chrome not in text, chrome
    for owned in ("Sam Ple", "Maps and small tools for libraries.", "Leeds, UK", "sample.example",
                  "finds any book in a branch library", "Offline shelf finder", "Floor plans as data."):
        assert owned in p.text, owned
    assert p.text.count("Python") == 2, "repeated lines that aren't adjacent are kept"
    assert [t for _, t in p.headings] == ["Sam Ple", "Pinned"]  # the h1 says the name twice
    assert "GitHub interface panels" in p.furniture and "cookie and promo banners" in p.furniture
    assert "Left out as page furniture" in page_digest(p)


def test_site_rules_only_apply_to_their_site():
    p = parse_page("https://elsewhere.example/sample", (PAGES / "profile.html").read_text())
    assert "Achievements" in p.text and "GitHub interface panels" not in p.furniture
    assert "Uh oh" not in p.text and "Navigation Menu" not in p.text  # general rules still apply


def test_a_saved_html_file_is_digested_like_a_page(tmp_path):
    src = tmp_path / "index.html"
    src.write_text((Path(__file__).parent / "fixtures" / "eval" / "portfolio" / "flawed.html").read_text())
    w = asyncio.run(load(str(src), 6000, count, about="a portfolio"))
    assert w.digest == {"kind": "page", "version": DIGEST_VERSION["page"]}
    assert w.text.startswith("Page: file:///index.html") and str(tmp_path) not in w.text
    assert "Links that go nowhere: 1 ('Case study' -> '#')" in w.text
    md = tmp_path / "notes.md"
    md.write_text("# Notes\n\nPlain text.")
    assert asyncio.run(load(str(md), 6000, count)).digest == {"kind": "text", "version": DIGEST_VERSION["text"]}


def test_links_that_go_nowhere_are_listed():
    html = ("<html><body><main><p>" + "words " * 60 + "</p><a href='#'>Demo</a> <a>Docs</a> "
            "<a href='javascript:void(0)'>Buy</a> <a href='http://localhost:3000'>Live</a> "
            "<a href='https://real.example/page'>Real</a> <a href='#contact'>Contact</a></main></body></html>")
    p = parse_page("https://site.example/", html)
    assert p.dead_links == [("Demo", "#"), ("Docs", "(no target)"), ("Buy", "javascript:void(0)"),
                            ("Live", "http://localhost:3000")]


def test_claims_lists_numbers_dates_times_and_days_in_order():
    text = ("# Hours\n\nOpen every day.\n\nHours: Wednesday to Sunday, 7am to 2pm.\n\n"
            "- Six years leading design, and ten before that.\n1. Weeks 1-2: build it.\n\n"
            "```\ntidyrss --threshold 0.85 feed.xml\n```\n[Docs](https://x.example/v2/docs)")
    assert [c for c, _ in claims(text)] == ["every day", "Wednesday to Sunday", "7am to 2pm", "Six years",
                                            "ten", "1-2"]
    ctx = dict(claims(text))
    assert ctx["Wednesday to Sunday"] == "Hours: Wednesday to Sunday, 7am to 2pm."


def test_text_digest_lists_dead_markdown_links_and_claims():
    md = "# Plan\n\nIt takes 8 weeks.\n\nMockups: [Figma](TODO). Docs: [docs](http://localhost:8000). [Real](https://a.example/x)"
    d = text_digest(md)
    assert d.startswith("Links that go nowhere: 2 ('Figma' -> 'TODO', 'docs' -> 'http://localhost:8000')")
    assert '- weeks: 8 weeks ("It takes 8 weeks.")' in d
    assert d.endswith("## Text\n\n" + md)
    assert text_digest("Just words, nothing counted here.") == "Just words, nothing counted here."


def test_claims_about_the_same_thing_share_a_line():
    text = ("Rye and Rise, open every day. For the last six years I've baked here.\n"
            "Hours: Wednesday to Sunday, 7am to 2pm. Ten years of baking. Sourdough, £4.50.\n"
            "Week 3: launch. 40% of loaves sell by noon, 3,200 loaves a year.")
    lines = digest_claims_lines(text)
    assert lines[0].startswith("- days of the week: every day (") and "Wednesday to Sunday (" in lines[0]
    assert lines[1].startswith("- years: six years (") and "Ten years (" in lines[1]
    assert [l.split(":")[0] for l in lines[2:]] == ["- times of day", "- money", "- weeks", "- percent", "- loaves"]


def digest_claims_lines(text):
    from council.digest import claims_block
    return claims_block(text, "text")[1:]


def test_a_heading_that_says_the_name_twice_says_it_once():
    from council.digest import drop_repeat
    assert drop_repeat("Atishay Pahadiya atishaypahadiya") == "Atishay Pahadiya"
    assert drop_repeat("Ada Lovelace ada-lovelace") == "Ada Lovelace"
    assert drop_repeat("Linus linus") == "Linus"
    for keep in ("Pinned", "New New York", "Repositories 12", "Bora Bora", "Walla Walla", "New York New York",
                 "Duran Duran tour dates"):
        assert drop_repeat(keep) == keep
