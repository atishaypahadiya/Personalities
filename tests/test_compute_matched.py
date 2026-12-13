"""The compute-matched test's scoring: unit tests, and an end-to-end pass over the 9 December tuning runs
with a stub judge server (never 8080)."""
import asyncio
import hashlib
import json
import os
import random
import re
import shutil
import sys
import threading
import xml.etree.ElementTree as ET
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

# Found by folder before the scripts are imported, since importing them already loads the private modules.
ROOT = Path(__file__).resolve().parents[1]
if not (ROOT / "private").is_dir() and not (ROOT / ".git").is_file():
    pytest.skip("the judging modules are private and aren't in this checkout", allow_module_level=True)
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "evals" / "compute_matched"))
import analysis  # noqa: E402
import audit  # noqa: E402
import common  # noqa: E402
import judge  # noqa: E402
import kaggle_run  # noqa: E402
import launch  # noqa: E402
import plot  # noqa: E402

G, O = analysis.JUDGES


def fake_run() -> dict:
    seats = [{"id": "skeptic", "name": "The Technical Skeptic"}, {"id": "attacker", "name": "The Attacker"}]
    return {
        "meta": {"id": "p-flawed-s101", "seats": seats, "labels": {"A": "skeptic", "B": "attacker"}},
        "work": "A short document about a concert.",
        "round1": {
            "skeptic": {"strength": {"quote": "concert", "point": "Clear date."},
                        "weakness": {"quote": "concert", "point": "The Technical Skeptic doubts the venue."},
                        "question": {"quote": "", "point": "Who pays?"}},
            "attacker": {"weakness": {"quote": "short", "point": "The Attacker finds no price."},
                         "delete": {"quote": "", "point": "   "}},
        },
        "cross": {"skeptic": {"missed": [{"label": "B", "quote": "", "point": "Seat B missed the refund policy."}],
                              "wrong": [{"label": "B", "quote": "", "point": "B-weakness is wrong about price."}]}},
        "map": {"singletons": [{"seat": "A", "quote": "concert", "point": "Venue unclear (A-question).",
                                "ids": ["A-question"]}],
                "agreed": [{"point": "No price given.", "ids": ["A-n2"]}],
                "clashes": [{"about": "Cost", "sides": [{"seat": "A", "quote": "", "position": "too high", "ids": ["A-n1"]},
                                                        {"seat": "B", "quote": "", "position": "fine",
                                                         "ids": ["Z-weakness"]}]}],
                "questions": ["Who is it for?"], "dropped": []},
    }


def test_list_holds_every_point_note_and_map_line_once():
    lines = common.run_lines(fake_run())
    kinds = [k for k, _ in lines]
    # Three round-one points of the skeptic, its strength included, and one of the attacker (the blank
    # delete is skipped), two notes and five map lines.
    assert kinds.count("round1") == 4 and kinds.count("missed") == 1 and kinds.count("wrong") == 1
    assert kinds.count("map") == 5
    assert any("Clear date" in t for k, t in lines if k == "round1")


def test_plain_points_are_round_one_points():
    run = fake_run()
    run["meta"]["seats"] = [{"id": "plain-1", "name": "Reviewer 1"}]
    run["round1"] = {"plain-1": {f"point_{k}": {"quote": "", "point": f"Point text {k}, says Reviewer 1"} for k in range(1, 13)}}
    run["cross"] = {}
    lines = common.run_lines(run)
    assert sum(k == "round1" for k, _ in lines) == 12
    assert not any("Reviewer 1" in t for _, t in lines)


def test_seat_names_labels_and_ids_are_taken_out():
    text = common.numbered(fake_run(), 3)["text"]
    for gone in ("Technical Skeptic", "The Attacker", "Seat B", "B-weakness", "A-question"):
        assert gone not in text
    assert "No price given." in text


def test_shuffle_is_fixed_by_the_order_index():
    a, b, c = (common.numbered(fake_run(), i) for i in (7, 7, 8))
    assert a == b
    assert sorted(a["lines"]) == sorted(c["lines"]) and a["lines"] != c["lines"]
    unshuffled = common.run_lines(fake_run())
    random.Random(common.SEED + 7).shuffle(unshuffled)
    assert a["lines"] == [t for _, t in unshuffled]
    assert re.findall(r"^\[(\d+)\]", a["text"], re.M) == [str(n) for n in range(1, a["n"] + 1)]


def test_map_lines_are_tagged_where_they_land():
    num = common.numbered(fake_run(), 11)
    map_texts = {t for k, t in common.run_lines(fake_run()) if k == "map"}
    assert {num["lines"][n - 1] for n in range(1, num["n"] + 1) if num["kinds"][n - 1] == "map"} == map_texts


def lab_rows(rows):
    """rows: (arm, run, flaw, gemma, gpt-oss[, gemma points, gpt-oss points, map lines]); None leaves a label out."""
    out = {}
    for arm, run, flaw, g, o, *rest in rows:
        gp, op, ml = rest or ([], [], [])
        d = {}
        if g is not None:
            d[G] = {"raised": g, "points": gp, "map_lines": ml}
        if o is not None:
            d[O] = {"raised": o, "points": op, "map_lines": ml}
        out[(arm, run, flaw)] = d
    return out


