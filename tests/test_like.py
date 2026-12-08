import json

import pytest

from council import cli
from council.llm import Server

from .fake_server import FakeServer


def serve(tmp_path, monkeypatch):
    fake = FakeServer(slots=4)
    runs = tmp_path / "runs"
    runs.mkdir()
    monkeypatch.setattr(cli, "RUNS", runs)
    monkeypatch.setattr(cli, "Server", lambda url: Server(url, transport=fake.transport()))
    return fake, runs


def runs_in(runs):
    return sorted(d for d in runs.iterdir() if (d / "run.json").exists())


def test_a_like_rerun_reads_the_new_version_with_the_same_council(tmp_path, monkeypatch):
    fake, runs = serve(tmp_path, monkeypatch)
    work = tmp_path / "plan.md"
    work.write_text("# Plan\n\nShip the tool on Friday.\n")
    assert cli.main(["review", str(work), "--about", "a build plan, for me", "--budget", "3000"]) == 0
    first = runs_in(runs)[0]
    before = json.loads((first / "run.json").read_text())

    work.write_text("# Plan\n\nShip the tool on Monday, after a test run.\n")
    asked = len(fake.requests)
    assert cli.main(["review", "--like", first.name]) == 0
    second = next(d for d in runs_in(runs) if d != first)
    after = json.loads((second / "run.json").read_text())
    assert "Monday" in (second / "input.md").read_text()
    assert after["like"] == before["id"] and after["seed"] == before["seed"]
    assert after["about"] == before["about"] and after["input"]["budget"] == 3000
    assert [s["id"] for s in after["seats"]] == [s["id"] for s in before["seats"]]
    assert after["bench"]["ids"] == before["bench"]["ids"]
    # Nothing is asked to pick seats or a bench: they are the earlier run's.
    chats = [b for p, b in fake.requests[asked:] if p == "/v1/chat/completions"]
    assert not any("voices" in json.dumps(b.get("response_format", {})) for b in chats)


@pytest.mark.parametrize("extra", [["--seats", "skeptic"], ["--recruit"], ["--bench", "none"], ["--resume", "x"]])
def test_like_refuses_flags_that_would_change_the_council(tmp_path, monkeypatch, extra):
    _, runs = serve(tmp_path, monkeypatch)
    (runs / "r1").mkdir()
    (runs / "r1" / "run.json").write_text(json.dumps({"id": "r1", "source": "/x.md", "about": "a", "seats": []}))
    with pytest.raises(SystemExit):
        cli.main(["review", "--like", "r1", *extra])


def test_pasted_text_needs_the_new_version_given(tmp_path, monkeypatch, capsys):
    _, runs = serve(tmp_path, monkeypatch)
    (runs / "r1").mkdir()
    (runs / "r1" / "run.json").write_text(json.dumps({"id": "r1", "source": "text", "about": "a", "seats": []}))
    with pytest.raises(SystemExit):
        cli.main(["review", "--like", "r1"])
    assert "give the new version" in capsys.readouterr().err


def test_the_printed_id_finds_its_run_when_a_same_second_rerun_exists(tmp_path, monkeypatch):
    _, runs = serve(tmp_path, monkeypatch)
    for name in ("2026-12-08-101500-plan", "2026-12-08-101500-plan-2"):
        (runs / name).mkdir()
        (runs / name / "run.json").write_text("{}")
    assert cli.find_run("2026-12-08-101500-plan") == runs / "2026-12-08-101500-plan"


@pytest.mark.parametrize("source,argv", [
    ("question", ["--decide", "A or B?"]), ("question", ["x.md"]), ("decision", ["--ask", "Why?"]),
    ("/x.md", ["--ask", "Why?"])])
def test_like_keeps_a_question_a_question_and_a_work_a_work(tmp_path, monkeypatch, source, argv):
    _, runs = serve(tmp_path, monkeypatch)
    (runs / "r1").mkdir()
    (runs / "r1" / "run.json").write_text(json.dumps({"id": "r1", "source": source, "about": "a", "seats": []}))
    with pytest.raises(SystemExit):
        cli.main(["review", "--like", "r1", *argv])


def test_a_readme_is_named_for_its_repo_not_called_readme(tmp_path):
    from council.inputs import file_title
    repo = tmp_path / "neptune-fork"
    (repo / ".git").mkdir(parents=True)
    (repo / "docs").mkdir()
    for f in (repo / "README.md", repo / "docs" / "readme.txt", tmp_path / "loose" / "README.md"):
        f.parent.mkdir(exist_ok=True)
        f.write_text("# x")
    assert file_title(repo / "README.md") == "neptune-fork"
    assert file_title(repo / "docs" / "readme.txt") == "neptune-fork"
    assert file_title(tmp_path / "loose" / "README.md") == "loose"
    assert file_title(repo / "docs" / "readme.txt".replace("readme", "plan")) == "plan.txt"


def test_eval_keeps_a_staged_readme_named_as_staged():
    import inspect

    from council import eval as ev
    src = inspect.getsource(ev)
    assert "kept = src.name if file_title(src) != src.name else None" in src
    assert "title=kept" in src
