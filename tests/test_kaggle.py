import itertools
import json
import os
import shutil
import signal
import subprocess
import sys
import tarfile
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "kaggle"))
sys.path.insert(0, str(ROOT / "scripts"))
import driver  # noqa: E402
import kaggle_bundle  # noqa: E402
import kaggle_pull  # noqa: E402

FAKE_KAGGLE = '''#!/usr/bin/env python3
"""Stands in for the Kaggle CLI: datasets live in folders under $FAKE_KAGGLE_STORE."""
import json, os, shutil, sys
from pathlib import Path
store = Path(os.environ["FAKE_KAGGLE_STORE"])
args = sys.argv[1:]
assert args[0] == "datasets"
if args[1] == "status":
    sys.exit(0 if (store / args[2].split("/")[1]).is_dir() else 1)
src = Path(args[args.index("-p") + 1])
slug = json.loads((src / "dataset-metadata.json").read_text())["id"].split("/")[1]
if args[1] == "create" and (store / slug).exists():
    sys.exit("exists")
if args[1] == "version" and not (store / slug).exists():
    sys.exit("no such dataset")
shutil.rmtree(store / slug, ignore_errors=True)
shutil.copytree(src, store / slug)
with open(store / "log.txt", "a") as f:
    f.write(f"{args[1]} {slug}\\n")
'''

# Stands in for `council eval --resume DIR --seed N`: finishes each unfinished
# run of the seed slowly, leaving a half-written file while it works.
SIM_COUNCIL = '''import json, sys, time
from pathlib import Path
eval_dir, seed, delay = Path(sys.argv[1]), int(sys.argv[2]), float(sys.argv[3])
plan = json.loads((eval_dir / "eval.json").read_text())
for j in plan["jobs"]:
    if j["seed"] != seed:
        continue
    d = eval_dir / j["name"]
    if (d / "run.json").exists() and json.loads((d / "run.json").read_text())["status"] == "done":
        continue
    d.mkdir(exist_ok=True)
    (d / "round1.json").write_text('{"half-writ')
    time.sleep(delay)
    (d / "round1.json").write_text('{"ok": true}')
    (d / "run.json").write_text(json.dumps({"status": "done"}))
    with open(eval_dir.parent / "ran.txt", "a") as f:
        f.write(j["name"] + "\\n")
'''


def make_code(tmp: Path, name: str) -> Path:
    code = tmp / name
    eval_dir = code / "runs" / "eval-x"
    eval_dir.mkdir(parents=True)
    jobs = [{"name": f"p{i}-flawed-s{s}", "fixture": f"p{i}", "version": "flawed", "seed": s, "file": "work.md"}
            for s in (101, 202) for i in range(4)]
    (eval_dir / "eval.json").write_text(json.dumps({"seeds": [101, 202], "jobs": jobs}))
    return code


@pytest.fixture
def kaggle_env(tmp_path):
    bin_dir, store = tmp_path / "bin", tmp_path / "store"
    bin_dir.mkdir()
    store.mkdir()
    cli = bin_dir / "kaggle"
    cli.write_text(FAKE_KAGGLE)
    cli.chmod(0o755)
    (tmp_path / "sim_council.py").write_text(SIM_COUNCIL)
    return cli, store


def run_driver(tmp: Path, cli: Path, store: Path, code: Path, inputs: Path, delay: float, kill_midway=False,
               extra: tuple = ()):
    cmd = [sys.executable, str(ROOT / "kaggle" / "driver.py"), "--code", str(code), "--eval", "eval-x",
           "--seed", "202", "--user", "me", "--inputs", str(inputs), "--staging", str(tmp / f"push-{code.name}"),
           "--every", "0.2", "--kaggle", str(cli),
           "--command", f"{sys.executable} {tmp / 'sim_council.py'} {code / 'runs' / 'eval-x'} 202 {delay}", *extra]
    env = {**os.environ, "FAKE_KAGGLE_STORE": str(store)}
    p = subprocess.Popen(cmd, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         start_new_session=True)
    if not kill_midway:
        out, _ = p.communicate(timeout=60)
        return p.returncode, out
    # Killed once some run is saved, not after a fixed time: a fixed time can land on a push in flight.
    slug = driver.chunk_slug("council-runs", "eval-x", 202)
    where = (tmp / f"push-{code.name}" / slug if "--no-upload" in extra else store / slug) / f"{slug}.tar.gz"
    deadline = time.time() + 30
    while time.time() < deadline and not saved_some_run(where):
        time.sleep(0.02)
    os.killpg(p.pid, signal.SIGKILL)  # a session timing out: nothing gets to clean up
    p.communicate()
    # A child forked at the instant of the kill can miss it on macOS.
    while time.time() < deadline:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            break
        time.sleep(0.05)
    return None, ""