def runs_of(arm):
    return [{"arm": arm, "job": "p1-flawed-s101", "piece": "p1", "version": "flawed", "flaws": ["a", "b", "c"]},
            {"arm": arm, "job": "p1-flawed-s202", "piece": "p1", "version": "flawed", "flaws": ["a", "b", "c"]},
            {"arm": arm, "job": "p2-flawed-s101", "piece": "p2", "version": "flawed", "flaws": ["x", "y"]},
            {"arm": arm, "job": "p1-clean-s101", "piece": "p1", "version": "clean", "flaws": ["a", "b", "c"]},
            {"arm": arm, "job": "p1-clean-s202", "piece": "p1", "version": "clean", "flaws": ["a", "b", "c"]},
            {"arm": arm, "job": "p2-clean-s101", "piece": "p2", "version": "clean", "flaws": ["x", "y"]}]


LAB = lab_rows([
    ("council", "p1-flawed-s101", "a", True, True, [1], [2], [2]), ("council", "p1-flawed-s101", "b", False, False),
    ("council", "p1-flawed-s101", "c", True, False),
    ("council", "p1-flawed-s202", "a", True, True, [1], [1], [5]), ("council", "p1-flawed-s202", "b", True, True, [3], [3], [3]),
    ("council", "p1-flawed-s202", "c", False, None),
    ("council", "p2-flawed-s101", "x", False, False), ("council", "p2-flawed-s101", "y", True, True),
    ("council", "p1-clean-s101", "a", True, False), ("council", "p1-clean-s101", "b", False, False),
    ("council", "p1-clean-s101", "c", True, True),
    ("council", "p1-clean-s202", "a", False, False), ("council", "p1-clean-s202", "b", False, False),
    ("council", "p1-clean-s202", "c", False, False),
    ("council", "p2-clean-s101", "x", True, False), ("council", "p2-clean-s101", "y", True, False)])


def test_agreed_items_pool_per_piece_as_the_frontier_test_did():
    p = analysis.primary(analysis.item_rows(runs_of("council"), LAB))
    # p1 flawed agreed: a, b (run 1; c split) and a, b (run 2; c unlabelled): 3 of 4. p2: 1 of 2.
    assert p["recall"]["mean"] == pytest.approx(0.625)
    # p1 clean agreed: b, c and a, b, c: 1 of 5, times 3 problems. p2 has no agreed clean item.
    assert p["false_alarms_per_clean_run"]["mean"] == pytest.approx(0.6)
    assert p["pieces_without_agreed_items"]["clean"] == ["p2"]
    assert (p["items"], p["contested"], p["unlabelled"]) == (16, 4, 1)
    assert p["contested_share"] == pytest.approx(4 / 16)


def test_map_alone_needs_each_judge_to_cite_a_map_line():
    p = analysis.primary(analysis.item_rows(runs_of("council"), LAB))
    # p1: run 1 a (gpt-oss cites map line 2, gemma cites 1: no); run 2 a (neither cites 5: no); run 2 b (both
    # cite map line 3: yes), so 1 of 4. p2: y cites nothing, so 0 of 2.
    assert p["per_piece_recall"] == {"p1": 0.75, "p2": 0.5}
    assert p["map_alone_recall"]["mean"] == pytest.approx((0.25 + 0.0) / 2)


def test_map_records_follow_council_map_items():
    from council.eval import map_items
    amap = fake_run()["map"]
    assert [(q, t) for _, q, t, _ in common.map_records(amap)] == map_items(amap)


def test_ids_name_round_one_points_and_notes_with_text():
    # The attacker's blank delete has no line, so its ID names nothing; the skeptic's notes are A-n1, A-n2.
    assert common.targets(fake_run()) == {"A-strength": "round1", "A-weakness": "round1", "A-question": "round1",
                                          "B-weakness": "round1", "A-n1": "missed", "A-n2": "wrong"}


def test_map_lines_count_only_when_an_id_traces_to_a_point_or_missed_note():
    run = fake_run()
    num, tgt = common.numbered(run, 4), common.targets(run)
    assert "A-question" not in num["text"] and "Z-weakness" not in num["text"]
    by_ids = {tuple(r.get("ids", [])): r for r in num["records"] if r["kind"] == "map"}
    assert common.counts(by_ids[("A-question",)], tgt)          # a round-one point
    assert common.counts(by_ids[("A-n1",)], tgt)                # a missed note
    assert not common.counts(by_ids[("A-n2",)], tgt)            # only a wrong note
    assert not common.counts(by_ids[("Z-weakness",)], tgt)      # an ID that names nothing
    assert not common.counts(by_ids[()], tgt)                   # a question carries no ID
    assert not common.counts(by_ids[("A-question",)], tgt, trace=False)
    wrong = next(r for r in num["records"] if r["kind"] == "wrong")
    assert not common.counts(wrong, tgt) and not common.counts(wrong, tgt, trace=False)


