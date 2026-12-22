import json
import re
import shutil

import pytest

from council import cli

from .test_like import runs_in, serve

ARGS = ["--about", "a build plan, for me", "--budget", "3000"]


def review(tmp_path, monkeypatch, *extra):
    fake, runs = serve(tmp_path, monkeypatch)
    work = tmp_path / "plan.md"
    work.write_text("# Plan\n\nShip the tool on Friday.\n")
    assert cli.main(["review", str(work), *ARGS, *extra]) == 0
    run = runs_in(runs)[-1]
    return fake, runs, run, json.loads((run / "run.json").read_text())


def standing(meta):
    return [s for s in meta["seats"] if s.get("kind", "seat") != "bench"]


def test_a_new_review_answers_in_open_lists_and_skips_cross_review(tmp_path, monkeypatch):
    _, _, run, meta = review(tmp_path, monkeypatch)
    assert all(s["shape"] == "open8" for s in standing(meta))
    assert meta["cross_review"] is False
    assert not (run / "cross").exists() and (run / "report.md").exists()


def test_listeners_keep_their_own_parts(tmp_path, monkeypatch):
    from council.cards import load_cards
    voice = next(c for c in load_cards() if c.kind == "bench")
    _, _, _, meta = review(tmp_path, monkeypatch, "--bench", voice.id)
    shapes = {s["id"]: s["shape"] for s in meta["seats"]}
    assert shapes.pop(voice.id) == voice.shape != "open8"
    assert set(shapes.values()) == {"open8"}


def test_four_parts_keeps_the_old_council(tmp_path, monkeypatch):
    _, _, run, meta = review(tmp_path, monkeypatch, "--four-parts")
    assert not any(s["shape"].startswith("open") for s in meta["seats"])
    assert "cross_review" not in meta and (run / "cross").is_dir()


def test_resuming_an_open_run_keeps_its_shape_and_stays_without_cross_review(tmp_path, monkeypatch):
    _, _, run, _ = review(tmp_path, monkeypatch)
    assert cli.main(["review", "--resume", str(run)]) == 0
    meta = json.loads((run / "run.json").read_text())
    assert all(s["shape"] == "open8" for s in standing(meta)) and meta["cross_review"] is False
    assert not (run / "cross").exists()


def test_resuming_a_four_parts_run_still_crosses(tmp_path, monkeypatch):
    _, _, run, _ = review(tmp_path, monkeypatch, "--four-parts")
    shutil.rmtree(run / "cross")
    assert cli.main(["review", "--resume", str(run)]) == 0
    meta = json.loads((run / "run.json").read_text())
    assert not any(s["shape"].startswith("open") for s in meta["seats"]) and "cross_review" not in meta
    assert (run / "cross").is_dir()


def test_runs_from_before_shapes_were_recorded_still_resume_and_rerun(tmp_path, monkeypatch):
    _, runs, run, meta = review(tmp_path, monkeypatch, "--four-parts")
    for s in meta["seats"]:
        del s["shape"]
    (run / "run.json").write_text(json.dumps(meta))
    assert cli.main(["review", "--resume", str(run)]) == 0
    assert cli.main(["review", "--like", run.name]) == 0


def test_four_parts_is_refused_on_resume(tmp_path, monkeypatch):
    _, _, run, _ = review(tmp_path, monkeypatch)
    with pytest.raises(SystemExit):
        cli.main(["review", "--resume", str(run), "--four-parts"])


def test_like_follows_the_earlier_runs_shape(tmp_path, monkeypatch):
    for extra, shape in (([], "open8"), (["--four-parts"], "critic")):
        (tmp_path / shape).mkdir()
        _, runs, first, _ = review(tmp_path / shape, monkeypatch, *extra)
        assert cli.main(["review", "--like", first.name]) == 0
        second = next(d for d in runs_in(runs) if d != first)
        meta = json.loads((second / "run.json").read_text())
        assert all(s["shape"].startswith("open") for s in standing(meta)) is (shape == "open8")
        assert meta.get("cross_review", True) is (shape == "critic")


def test_since_compares_an_open_run_with_a_four_parts_one(tmp_path, monkeypatch):
    _, runs, old, _ = review(tmp_path, monkeypatch, "--four-parts")
    work = tmp_path / "plan.md"
    assert cli.main(["review", str(work), *ARGS, "--since", old.name]) == 0
    new = next(d for d in runs_in(runs) if d != old)
    assert "Couldn't compare" not in (new / "report.md").read_text()
    assert json.loads((new / "run.json").read_text())["since"] == old.name


def test_eval_defaults_do_not_change(tmp_path, monkeypatch):
    _, runs = serve(tmp_path, monkeypatch)
    monkeypatch.setattr(cli, "ROOT", tmp_path)
    assert cli.main(["eval", "--plan-only", "--seeds", "101"]) == 0
    plan = json.loads(next(runs.glob("eval-*")).joinpath("eval.json").read_text())
    assert not {"findings", "cross_cap", "no_map"} & plan.keys()