def saved_some_run(tarball: Path) -> bool:
    try:
        with tarfile.open(tarball) as tf:
            return any(m.name.endswith("run.json") for m in tf.getmembers())
    except (OSError, EOFError, tarfile.TarError):
        return False


def stored_runs(store: Path) -> dict[str, str]:
    slug = driver.chunk_slug("council-runs", "eval-x", 202)
    with tarfile.open(store / slug / f"{slug}.tar.gz") as tf:
        return {m.name.split("/")[0]: tf.extractfile(m).read().decode()
                for m in tf.getmembers() if m.name.endswith("round1.json")}


def test_a_timed_out_session_resumes_from_its_dataset_and_pulls_back_whole(tmp_path, kaggle_env):
    cli, store = kaggle_env
    first = make_code(tmp_path, "session1")
    run_driver(tmp_path, cli, store, first, tmp_path / "no-inputs", delay=0.6, kill_midway=True)
    saved = stored_runs(store)
    assert saved and all(v == '{"ok": true}' for v in saved.values()), "only finished runs are pushed, whole"
    assert all(k.endswith("-s202") for k in saved) and len(saved) < 4

    # The next session gets the dataset attached as an input and a fresh copy of the code.
    second = make_code(tmp_path, "session2")
    code, out = run_driver(tmp_path, cli, store, second, store, delay=0.05)
    assert code == 0, out
    assert f"restore {len(saved)} finished runs" in out
    ran = (second / "runs" / "ran.txt").read_text().split()
    assert not set(ran) & set(saved), "runs finished before the timeout aren't redone"
    assert len(stored_runs(store)) == 4 and "chunk   4 of 4 runs done" in out
    assert "create" in (store / "log.txt").read_text().split("\n")[0]

    mac = make_code(tmp_path, "mac") / "runs"
    slug = driver.chunk_slug("council-runs", "eval-x", 202)
    tarball = store / slug / f"{slug}.tar.gz"
    assert kaggle_pull.merge(tarball, mac / "eval-x", 202) == (4, 0)
    assert kaggle_pull.merge(tarball, mac / "eval-x", 202) == (0, 4), "runs already here are kept"
    assert not (mac / "eval-x" / "p0-flawed-s101").exists(), "only the chunk's own seed comes back"


def test_without_a_token_the_runs_stay_in_the_output_and_pull_back_whole(tmp_path, kaggle_env):
    cli, store = kaggle_env
    code = make_code(tmp_path, "k")
    run_driver(tmp_path, cli, store, code, tmp_path / "none", delay=0.6, kill_midway=True, extra=("--no-upload",))
    slug = driver.chunk_slug("council-runs", "eval-x", 202)
    tarball = tmp_path / "push-k" / slug / f"{slug}.tar.gz"
    with tarfile.open(tarball) as tf:
        early = {m.name.split("/")[0] for m in tf.getmembers() if m.name.endswith("round1.json")}
    assert early and len(early) < 4, "a session killed midway still leaves its last whole archive"

    # The next session gets the last session's output attached as an input, and a fresh copy of the code.
    second = make_code(tmp_path, "k2")
    rc, out = run_driver(tmp_path, cli, store, second, tmp_path / "push-k", delay=0.01, extra=("--no-upload",))
    assert rc == 0, out
    assert f"restore {len(early)} finished runs" in out
    tarball = tmp_path / "push-k2" / slug / f"{slug}.tar.gz"
    assert not (store / "log.txt").exists() and not (store / slug).exists(), "nothing is uploaded"
    assert "(not uploaded)" in out and "chunk   4 of 4 runs done" in out
    assert sorted(p.name for p in tarball.parent.iterdir()) == sorted(["dataset-metadata.json", f"{slug}.tar.gz"])
    mac = make_code(tmp_path, "mac") / "runs"
    assert kaggle_pull.merge(tarball, mac / "eval-x", 202) == (4, 0)


def test_pull_refuses_a_chunk_planned_differently(tmp_path, kaggle_env):
    cli, store = kaggle_env
    code = make_code(tmp_path, "k")
    run_driver(tmp_path, cli, store, code, tmp_path / "none", delay=0.01)
    other = make_code(tmp_path, "mac")
    plan = json.loads((other / "runs" / "eval-x" / "eval.json").read_text())
    plan["jobs"] = plan["jobs"][:-1]
    (other / "runs" / "eval-x" / "eval.json").write_text(json.dumps(plan))
    slug = driver.chunk_slug("council-runs", "eval-x", 202)
    with pytest.raises(SystemExit, match="planned differently"):
        kaggle_pull.merge(store / slug / f"{slug}.tar.gz", other / "runs" / "eval-x", 202)