# Lines 1 to 5 of one run: a round-one point, a wrong note, a map line naming a round-one point, a map line
# naming only the wrong note, and a missed note.
LISTS = {("council", "q-flawed-s101"): ([{"kind": "round1"}, {"kind": "wrong"}, {"kind": "map", "ids": ["A-weakness"]},
                                         {"kind": "map", "ids": ["A-n2"]}, {"kind": "missed"}],
                                        {"A-weakness": "round1", "A-n1": "missed", "A-n2": "wrong"})}
REBUT = lab_rows([("council", "q-flawed-s101", "a", True, True, [2], [1], []),
                  ("council", "q-flawed-s101", "b", True, True, [3], [3], [3, 4]),
                  ("council", "q-flawed-s101", "c", True, True, [4], [4], [3, 4]),
                  ("council", "q-flawed-s101", "d", True, False, [5], [], []),
                  ("council", "q-flawed-s101", "e", True, False, [2], [], [])])
Q_RUN = [{"arm": "council", "job": "q-flawed-s101", "piece": "q", "version": "flawed", "flaws": list("abcde")}]


def test_a_raise_cited_only_through_a_wrong_note_does_not_count():
    g = REBUT[("council", "q-flawed-s101", "a")][G]
    assert analysis.raised(g, "unfiltered", LISTS, ("council", "q-flawed-s101"))
    assert not analysis.raised(g, "primary", LISTS, ("council", "q-flawed-s101"))
    assert not analysis.raised(g, "no_tracing", LISTS, ("council", "q-flawed-s101"))


def test_agreement_is_taken_on_each_judges_filtered_label():
    states = {v: {x["flaw"]: (x["state"], x["label"]) for x in analysis.item_rows(Q_RUN, REBUT, v, LISTS)}
              for v in analysis.VARIANTS}
    assert states["unfiltered"] == {"a": ("agreed", True), "b": ("agreed", True), "c": ("agreed", True),
                                    "d": ("split", None), "e": ("split", None)}
    # a: gemma cited only the wrong note; c: both cited a map line that names only a wrong note; e: the one
    # raise came through a wrong note, so both judges now say not raised.
    assert states["primary"] == {"a": ("split", None), "b": ("agreed", True), "c": ("agreed", False),
                                 "d": ("split", None), "e": ("agreed", False)}
    assert states["no_tracing"]["b"] == ("agreed", False)


def test_all_three_variants_are_computed():
    recall = {v: analysis.primary(analysis.item_rows(Q_RUN, REBUT, v, LISTS))["recall"]["mean"]
              for v in analysis.VARIANTS}
    assert recall == pytest.approx({"unfiltered": 1.0, "primary": 1 / 3, "no_tracing": 0.0})


def test_drop_rule_needs_a_valid_seed_per_version_in_both_arms():
    spec = [(p, a, v, s) for p in ("p1", "p2", "p3") for a in common.ARMS for v in common.VERSIONS for s in (101, 202)]
    rows = [{"index": i, "piece": p, "arm": a, "version": v, "seed": s} for i, (p, a, v, s) in enumerate(spec, 1)]
    invalid = {(r["piece"], r["arm"], r["version"], r["seed"]) for r in rows
               if (r["piece"], r["arm"], r["version"], r["seed"]) == ("p1", "plain", "flawed", 101)
               or (r["piece"], r["arm"], r["version"]) == ("p2", "plain", "clean")}
    valid = {r["index"] for r in rows if (r["piece"], r["arm"], r["version"], r["seed"]) not in invalid}
    kept, dropped = common.drop_rule(rows, valid)
    # p1 has one valid plain flawed seed left, which is enough; p2 has no valid plain clean seed.
    assert kept == ["p1", "p3"] and dropped == {"p2": ["plain clean"]}


def test_paired_bootstrap_is_fixed_and_pairs_only_shared_pieces():
    c = {"p1": 0.6, "p2": 0.5, "p3": 0.4, "p4": 0.9}
    p = {"p1": 0.5, "p2": 0.5, "p3": 0.2, "p5": 0.1}
    a, b = analysis.paired(c, p), analysis.paired(c, p)
    assert a == b and a["reps"] == 10_000 and a["pieces"] == 3
    assert a["mean"] == pytest.approx((0.1 + 0.0 + 0.2) / 3)
    assert a["left_out"] == ["p4", "p5"]
    assert 0.0 <= a["ci95"][0] <= a["mean"] <= a["ci95"][1] <= 0.2 + 1e-9
    same = analysis.paired({"p1": 0.3, "p2": 0.4}, {"p1": 0.2, "p2": 0.3})
    assert same["ci95"] == pytest.approx((0.1, 0.1))