def test_sweep_runs_eleven_plain_calls_of_nine_with_no_facts_check_bench_or_cross_review(tmp_path, monkeypatch):
    from council.cards import council, load_cards
    lines = []
    monkeypatch.setattr(cli.Progress, "say", lambda self, text: lines.append(text))
    fake, _, run, meta = review(tmp_path, monkeypatch, "--sweep")
    said = "\n".join(lines)
    assert "Reviewer" not in said and "council   11 calls" in said
    assert re.search(r"^round1 +\d+/11 +call ", said, re.M)
    personas, chair = council(load_cards())
    assert [s["id"] for s in meta["seats"]] == [f"plain-{k}" for k in range(1, 12)]
    assert {s["shape"] for s in meta["seats"]} == {"plain9"}
    assert [s["temperature"] for s in meta["seats"]] == [c.temperature for c in personas]
    assert meta["chairman"]["id"] == chair.id and meta["mode"] == "sweep" and "chat_panel" not in meta
    assert meta["leads"]["on"] is False and meta["cross_review"] is False and meta["bench"]["ids"] == []
    assert not (run / "cross").exists() and (run / "report.md").exists()
    md = (run / "report.md").read_text()
    assert "Reviewer" not in md and "## Raised by several" in md and "Call " not in md
    assert "Reviewer" not in (run / "report.html").read_text() and "Call " not in (run / "report.html").read_text()
    # No bench is asked for: every call is a seat's round one or the chairman.
    assert not any("voices" in json.dumps(b.get("response_format", {})) for b in fake.chats())


def test_a_resumed_sweep_stays_a_sweep(tmp_path, monkeypatch):
    _, _, run, before = review(tmp_path, monkeypatch, "--sweep")
    (run / "angle-map.json").unlink()
    for f in list((run / "round1").iterdir())[:3]:
        f.unlink()
    assert cli.main(["review", "--resume", str(run)]) == 0
    after = json.loads((run / "run.json").read_text())
    assert [s["id"] for s in after["seats"]] == [s["id"] for s in before["seats"]]
    assert {s["shape"] for s in after["seats"]} == {"plain9"} and after["mode"] == "sweep"
    assert len(list((run / "round1").iterdir())) == 11 and (run / "angle-map.json").exists()


@pytest.mark.parametrize("extra", [["--like", "x"], ["--four-parts"], ["--recruit"], ["--seats", "skeptic,realist"],
                                   ["--bench", "none"]])
def test_sweep_is_refused_with_flags_that_choose_other_seats(tmp_path, monkeypatch, capsys, extra):
    serve(tmp_path, monkeypatch)
    work = tmp_path / "plan.md"
    work.write_text("# Plan\n")
    with pytest.raises(SystemExit):
        cli.main(["review", str(work), *ARGS, "--sweep", *extra])
    assert "--sweep sets its own calls" in capsys.readouterr().err


def test_sweep_is_refused_on_resume(tmp_path, monkeypatch, capsys):
    _, _, run, _ = review(tmp_path, monkeypatch)
    with pytest.raises(SystemExit):
        cli.main(["review", "--resume", str(run), "--sweep"])
    assert "keeps the mode it started in" in capsys.readouterr().err


def chat_sweep(tmp_path, monkeypatch):
    """A Sweep the chat ran: it records chat_panel, not mode."""
    import asyncio

    from council.chat.panel import run_panel
    fake, runs = serve(tmp_path, monkeypatch)

    async def emit(ev):
        pass

    async def go():
        async with cli.Server("http://fake:8080") as s:
            return await run_panel(s, "A plan to open a small bakery.\n\n" + "We bake at dawn. " * 20, "sweep", emit,
                                   runs, typed=True)
    return fake, runs, asyncio.run(go())


def test_a_chat_sweep_resumes_as_a_sweep(tmp_path, monkeypatch):
    _, _, run = chat_sweep(tmp_path, monkeypatch)
    before = json.loads((run / "run.json").read_text())
    (run / "angle-map.json").unlink()
    for f in list((run / "round1").iterdir())[:3]:
        f.unlink()
    assert cli.main(["review", "--resume", str(run)]) == 0
    after = json.loads((run / "run.json").read_text())
    assert [s["id"] for s in after["seats"]] == [s["id"] for s in before["seats"]] and after["chat_panel"] == "sweep"
    assert (run / "angle-map.json").exists() and "Reviewer" not in (run / "report.md").read_text()


def test_a_like_rerun_of_a_sweep_is_a_sweep(tmp_path, monkeypatch):
    _, runs, first = chat_sweep(tmp_path, monkeypatch)
    before = json.loads((first / "run.json").read_text())
    work = tmp_path / "plan.md"
    work.write_text("A plan to open a small bakery, now open till noon.\n")
    assert cli.main(["review", str(work), "--like", first.name, "--about", "a bakery plan"]) == 0
    meta = json.loads((runs_in(runs)[-1] / "run.json").read_text())
    assert meta["like"] == before["id"] and meta["mode"] == "sweep" and meta["seed"] == before["seed"]
    assert [(s["id"], s["shape"], s["temperature"]) for s in meta["seats"]] == [
        (s["id"], s["shape"], s["temperature"]) for s in before["seats"]]
    assert meta["leads"]["on"] is False and meta["cross_review"] is False and meta["bench"]["ids"] == []
    assert "Reviewer" not in (runs_in(runs)[-1] / "report.md").read_text()