def test_the_bundle_holds_only_the_tracked_tree_and_needs_staged_names():
    assert not [f for f in kaggle_bundle.tracked() if f.startswith(kaggle_bundle.FORBIDDEN)]
    assert kaggle_bundle.check_plan({"jobs": [{"name": "a", "file": "x.md"}]}) == []
    assert kaggle_bundle.check_plan({"jobs": [{"name": "a"}]})


def test_every_notebook_cell_is_plain_python_and_the_model_hash_is_the_macs():
    nb = json.loads((ROOT / "kaggle" / "council-eval.ipynb").read_text())
    for cell in nb["cells"]:
        if cell["cell_type"] == "code":
            compile("".join(cell["source"]), "cell", "exec")
    settings = "".join(nb["cells"][1]["source"])
    assert '"91898433cf5ce0a8f45516a4cc3e9343b6e01d052d01f684309098c66a326c59"' in settings
    assert all(not o for c in nb["cells"] if c["cell_type"] == "code" for o in [c["outputs"]])
    code = "".join(s for c in nb["cells"] if c["cell_type"] == "code" for s in c["source"])
    assert "raise SystemExit" not in code.split("TOKEN = False")[1].split("os.environ[\"PATH\"]")[0], \
        "a session without the token goes on"
    assert '([] if TOKEN else ["--no-upload"])' in code


def test_the_bundle_leaves_out_held_out_pieces_unless_it_runs_that_set():
    tuning = kaggle_bundle.pathspecs({"heldout": None})
    assert ":(exclude)tests/fixtures/eval/heldout3/" in tuning and ":(exclude)tests/fixtures/eval/heldout/" in tuning
    third = kaggle_bundle.pathspecs({"heldout": "heldout3"})
    assert ":(exclude)tests/fixtures/eval/heldout3/" not in third and ":(exclude)tests/fixtures/eval/heldout2/" in third


def test_a_backup_kaggle_unpacked_into_a_folder_restores_and_pulls_too(tmp_path, kaggle_env):
    cli, store = kaggle_env
    first = make_code(tmp_path, "s1")
    run_driver(tmp_path, cli, store, first, tmp_path / "none", delay=0.01)
    slug = driver.chunk_slug("council-runs", "eval-x", 202)
    unpacked = tmp_path / "input" / slug / slug
    unpacked.mkdir(parents=True)
    with tarfile.open(store / slug / f"{slug}.tar.gz") as tf:
        tf.extractall(unpacked, filter="data")
    second = make_code(tmp_path, "s2")
    assert driver.restore(tmp_path / "input", slug, second / "runs" / "eval-x", 202) == 4
    mac = make_code(tmp_path, "mac") / "runs" / "eval-x"
    assert kaggle_pull.merge(unpacked, mac, 202) == (4, 0)


def test_held_out_set_3_is_never_bundled():
    assert kaggle_bundle.check_plan({"heldout": "heldout3", "jobs": [{"name": "a", "file": "x.md"}]})
    assert not kaggle_bundle.check_plan({"heldout": "heldout2", "jobs": [{"name": "a", "file": "x.md"}]})


def test_plans_name_their_pieces_folder_however_they_record_the_set():
    job = {"fixture": "faq"}
    assert kaggle_bundle.fixture_prefix({"heldout": "heldout4"}, job) == "tests/fixtures/eval/heldout4/faq/"
    assert kaggle_bundle.fixture_prefix({"heldout": True}, job) == "tests/fixtures/eval/heldout/faq/"
    assert kaggle_bundle.fixture_prefix({"heldout": False, "tuning": "tuning-v2"}, job) == "tests/fixtures/eval/tuning-v2/faq/"
    assert kaggle_bundle.fixture_prefix({}, job) == "tests/fixtures/eval/faq/"
    assert kaggle_bundle.heldout({"heldout": False}) is None and kaggle_bundle.heldout({"heldout": True}) == "heldout"


def test_a_slug_too_long_for_kaggle_is_refused_rather_than_cut():
    assert driver.chunk_slug("council-runs", "eval-2026-12-06-2", 303) == "council-runs-eval-2026-12-06-2-s303"
    with pytest.raises(SystemExit):
        driver.chunk_slug("council-runs", "eval-2026-12-06-a-very-long-arm-name", 101)