def test_the_rule_applies_only_inside_the_band():
    diff_up = {"ci95": (0.01, 0.2)}
    for ratio in (0.84, 1.16, None):
        d = analysis.decide(ratio, diff_up, 0.5, 0.6)
        assert d == {"cost_matched": False, "applied": False, "result": analysis.NO_CLAIM}
    for ratio in (0.85, 1.0, 1.15):
        assert analysis.decide(ratio, diff_up, 0.5, 0.6)["passes"]
    assert analysis.decide(1.0, diff_up, 0.6, 0.6)["passes"]
    assert analysis.decide(1.0, diff_up, 0.61, 0.6)["result"] == analysis.FAIL
    assert analysis.decide(1.0, {"ci95": (0.0, 0.2)}, 0.5, 0.6)["result"] == analysis.FAIL
    assert not analysis.decide(1.0, {"ci95": None}, 0.5, 0.6)["applied"]


def test_a_run_still_running_is_its_own_status_and_stops_the_scripts(tmp_path):
    for name, st in (("r1", "running"), ("r2", "done"), ("r3", "incomplete")):
        (tmp_path / "e" / name).mkdir(parents=True)
        (tmp_path / "e" / name / "run.json").write_text(json.dumps({"status": st}))
    assert [common.status(tmp_path / "e" / n) for n in ("r1", "r2", "r3", "r4")] == ["running", "valid", "failed", "missing"]
    rows = [{"index": i, "version": "flawed", "eval": "e", "job": n} for i, n in enumerate(("r1", "r2", "r3", "r4"), 1)]
    with pytest.raises(SystemExit, match="2 runs of the order are running or missing"):
        common.require_complete(rows, tmp_path, allow=False)
    common.require_complete(rows, tmp_path, allow=True)
    common.require_complete(rows[1:3], tmp_path, allow=False)


def test_a_held_run_lock_marks_the_eval_busy(tmp_path):
    from council.runlock import writing
    (tmp_path / "e" / "r1").mkdir(parents=True)
    rows = [{"eval": "e"}]
    assert common.busy(rows, tmp_path) == []
    with writing(tmp_path / "e" / "r1"):
        assert common.busy(rows, tmp_path) == [tmp_path / "e"]


def test_outputs_stay_under_private_unless_told(tmp_path):
    with pytest.raises(SystemExit, match="outside"):
        common.out_dir(tmp_path, anywhere=False)
    assert common.out_dir(tmp_path, anywhere=True) == tmp_path
    common.out_dir(common.OUT_ROOT / "judged", anywhere=False)


def test_labels_refuse_other_code_and_repeats(tmp_path):
    good = {"arm": "council", "run": "p-flawed-s101", "flaw": "a", "raised": True, "points": [1],
            "script": analysis.rsj.SELF_HASH, "wrapper": common.file_sha(Path(judge.__file__)),
            "common": common.file_sha(Path(common.__file__)), "model": G, "server": pinned_server("gemma")}
    f = tmp_path / f"judge-{G}.jsonl"
    f.write_text(json.dumps(good) + "\n")
    assert analysis.labels(tmp_path)[("council", "p-flawed-s101", "a")][G]["raised"]
    f.write_text(json.dumps(good) + "\n" + json.dumps(good) + "\n")
    with pytest.raises(SystemExit, match="twice"):
        analysis.labels(tmp_path)
    f.write_text(json.dumps({**good, "wrapper": "x"}) + "\n")
    with pytest.raises(SystemExit, match="wrapper"):
        analysis.labels(tmp_path)
    f.write_text(json.dumps({**good, "model": O}) + "\n")
    with pytest.raises(SystemExit, match="model"):
        analysis.labels(tmp_path)
    f.write_text(json.dumps({**good, "server": {**good["server"], "ctx_per_slot": 4096}}) + "\n")
    with pytest.raises(SystemExit, match="without the pinned ctx_per_slot"):
        analysis.labels(tmp_path)


def pinned_server(name: str) -> dict:
    pin = launch.pins()[name]
    return {"model_path": pin["argv"][pin["argv"].index("-m") + 1], "argv": pin["argv"], "slots": pin["slots"],
            "ctx_per_slot": pin["ctx_per_slot"]}


@pytest.mark.parametrize("name", ["gemma", "gpt-oss", "phi-4"])
def test_only_the_pinned_launch_is_accepted(name):
    server = pinned_server(name)
    settings = {**server, "launch": {"argv": server["argv"]}}
    assert launch.require(settings) == name
    with pytest.raises(SystemExit, match="ctx_per_slot"):
        launch.require({**settings, "ctx_per_slot": server["ctx_per_slot"] + 1})
    with pytest.raises(SystemExit, match="argv"):
        launch.require({**settings, "launch": {"argv": [*server["argv"], "--temp", "0.7"]}})
    with pytest.raises(SystemExit, match="argv"):
        launch.require({**settings, "launch": None})
    with pytest.raises(SystemExit, match="isn't a model file of the pinned launches"):
        launch.require({**settings, "model_path": str(Path.home() / "models" / "other.gguf")})


def test_the_pinned_arguments_make_the_pinned_command(monkeypatch):
    monkeypatch.setenv("HOME", "/root")
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    for name in launch.pins():
        assert launch.would_run(name) == launch.pins()[name]["argv"]
    monkeypatch.setenv("LLAMA_ARG_CTX_SIZE", "98304")
    with pytest.raises(SystemExit, match="LLAMA_ARG_CTX_SIZE"):
        launch.would_run("phi-4")