def test_the_kept_held_out_folder_is_not_a_leak_but_the_others_are():
    names = ["tests/fixtures/eval/heldout4", "tests/fixtures/eval/heldout4/faq/clean.html",
             "tests/fixtures/eval/heldout3", "tests/fixtures/eval/heldout3/agm/flawed.docx",
             "tests/fixtures/eval/heldout40", "tests/fixtures/eval/heldout40/x.md",
             "tests/fixtures/eval/heldout4/keys/x.yaml", "private/eval/keys/heldout4/faq.yaml", "runs/x/eval.json"]
    assert kaggle_bundle.leaks(names, "heldout4") == names[2:]
    assert kaggle_bundle.leaks(["tests/fixtures/eval/heldout4"], None) == ["tests/fixtures/eval/heldout4"]


def test_a_lane_ended_by_sigterm_still_writes_its_last_archive(tmp_path, kaggle_env):
    cli, store = kaggle_env
    code = make_code(tmp_path, "t")
    staging = tmp_path / "push-t"
    cmd = [sys.executable, str(ROOT / "kaggle" / "driver.py"), "--code", str(code), "--eval", "eval-x",
           "--seed", "202", "--user", "me", "--inputs", str(tmp_path / "none"), "--staging", str(staging),
           "--every", "60", "--kaggle", str(cli), "--no-upload",
           "--command", f"{sys.executable} {tmp_path / 'sim_council.py'} {code / 'runs' / 'eval-x'} 202 0.4"]
    p = subprocess.Popen(cmd, env={**os.environ, "FAKE_KAGGLE_STORE": str(store)}, stdout=subprocess.PIPE,
                         stderr=subprocess.STDOUT, text=True, start_new_session=True)
    ran = code / "runs" / "ran.txt"
    deadline = time.time() + 30
    while time.time() < deadline and not (ran.exists() and ran.read_text().strip()):
        time.sleep(0.02)
    os.killpg(p.pid, signal.SIGTERM)
    out, _ = p.communicate(timeout=30)
    assert p.returncode == 143, out
    slug = driver.chunk_slug("council-runs", "eval-x", 202)
    finished = set(ran.read_text().split())
    with tarfile.open(staging / slug / f"{slug}.tar.gz") as tf:
        saved = {m.name.split("/")[0] for m in tf.getmembers() if m.name.endswith("run.json")}
    assert finished and saved == finished, "the push every 60 s never ran; only the final one could save these"


def test_restore_takes_the_attached_copy_with_the_most_runs_tarball_or_folder(tmp_path):
    slug = driver.chunk_slug("council-runs", "eval-x", 202)
    names = [f"p{i}-flawed-s202" for i in range(4)]

    def copy_with(folder: Path, n: int) -> Path:
        folder.mkdir(parents=True)
        (folder / "eval.json").write_text("{}")
        for name in names[:n]:
            (folder / name).mkdir()
            (folder / name / "run.json").write_text(json.dumps({"status": "done"}))
        return folder

    inputs = tmp_path / "input"
    older = copy_with(tmp_path / "older", 1)
    (inputs / "a-output" / "push" / slug).mkdir(parents=True)
    with tarfile.open(inputs / "a-output" / "push" / slug / f"{slug}.tar.gz", "w:gz") as tf:
        for child in older.iterdir():
            tf.add(child, arcname=child.name)
    copy_with(inputs / "b-dataset" / slug, 3)
    code = make_code(tmp_path, "s")
    assert driver.restore(inputs, slug, code / "runs" / "eval-x", 202) == 3


def test_a_pinned_set_and_its_dataset_take_only_the_pinned_commit():
    commit, slug = kaggle_bundle.PINNED["heldout4"]
    later = "f" * 40
    assert kaggle_bundle.pin_problem("heldout4", commit, slug) is None
    assert "pinned to" in kaggle_bundle.pin_problem("heldout4", later, "other-slug")
    assert "another --slug" in kaggle_bundle.pin_problem(None, later, slug)
    assert kaggle_bundle.pin_problem(None, later, "council-code-tuning") is None
    assert kaggle_bundle.pin_problem("heldout4", commit, "another-slug") is None
    assert "another --slug" in kaggle_bundle.pin_problem(None, later, slug.upper())
    nb = json.loads((ROOT / "kaggle" / "council-eval.ipynb").read_text())
    assert 'BUNDLE_COMMIT = ""' in "".join(nb["cells"][1]["source"])


def test_the_driver_counts_a_failed_panel_as_finished(tmp_path):
    from council import eval as ev
    run = tmp_path / "x-flawed-s101"
    ev.write_panel_failed(run, {"error": "no panel"})
    assert driver.done(run) and driver.runs_in(tmp_path) == 1
    assert driver.PANEL_FAILED == ev.PANEL_FAILED
    assert not (run / (ev.PANEL_FAILED + ".part")).exists()


def test_pull_leaves_out_runs_that_ran_against_the_plans_round_one_setting(tmp_path, kaggle_env, capsys):
    cli, store = kaggle_env
    run_driver(tmp_path, cli, store, make_code(tmp_path, "s1"), tmp_path / "none", delay=0.01)
    slug = driver.chunk_slug("council-runs", "eval-x", 202)
    unpacked = tmp_path / "unpacked"
    unpacked.mkdir()
    with tarfile.open(store / slug / f"{slug}.tar.gz") as tf:
        tf.extractall(unpacked, filter="data")
    mac = make_code(tmp_path, "mac") / "runs" / "eval-x"
    plan = json.loads((mac / "eval.json").read_text())
    plan["round_one"] = True
    (mac / "eval.json").write_text(json.dumps(plan))
    assert kaggle_pull.merge(unpacked, mac, 202) == (0, 0)
    assert "left out 4 runs that ran against the plan (settings or seed scheme)" in capsys.readouterr().err


def test_a_session_does_not_restore_runs_that_ran_against_the_plans_round_one_setting(tmp_path, kaggle_env, capsys):
    cli, store = kaggle_env
    run_driver(tmp_path, cli, store, make_code(tmp_path, "s1"), tmp_path / "none", delay=0.01)
    slug = driver.chunk_slug("council-runs", "eval-x", 202)
    second = make_code(tmp_path, "s2") / "runs" / "eval-x"
    plan = json.loads((second / "eval.json").read_text())
    plan["round_one"] = True
    (second / "eval.json").write_text(json.dumps(plan))
    assert driver.restore(store, slug, second, 202) == 0
    assert capsys.readouterr().out.count("ran against the plan (settings or seed scheme)") == 4
    assert not any((second / name).exists() for name in driver.chunk_jobs(second, 202))
    assert not (second.parent / f".restore-{slug}").exists()


def test_a_session_restores_round_one_runs_under_a_round_one_plan(tmp_path, kaggle_env):
    cli, store = kaggle_env
    run_driver(tmp_path, cli, store, make_code(tmp_path, "s1"), tmp_path / "none", delay=0.01)
    slug = driver.chunk_slug("council-runs", "eval-x", 202)
    unpacked = tmp_path / "input" / slug / slug
    unpacked.mkdir(parents=True)
    with tarfile.open(store / slug / f"{slug}.tar.gz") as tf:
        tf.extractall(unpacked, filter="data")
    for run in unpacked.glob("*/run.json"):
        run.write_text(json.dumps({**json.loads(run.read_text()), "round_one_only": True}))
    second = make_code(tmp_path, "s2") / "runs" / "eval-x"
    plan = json.loads((second / "eval.json").read_text())
    plan["round_one"] = True
    (second / "eval.json").write_text(json.dumps(plan))
    assert driver.restore(tmp_path / "input", slug, second, 202) == 4



def test_a_session_does_not_restore_runs_made_with_another_seed_scheme(tmp_path, kaggle_env, capsys):
    cli, store = kaggle_env
    run_driver(tmp_path, cli, store, make_code(tmp_path, "s1"), tmp_path / "none", delay=0.01)
    slug = driver.chunk_slug("council-runs", "eval-x", 202)
    second = make_code(tmp_path, "s2") / "runs" / "eval-x"
    plan = json.loads((second / "eval.json").read_text())
    plan["round1_seeds"] = "card"
    (second / "eval.json").write_text(json.dumps(plan))
    assert driver.restore(store, slug, second, 202) == 0


def test_a_plan_made_on_code_the_bundle_lacks_is_not_bundled(tmp_path, monkeypatch):
    plans = tmp_path / "runs" / "eval-x"
    plans.mkdir(parents=True)
    (plans / "eval.json").write_text(json.dumps({"jobs": [{"name": "a", "file": "x.md", "seed": 1}],
                                                 "code": {"commit": "0" * 40, "dirty": False}}))
    monkeypatch.setattr(kaggle_bundle, "ROOT", tmp_path)
    monkeypatch.setattr(kaggle_bundle, "pin_problem", lambda *a: None)
    with pytest.raises(SystemExit, match="the bundled commit doesn't contain"):
        kaggle_bundle.build(["eval-x"], "someone", tmp_path / "out", "council-code")