def test_the_judges_have_a_gpu_and_port_each():
    judges = [launch.pins()[n] for n in ("gemma", "gpt-oss")]
    assert {p["gpu"] for p in judges} == {0, 1} and len({launch.url(n) for n in ("gemma", "gpt-oss")}) == 2


@pytest.fixture
def session(tmp_path, monkeypatch):
    monkeypatch.setattr(kaggle_run, "OUT", tmp_path / "out")
    monkeypatch.setattr(kaggle_run, "INPUT", tmp_path / "in")
    monkeypatch.setattr(kaggle_run, "JUDGED", tmp_path / "judged")
    for d in ("out", "in", "judged"):
        (tmp_path / d).mkdir()
    s = kaggle_run.Session([])
    monkeypatch.setattr(s, "fetch", lambda name: None)
    return s


def test_the_audit_runs_only_after_both_judges_finish(session, monkeypatch):
    calls = []
    monkeypatch.setattr(session, "audit", lambda: calls.append("audit"))
    monkeypatch.setattr(session, "judge", calls.append)
    assert set(kaggle_run.run(session).values()) == {"done"}
    assert sorted(calls[:2]) == ["gemma", "gpt-oss"] and calls[2:] == ["audit"]

    def refused(name):
        if name == "gemma":
            raise SystemExit("pins differ")
    monkeypatch.setattr(session, "judge", refused)
    parts = kaggle_run.run(session)
    assert "pins differ" in parts["gemma"] and parts["gpt-oss"] == "done" and parts["audit"] == "not run"


def test_steps_retry_only_left_items_and_stop_at_the_deadline(session, monkeypatch):
    codes = iter([3, 0, 1, 3, 3, 3])
    monkeypatch.setattr(session, "step", lambda *a: next(codes))
    session.until_done("gemma", "judge.py")
    with pytest.raises(RuntimeError, match="exit 1"):
        session.until_done("gemma", "judge.py")
    with pytest.raises(RuntimeError, match="items left after 3 tries"):
        session.until_done("gemma", "judge.py")
    monkeypatch.undo()


def test_a_running_step_ends_when_time_runs_out_or_its_server_goes_quiet(session, tmp_path, monkeypatch):
    (tmp_path / "wait.py").write_text("import time; time.sleep(60)")
    monkeypatch.setattr(kaggle_run, "HERE", tmp_path)
    monkeypatch.setattr(kaggle_run, "STALL", 1)
    with pytest.raises(RuntimeError, match="nothing moved"):
        session.step("gemma", "wait.py")
    monkeypatch.setattr(kaggle_run, "STALL", 1800)
    session.servers["gemma"] = session.spawn([sys.executable, "-c", ""], tmp_path / "server.log")
    with pytest.raises(RuntimeError, match="server exited"):
        session.step("gemma", "wait.py")
    session.servers.clear()
    threading.Timer(1, session.end).start()
    with pytest.raises(kaggle_run.Stopped):
        session.step("gemma", "wait.py")
    with pytest.raises(kaggle_run.Stopped):
        session.step("gemma", "wait.py")


def test_saved_labels_come_back_without_a_half_written_line(session, tmp_path):
    f = kaggle_run.JUDGED / "judge-x.jsonl"
    f.write_text('{"a": 1}\n{"a": 2}\n{"a"')
    kaggle_run.save()
    f.unlink()
    (tmp_path / "in" / "progress").mkdir()
    shutil.copy(kaggle_run.OUT / "labels.dat", tmp_path / "in" / "progress" / "labels.dat")
    assert kaggle_run.restore() == 2 and f.read_text() == '{"a": 1}\n{"a": 2}\n'


def test_a_run_left_half_written_is_judged_again_whole(session):
    items = [{"arm": "plain", "run": r, "flaw": f} for r in ("r1", "r2") for f in "abc"]
    f = kaggle_run.JUDGED / "judge-x.jsonl"
    f.write_text("".join(json.dumps(t) + "\n" for t in items[:5]))
    assert kaggle_run.drop_cut_runs(items) == 2
    assert [json.loads(x) for x in f.read_text().splitlines()] == items[:3]


def test_a_model_left_off_its_gpu_stops_the_judge(session, tmp_path, monkeypatch):
    model = tmp_path / "m.gguf"
    with model.open("wb") as fh:
        fh.truncate(100 << 20)
    monkeypatch.setitem(kaggle_run.MODELS, "gemma", {"path": str(model), "sha256": ""})
    monkeypatch.setattr(launch, "would_run", lambda name: [])
    monkeypatch.setattr(launch, "SERVE", tmp_path / "serve.sh")
    (tmp_path / "serve.sh").write_text("exec sleep 60")
    monkeypatch.setattr(session, "up", lambda name, p: None)
    monkeypatch.setattr(kaggle_run, "smi", lambda *a: ["3, 15360"])
    with pytest.raises(RuntimeError, match="isn't on its GPU"):
        session.serve("gemma")
    assert not session.procs
    monkeypatch.setattr(kaggle_run, "smi", lambda *a: ["95, 15360"])
    session.stop(session.serve("gemma"))