def test_the_drivers_copy_of_the_plan_rule_matches_the_councils():
    from council import provenance
    for run_one, plan_one, run_seeds, plan_seeds in itertools.product((None, True), (None, True),
                                                                       (None, "card"), (None, "card")):
        meta = {k: v for k, v in (("round_one_only", run_one), ("round1_seeds", run_seeds)) if v}
        plan = {k: v for k, v in (("round_one", plan_one), ("round1_seeds", plan_seeds)) if v}
        assert bool(provenance.against_plan(meta, plan)) == driver.against_plan(meta, plan)
    metas = [{}, {"cross_review": False}, {"cross_cap": 2}, {"no_map": True}, {"seats": [{"shape": "open8"}]},
             {"seats": [{"shape": "critic"}, {"shape": "advocate"}]}, {"reused": {"from": "eval-a/x"}}]
    plans = [{}, {"cross_cap": 0}, {"cross_cap": 2}, {"cross_cap": 4}, {"no_map": True}, {"findings": 8},
             {"reuse": {"from": "eval-a", "stage": "facts"}}, {"reuse": {"from": "eval-b", "stage": "facts"}}]
    agree = [(bool(provenance.against_plan(m, p)), driver.against_plan(m, p)) for m in metas for p in plans]
    assert all(a == b for a, b in agree) and {a for a, _ in agree} == {True, False}


def test_a_pinned_bundle_refuses_a_plan_made_on_newer_code():
    cells = json.loads((ROOT / "kaggle" / "council-eval.ipynb").read_text())["cells"]
    assert "planned on newer code than the pinned bundle" in "".join("".join(c["source"]) for c in cells)


def test_a_bundle_needs_the_eval_whose_answers_a_plan_reuses(tmp_path, monkeypatch):
    for name, extra in (("eval-a", {}), ("eval-b", {"reuse": {"from": "eval-a", "stage": "round1"}})):
        (tmp_path / "runs" / name).mkdir(parents=True)
        (tmp_path / "runs" / name / "eval.json").write_text(json.dumps(
            {"jobs": [{"name": "a", "file": "x.md", "seed": 1}], **extra}))
    monkeypatch.setattr(kaggle_bundle, "ROOT", tmp_path)
    with pytest.raises(SystemExit, match="isn't in this bundle"):
        kaggle_bundle.build(["eval-b"], "someone", tmp_path / "out", "council-code")


def test_a_lane_runs_the_source_before_the_evals_that_reuse_it():
    plans = {"a": {}, "b": {"reuse": {"from": "a", "stage": "round1"}}}
    assert driver.reuse_order({0: [("a", 1), ("b", 1)]}, plans) is None
    for lanes in ({0: [("b", 1), ("a", 1)]}, {0: [("a", 1)], 1: [("b", 1)]}, {0: [("a", 2), ("b", 1)]}, {0: [("b", 1)]}):
        assert "must come before it" in driver.reuse_order(lanes, plans)


def test_the_gate_stops_a_session_whose_open_lists_dont_work(tmp_path):
    run = tmp_path / "x-s1"
    (run / "round1").mkdir(parents=True)
    (tmp_path / "eval.json").write_text(json.dumps({"findings": 12, "jobs": [{"name": "x-s1", "seed": 1}]}))

    def write(sizes, status="done", cut=False):
        (run / "run.json").write_text(json.dumps({"status": status, "stages": {"chairman": {"work_cut": cut}}}))
        for i, n in enumerate(sizes):
            (run / "round1" / f"{i}.json").write_text(json.dumps(
                {"result": {"content": {f"point_{k}": {} for k in range(1, n + 1)}}}))

    write([12, 7])
    assert driver.gate_problem(tmp_path, 1) is None
    write([12, 12])
    assert "stop early" in driver.gate_problem(tmp_path, 1)
    write([12, 7], cut=True)
    assert "cut" in driver.gate_problem(tmp_path, 1)
    write([1, 1])
    assert "more than one point" in driver.gate_problem(tmp_path, 1)
    write([12, 7])
    (run / "run.json").write_text(json.dumps({"status": "done", "stages": {}}))
    assert "no chairman" in driver.gate_problem(tmp_path, 1)
    write([12, 7], status="incomplete")
    assert "didn't finish" in driver.gate_problem(tmp_path, 1)