def test_frozen_code_is_checked_against_the_manifest(monkeypatch, tmp_path):
    here, main, m = tmp_path / "wt", tmp_path / "main", tmp_path / "manifest.json"
    f, c = here / "evals" / "compute_matched" / "a.py", main / "council" / "b.py"
    for x in (f, c):
        x.parent.mkdir(parents=True)
        x.write_text("x")
    monkeypatch.setattr(common, "REPO", here)
    monkeypatch.setattr(common, "MAIN", main)
    monkeypatch.setattr(common, "CM_MANIFEST", m)
    council = {"council/b.py": common.file_sha(c)}
    m.write_text(json.dumps({"judges": {}, "code_and_prompts": council}))
    with pytest.raises(SystemExit, match="no judging code hashes"):
        launch.frozen()
    m.write_text(json.dumps({"judges": {"code": {"evals/compute_matched/a.py": common.file_sha(f)}},
                             "code_and_prompts": council}))
    launch.frozen()
    c.write_text("y")
    with pytest.raises(SystemExit, match="differs from its hash: council/b.py"):
        launch.frozen()
    c.write_text("x")
    f.with_name("extra.py").write_text("")
    with pytest.raises(SystemExit, match="without a hash: evals/compute_matched/extra.py"):
        launch.frozen()


def test_raises_citing_nothing_and_arm_revealing_words_are_counted():
    lab = lab_rows([("council", "q-flawed-s101", "a", True, True, [], [2], []),
                    ("council", "q-flawed-s101", "b", False, True, [], [], [])])
    got = analysis.uncited(Q_RUN, lab)["council"]
    assert got[G] == {"raised": 1, "citing_no_line": 1} and got[O] == {"raised": 2, "citing_no_line": 1}
    texts = {("plain", "x"): ["As point 3 says, the date is wrong.", "Weakness: no price.", "Fine."],
             ("council", "y"): ["another seat missed: the refund."]}
    assert analysis.leaks(texts, "plain") == {"lines": 3, "point N": 1, "field label": 1, "note label": 0, "seat": 0,
                                              "lines_with_any": 2}
    assert analysis.leaks(texts, "council")["note label"] == 1 and analysis.leaks(texts, "council")["seat"] == 1


def test_switch_point_is_the_first_index_with_a_call_after_the_cap():
    cap = 1000.0
    runs = [{"index": 1, "arm": "council", "piece": "p1", "times": [10, 20]},
            {"index": 2, "arm": "plain", "piece": "p1", "times": [990, 1010]},
            {"index": 3, "arm": "plain", "piece": "p2", "times": [1100]},
            {"index": 4, "arm": "council", "piece": "p2", "times": [1200]},
            {"index": 5, "arm": "council", "piece": "p3", "times": []}]
    s = analysis.cap_switch(runs, cap)
    assert s["first_index_after"] == 2 and s["straddling_indexes"] == [2]
    assert s["pieces_both_sides"] == ["p1"]
    assert s["runs_after"] == {"council": 1, "plain": 2} and s["runs_without_calls"] == 1


def test_ticks_are_clean_and_cover_the_data():
    assert plot.ticks(4300) == [0, 1000, 2000, 3000, 4000, 5000]
    assert plot.fmt(20000, 40000) == "20K" and plot.fmt(0, 40000) == "0" and plot.fmt(2000, 5000) == "2,000"


# End to end on the tuning runs, with a stub judge server.

TUNING = {"council": "runs/eval-2026-12-09", "plain": "runs/eval-2026-12-09-6"}
KEYS = common.MAIN / "private" / "eval" / "keys" / "tuning-v2"
class Stub:
    """An OpenAI-compatible llama-server stand-in: schema-valid answers, fixed by the prompt and the model."""

    def __init__(self):
        self.model = "gemma"
        self.prompts: list[str] = []
        stub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def send(self, body):
                data = json.dumps(body).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self):
                pin = launch.pins()[stub.model]
                path = pinned_server(stub.model)["model_path"]
                self.send({"/props": {"total_slots": pin["slots"], "model_path": path, "build_info": "stub"},
                           "/slots": [{"id": i, "n_ctx": pin["ctx_per_slot"]} for i in range(pin["slots"])],
                           "/v1/models": {"data": [{"id": stub.model, "meta": {}}]},
                           "/health": {"status": "ok"}}[self.path])

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                if self.path == "/apply-template":
                    return self.send({"prompt": "".join(m["content"] for m in body["messages"])})
                if self.path == "/tokenize":
                    return self.send({"tokens": list(range(len(body["content"]) // 4))})
                prompt = body["messages"][0]["content"]
                stub.prompts.append(prompt)
                self.send({"choices": [{"message": {"content": json.dumps(stub.answer(prompt, body))},
                                        "finish_reason": "stop"}],
                           "timings": {"prompt_n": 100, "cache_n": 0, "predicted_n": 50, "predicted_per_second": 20.0}})

        self.http = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.http.server_address[1]
        assert self.port != 8080
        threading.Thread(target=self.http.serve_forever, daemon=True).start()

    def answer(self, prompt: str, body: dict) -> dict:
        def h(*a) -> int:
            return int(hashlib.sha256("|".join(map(str, a)).encode()).hexdigest(), 16)
        schema = body["response_format"]["json_schema"]["schema"]
        if "found" in schema["properties"]:
            return {"found": h(prompt) % 3 != 0, "why": "stub"}
        k = schema["properties"]["answers"]["minItems"]
        n = max(int(x) for x in re.findall(r"^\[(\d+)\] ", prompt, re.M))
        out = []
        for i in range(1, k + 1):
            raised = h(prompt, i) % 2 == 0
            if h(self.model, prompt, i) % 6 == 0:
                raised = not raised
            pts = sorted({1 + h(self.model, prompt, i, j) % n for j in range(4)}) if raised else []
            out.append({"problem": i, "raised": raised, "points": pts, "why": "stub"})
        return {"answers": out}

    def serve(self, model: str, state: Path) -> None:
        self.model = model
        (state / f"server-{self.port}.json").write_text(json.dumps(
            {"port": self.port, "pid": os.getpid(), "argv": launch.pins()[model]["argv"]}))


def tuning_order(path: Path) -> None:
    rng = random.Random(1)
    jobs = {a: [j for j in json.loads((common.MAIN / e / "eval.json").read_text())["jobs"]
                if j["version"] in common.VERSIONS] for a, e in TUNING.items()}
    rows, i = [], 0
    for piece in sorted({j["fixture"] for j in jobs["council"]}):
        arms = list(common.ARMS)
        rng.shuffle(arms)
        for a in arms:
            for j in (j for j in jobs[a] if j["fixture"] == piece):
                i += 1
                rows.append(f"{i}\t{piece}\t{a}\t{j['version']}\t{j['seed']}\t{j['name']}\t{TUNING[a]}")
    path.write_text("\t".join(common.ORDER_COLUMNS) + "\n" + "\n".join(rows) + "\n")


@pytest.mark.skipif(not all((common.MAIN / e / "eval.json").exists() for e in TUNING.values()) or not KEYS.is_dir(),
                    reason="the 9 December tuning runs or their keys aren't here")
def test_end_to_end_on_the_tuning_runs(tmp_path, monkeypatch, capsys):
    from council import llm
    monkeypatch.setattr(llm, "STATE_DIR", tmp_path / "state")
    (tmp_path / "state").mkdir()
    monkeypatch.delenv("COUNCIL_API_KEY", raising=False)
    monkeypatch.setenv("HOME", "/root")
    order, out = tmp_path / "order.tsv", tmp_path / "judged"
    tuning_order(order)
    stub = Stub()
    opts = ["--order", str(order), "--keys", str(KEYS), "--out", str(out), "--server", f"http://127.0.0.1:{stub.port}",
            "--unpinned-order", "--out-anywhere"]
    try:
        with pytest.raises(SystemExit, match="pinned order file"):
            asyncio.run(judge.main([o for o in opts if o != "--unpinned-order"] + ["--dry-run"]))
        with pytest.raises(SystemExit, match="outside"):
            asyncio.run(judge.main([o for o in opts if o != "--out-anywhere"] + ["--dry-run"]))
        asyncio.run(judge.main([*opts, "--dry-run"]))
        dry = json.loads(capsys.readouterr().out)
        assert dry["calls"] == 48 and dry["per_arm"]["council"] == dry["per_arm"]["plain"] > 0

        for model in ("gemma", "gpt-oss"):
            stub.serve(model, tmp_path / "state")
            with pytest.raises(SystemExit) as fits:
                asyncio.run(judge.main([*opts, "--size"]))
            assert fits.value.code == 0
            asyncio.run(judge.main(opts))
            asyncio.run(judge.main(opts))  # a rerun finds nothing left
            if model == "gemma":
                with pytest.raises(SystemExit, match="nothing is scored yet"):
                    analysis.main(["--order", str(order), "--keys", str(KEYS), "--judges", str(out), "--out",
                                   str(tmp_path / "early"), "--unpinned-order", "--out-anywhere"])
                with pytest.raises(SystemExit, match="lack a judge's label"):
                    asyncio.run(audit.main(["draw", *opts]))
        assert "0 to label in 0 calls" in capsys.readouterr().out
        rows = [json.loads(x) for f in out.glob("judge-*.jsonl") for x in f.read_text().splitlines()]
        assert len(rows) == 2 * dry["items"]
        assert all(r["map_lines"] and set(r["map_lines"]) <= set(range(1, r["lines"] + 1)) for r in rows)
        names = {s["name"].removeprefix("The ") for e in TUNING.values()
                 for s in json.loads(next((common.MAIN / e).glob("*-s101/run.json")).read_text())["seats"]}
        assert not [n for n in names if " " in n and any(n.lower() in p.lower() for p in stub.prompts)]

        stub.serve("phi-4", tmp_path / "state")
        asyncio.run(audit.main(["draw", *opts]))
        drawn = json.loads(capsys.readouterr().out)["drawn"]
        assert all(0 < v <= audit.PER_ARM for v in drawn.values())
        sample_file = out / "audit-sample.json"
        before = sample_file.read_text()
        asyncio.run(audit.main(["draw", *opts]))
        assert json.loads(capsys.readouterr().out)["kept"] == drawn and sample_file.read_text() == before
        tampered = json.loads(before)
        tampered["items"] = tampered["items"][::-1]
        sample_file.write_text(json.dumps(tampered))
        with pytest.raises(SystemExit, match="would draw another sample"):
            asyncio.run(audit.main(["draw", *opts]))
        sample_file.write_text(before)
        rows = common.read_order(order, unpinned=True)
        _, _, use = analysis.kept_runs(rows, common.MAIN, KEYS)
        lab = analysis.labels(out)
        _, lists, texts = analysis.judged_lists(use, lab)
        found = {(x["arm"], x["run"], x["flaw"]) for x in analysis.item_rows(use, lab, "primary", lists)
                 if x["version"] == "flawed" and x["state"] == "agreed" and x["label"]}
        sample = json.loads((out / "audit-sample.json").read_text())["items"]
        assert {(i["arm"], i["run"], i["flaw"]) for i in sample} <= found
        before = len(stub.prompts)
        asyncio.run(audit.main(["size", *opts]))
        asyncio.run(audit.main(["label", *opts]))
        asyncio.run(audit.main(["report", "--out", str(out), "--out-anywhere"]))
        # Phi-4 is shown only lines that count: never a note the judges' list marked as a rebuttal.
        wrong = {t for k, (recs, _) in lists.items() for t, rec in zip(texts[k], recs) if rec["kind"] == "wrong"}
        assert not any(f"] {t}\n" in p + "\n" for p in stub.prompts[before:] for t in wrong)
        capsys.readouterr()
    finally:
        stub.http.shutdown()

    res = analysis.main(["--order", str(order), "--keys", str(KEYS), "--judges", str(out), "--out", str(tmp_path / "a"),
                         "--cap-time", "2026-12-09T12:00:00", "--unpinned-order", "--out-anywhere"])
    printed = capsys.readouterr().out
    assert "RESULT:" in printed
    assert res["pieces"] == {"kept": 12, "dropped": {}}
    assert 0.85 <= res["cost"]["ratio"] <= 1.15 and res["decision"]["applied"]
    assert res["cost"]["ratio_valid_runs_of_kept_pieces_reported_only"] == pytest.approx(res["cost"]["ratio"])
    assert "cafepolicy" not in printed
    for a in common.ARMS:
        assert set(res["raised_citing_no_line"][a]) == set(analysis.JUDGES)
        assert res["arm_revealing_words"][a]["lines"] > 0
    for a in common.ARMS:
        v = res["arms"][a]
        assert set(v) == set(analysis.VARIANTS)
        assert all(v[x]["unlabelled"] == 0 and 0 < v[x]["contested_share"] < 1 for x in v)
        assert v["unfiltered"]["map_alone_recall"]["mean"] <= v["unfiltered"]["recall"]["mean"]
        # Filtering only takes raises away, so no piece's recall can rise above its unfiltered value.
        for x in ("primary", "no_tracing"):
            assert all(v[x]["per_piece_recall"][p] <= r + 1e-9 for p, r in v["unfiltered"]["per_piece_recall"].items()
                       if p in v[x]["per_piece_recall"])
        assert res["audit"][a]["labelled"] == drawn[a]
        assert res["map_tracing"][a]["map_lines"] > 0
    assert "cross" not in res["tokens"]["plain"]["stages"] and "leads" not in res["tokens"]["plain"]["stages"]
    assert all(res["paired_recall_difference"][x]["pieces"] == 12 for x in analysis.VARIANTS)
    sw = res["cap_switch"]
    first_plain = min(int(line.split("\t")[0]) for line in order.read_text().splitlines()[1:] if "\tplain\t" in line)
    assert sw["first_index_after"] == first_plain and len(sw["pieces_both_sides"]) == 12
    runs = analysis.collect(common.read_order(order, unpinned=True), common.MAIN)
    assert all(sum(s["tokens"] for s in r["stages"].values()) == r["stats"]["tokens"] for r in runs)
    csv_rows = (tmp_path / "a" / "tokens-vs-length.csv").read_text().splitlines()
    assert len(csv_rows) == 49

    svg = tmp_path / "tokens.svg"
    plot.main([str(tmp_path / "a" / "tokens-vs-length.csv"), str(svg)])
    root = ET.parse(svg).getroot()
    assert len(root.findall(".//{http://www.w3.org/2000/svg}circle")) == 48 + 2
    print(printed)
    print(json.dumps({"dry_run": dry, "audit_drawn": drawn,
                      "first_after": sw["first_index_after"], "at": datetime.now().isoformat(timespec="seconds")}))