def test_a_cell_is_kept_only_while_its_source_holds_the_same_answers(tmp_path, capsys):
    """A source that ran again in a later session answers differently, and its record still looks right."""
    def run(root: Path, name: str, answer: str, reused: str | None = None) -> Path:
        d = root / name / "x-s1"
        (d / "round1").mkdir(parents=True, exist_ok=True)
        (d / "round1" / "a.json").write_text(answer)
        (d / "run.json").write_text(json.dumps({"status": "done", **({"reused": {"from": reused}} if reused else {})}))
        return d
    jobs = [{"name": "x-s1", "seed": 1}]
    cell = {"jobs": jobs, "reuse": {"from": "eval-a", "stage": "round1"}}
    runs, inputs = tmp_path / "runs", tmp_path / "inputs"
    slug = driver.chunk_slug("council-runs", "eval-b", 1)
    run(inputs, slug, "first", reused="eval-a/x-s1")
    (inputs / slug / "eval.json").write_text(json.dumps(cell))
    (runs / "eval-b").mkdir(parents=True)
    (runs / "eval-b" / "eval.json").write_text(json.dumps(cell))

    with pytest.raises(SystemExit, match="isn't here"):
        kaggle_pull.merge(inputs / slug, runs / "eval-b", 1)
    run(runs, "eval-a", "second")
    (runs / "eval-a" / "eval.json").write_text(json.dumps({"jobs": jobs}))
    assert kaggle_pull.merge(inputs / slug, runs / "eval-b", 1) == (0, 0)
    assert driver.restore(inputs, slug, runs / "eval-b", 1) == 0
    assert "aren't those of eval-a" in capsys.readouterr().err

    run(runs, "eval-a", "first")
    assert driver.restore(inputs, slug, runs / "eval-b", 1) == 1

    run(runs, "eval-b", "older", reused="eval-a/x-s1")
    assert kaggle_pull.merge(inputs / slug, runs / "eval-b", 1) == (1, 0)
    assert (runs / "eval-b" / "x-s1" / "round1" / "a.json").read_text() == "first"
    run(runs, "eval-a", "third")
    kaggle_pull.merge(inputs / slug, runs / "eval-b", 1)
    assert "left out 1 runs" in capsys.readouterr().err
    shutil.rmtree(inputs / slug / "x-s1")
    kaggle_pull.merge(inputs / slug, runs / "eval-b", 1)
    assert "don't judge them: x-s1" in capsys.readouterr().err


def test_a_cells_saved_runs_need_their_sources_attached_too(tmp_path):
    plans = {"a": {}, "b": {"reuse": {"from": "a", "stage": "facts"}}}
    lanes = {0: [("a", 1), ("b", 1)]}
    assert driver.unattached_source(lanes, plans, tmp_path / "none") is None

    def save(name: str, runs: int):
        folder = tmp_path / f"council-runs-{name}-s1"
        (folder / "x-s1").mkdir(parents=True, exist_ok=True)
        (folder / "eval.json").write_text("{}")
        if runs:
            (folder / "x-s1" / "run.json").write_text("{}")
    save("b", 0)
    assert driver.unattached_source(lanes, plans, tmp_path) is None
    save("b", 1)
    assert "its source a doesn't" in driver.unattached_source(lanes, plans, tmp_path)
    save("a", 1)
    assert driver.unattached_source(lanes, plans, tmp_path) is None


def notebook_cells() -> list[str]:
    cells = json.loads((ROOT / "kaggle" / "council-eval.ipynb").read_text())["cells"]
    return ["".join(c["source"]) for c in cells if c["cell_type"] == "code"]


def test_every_step_of_the_notebook_is_guarded_and_the_outputs_are_always_written(tmp_path, capsys):
    settings, *steps, outputs = notebook_cells()
    assert all(c.startswith('with step("') and c.splitlines()[1] == "    s.go()" for c in steps)
    ns: dict = {"FAILED": {}}
    exec(settings[settings.index("import traceback"):], ns)
    ns.update(SMOKE=False, EVALS=[], chunks=[("a", 1), ("b", 1)])
    ns["T"]["chunks"] = [{"eval": "a", "seed": 1, "exit": 0}]
    stopped = []
    ns["stop_servers"] = lambda: stopped.append(1)
    exec('with step("servers") as s:\n    s.go()\n    raise SystemExit("llama-server 0 exited")', ns)
    exec('with step("lanes") as s:\n    s.go()\n    stopped_too_late = True', ns)
    (tmp_path / "server-0.log").write_text("log")
    saved = tmp_path / "input" / "council-runs-b-s1.tar.gz"
    saved.parent.mkdir()
    saved.write_bytes(b"last session's runs")
    exec(outputs.replace("/kaggle/working", str(tmp_path)).replace("/kaggle/input", str(tmp_path / "input")), ns)
    assert (tmp_path / "carried" / "0" / saved.name).read_bytes() == saved.read_bytes()
    assert stopped == [1] and "stopped_too_late" not in ns
    assert json.loads((tmp_path / "out" / "RESULT.json").read_text()) == {
        "ok": False, "step": "servers", "error": "SystemExit: llama-server 0 exited", "gate": None, "unfinished": ["b s1"]}
    assert (tmp_path / "out" / "server-0.log").exists()
    assert "RESULT FAILED at servers" in capsys.readouterr().out


def test_a_failed_save_doesnt_end_the_saves_after_it(tmp_path, kaggle_env):
    cli, _ = kaggle_env
    pusher = driver.Pusher(str(cli), "me", "chunk", tmp_path, 1, tmp_path / "push", 0.01, upload=False)
    tries = []

    def push():
        tries.append(1)
        if len(tries) == 3:
            pusher.stop.set()
        raise OSError("disk full")
    pusher.push = push
    pusher.loop()
    assert len(tries) == 3


def test_nothing_is_loaded_before_the_memory_check():
    servers = next(c for c in notebook_cells() if c.startswith('with step("servers")'))
    assert servers.index("memory_check.require_room(") < servers.index("subprocess.Popen(serve(g)")


def test_the_memory_check_reads_the_command_serve_sh_makes(tmp_path, monkeypatch):
    import shlex

    import memory_check
    name = "Qwen3.5-9B-Q6_K.gguf"
    with open(tmp_path / name, "wb") as f:
        f.truncate(memory_check.PINS[name]["bytes"])
    r = subprocess.run(["bash", str(ROOT / "scripts" / "serve.sh"), "--dry-run", "--model", str(tmp_path / name), "--slots",
                        "4", "--port", "8081", "--", "-ngl", "99", "--load-mode", "none"], capture_output=True, text=True,
                       env={**os.environ, "XDG_STATE_HOME": str(tmp_path / "state")}, check=True)
    gpu, ram = memory_check.need(shlex.split(r.stdout))
    assert gpu == memory_check.PINS[name]["gpu"] and ram == round(memory_check.PINS[name]["bytes"] / memory_check.MIB) + 2048


def test_only_the_tuning_pieces_a_plan_runs_are_bundled():
    plans = [{"tuning": "tuning-v9", "jobs": [{"fixture": "a"}]}, {"tuning": "tuning-v9", "jobs": [{"fixture": "b"}]}]
    names = ["council/cli.py", "tests/fixtures/eval/readme/clean.md", "tests/fixtures/eval/tuning-v9",
             *(f"tests/fixtures/eval/tuning-v9/{x}/{f}" for x in "abc" for f in ("about.txt", "flawed.md")),
             "tests/fixtures/eval/tuning-v2/d/clean.md"]
    assert kaggle_bundle.unused_tuning(names, plans) == ["tests/fixtures/eval/tuning-v2/d/", "tests/fixtures/eval/tuning-v9/c/"]


def test_a_failure_while_writing_the_outputs_is_in_the_result(tmp_path, monkeypatch):
    settings, *_, outputs = notebook_cells()
    ns: dict = {}
    exec(settings[settings.index("import traceback"):], ns)
    ns.update(SMOKE=False, EVALS=[], chunks=[])
    (tmp_path / "server-0.log").write_text("log")

    def full(*_):
        raise OSError("disk full")
    monkeypatch.setattr(shutil, "copy", full)
    exec(outputs.replace("/kaggle/working", str(tmp_path)).replace("/kaggle/input", str(tmp_path / "input")), ns)
    result = json.loads((tmp_path / "out" / "RESULT.json").read_text())
    assert not result["ok"] and result["step"] == "outputs"


def test_tuning_pieces_leave_only_by_name_and_nothing_loose_goes_with_them():
    plans = [{"tuning": "tuning-v9", "jobs": [{"fixture": "a"}, {"fixture": "b"}]}, {"jobs": [{"fixture": "faq"}]}]
    assert kaggle_bundle.pieces_problem(plans, "b, a,") is None
    for allowed in (None, "a", "a,b,c"):
        assert kaggle_bundle.pieces_problem(plans, allowed)
    assert kaggle_bundle.pieces_problem([{"jobs": [{"fixture": "faq"}]}], None) is None
    top = "tests/fixtures/eval/tuning-v9"
    fine = ["tests/fixtures/eval", top, f"{top}/a", f"{top}/a/clean.md", f"{top}/b/about.txt"]
    loose = [f"{top}/notes.md", f"{top}/c", f"{top}/c/clean.md", "tests/fixtures/eval/tuning-v8"]
    assert kaggle_bundle.loose_tuning(fine + loose, plans) == loose
