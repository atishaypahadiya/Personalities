"""The judging overlay, run apart since compute_matched's modules have names other tests use."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

OVERLAY = Path(__file__).resolve().parents[1] / "evals" / "hybrid_tuning"
HEAD = "index\tpiece\tarm\tversion\tseed\tjob\teval\n"


def python(code: str, *args) -> str:
    r = subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {str(OVERLAY)!r})\n{code}", *map(str, args)],
                       capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return r.stdout


def test_only_gpt_oss_gets_longer_slots_and_the_total_stays():
    before, after = json.loads(python("""
import json, cells
a = cells.launch.pins(); cells.use_longer_slots(); print(json.dumps([a, cells.launch.pins()]))"""))
    assert before["gemma"] == after["gemma"]
    a, b = before["gpt-oss"], after["gpt-oss"]
    assert a["slots"] * a["ctx_per_slot"] == b["slots"] * b["ctx_per_slot"] and b["ctx_per_slot"] == 32768
    for k in ("serve", "argv"):
        assert [(x, y) for x, y in zip(a[k], b[k], strict=True) if x != y] == [("4", "3"), ("24576", "32768")]


def test_the_arms_and_clean_texts_come_from_beside_the_order_file(tmp_path):
    order = tmp_path / "order.tsv"
    order.write_text(HEAD + "1\ta\tb12\tflawed\t101\ta-flawed-s101\truns/e1\n2\ta\tb4\tflawed\t101\ta-flawed-s101\truns/e2\n")
    run = tmp_path / "runs" / "e1" / "a-flawed-s101"
    run.mkdir(parents=True)
    (run.parent / "eval.json").write_text(json.dumps({"jobs": [{"name": "a-flawed-s101", "fixture": "a", "version": "flawed"}]}))
    (run / "input.md").write_text("flawed")
    out = python("""
import sys
from pathlib import Path
import cells
order, root = Path(sys.argv[1]), Path(sys.argv[2])
cells.use_order(order)
rows = cells.common.read_order(order, unpinned=True)
print(cells.common.ARMS, cells.common.inputs_for(rows[0], rows, root))
(order.parent / "clean-inputs").mkdir()
(order.parent / "clean-inputs" / "a.md").write_text("clean")
print([p.read_text() for p in cells.common.inputs_for(rows[0], rows, root)])""", order, tmp_path)
    assert out.splitlines() == ["('b12', 'b4') None", "['clean', 'flawed']"]


SESSION = """
import json, sys, threading, types
from pathlib import Path
out, case = Path(sys.argv[1]), sys.argv[2]
judge = types.ModuleType("judge"); judge.items = lambda *a: ([], {}); sys.modules["judge"] = judge
import cells, kaggle_judge, kaggle_run as kr
kr.OUT = out
calls = []
def fetch(self, name):
    calls.append(f"fetch {name}")
    if case == "download" and name == "gemma": raise RuntimeError("download failed")
def judged(self, name):
    calls.append(f"judge {name}")
    if case == "judge" and name == "gpt-oss": raise RuntimeError("server exited")
    if case == "time":
        self.over.wait(5); raise kr.Stopped
    self.times[name] = 1
kr.Session.fetch, kr.Session.judge = fetch, judged
kr.launch.frozen = lambda: None
kr.launch.would_run = lambda name: [name]
cells.common.check = lambda _: None
def llama():
    if case == "setup": raise SystemExit("no llama-server attached")
kr.use_llama_server = llama
def save():
    if case == "save": raise OSError("disk full")
kr.save = save
kr.smi = lambda *a: ["Tesla T4"] * 2
kr.restore, kr.drop_cut_runs, kr.save = lambda: 0, lambda items: 0, kr.save
def room(servers):
    calls.append("memory " + str(sorted(servers)))
    if case == "memory": raise kaggle_judge.memory_check.WontFit("won't fit")
    return "fits"
kaggle_judge.memory_check.require_room = room
kaggle_judge.memory_check.free_ram = lambda: 9000
sys.argv = ["x", "--order", str(out / "order.tsv"), "--keys", str(out), "--hours", "0.0001" if case == "time" else "1"]
try:
    kaggle_judge.main()
except (SystemExit, OSError):
    calls.append("raised")
(out / "calls.json").write_text(json.dumps(calls))
"""


@pytest.mark.parametrize("case, ok, step, unfinished", [
    ("fine", True, None, []), ("download", False, "fetch gemma", []), ("memory", False, "memory", []),
    ("judge", False, "judge gpt-oss", []), ("time", True, None, ["judge gemma", "judge gpt-oss"])])
def test_a_session_says_what_failed_and_loads_nothing_that_does_not_fit(tmp_path, case, ok, step, unfinished):
    (tmp_path / "order.tsv").write_text(HEAD + "1\ta\tb12\tflawed\t101\ta-flawed-s101\truns/e1\n")
    python(SESSION, tmp_path, case)
    said = json.loads((tmp_path / "RESULT.json").read_text())
    calls = json.loads((tmp_path / "calls.json").read_text())
    assert (said["ok"], said.get("step"), sorted(said["unfinished"])) == (ok, step, unfinished)
    loaded = [c for c in calls if c.startswith("judge")]
    assert bool(loaded) == (case not in ("download", "memory"))
    if loaded:
        assert calls.index("memory [0, 1]") < calls.index(loaded[0])


def ranked(cells: dict[str, tuple]) -> list:
    """The finalists for {cell: (recall, lone, lone with notes, tokens)} beside a base and plain every cell can beat."""
    table = {"four-full": (0.1, 0.5, 0.5, 100), "plain-12": (0.1, 0.1, 0.1, 100), "plain-16": (0.1, 0.1, 0.1, 130), **cells}
    table = {c: dict(zip(("recall", "lone", "lone_notes", "tokens"), v)) for c, v in table.items()}
    return json.loads(python("import json, sys, rank\nprint(json.dumps(rank.finalists(json.loads(sys.argv[1]), 'plain-12')))",
                             json.dumps(table)))


def test_places_are_filled_one_at_a_time_so_close_recalls_cannot_go_round_in_a_circle():
    cells = {"open8-none": (0.50, 0.2, 0.2, 100), "open8-half": (0.48, 0.3, 0.3, 100), "open12-none": (0.46, 0.4, 0.4, 100)}
    assert ranked(cells)[1] == ["open8-half", "open8-none", "open12-none"]


def test_a_third_goes_through_only_within_five_points_of_the_second():
    cells = {"open8-none": (0.60, 0.4, 0.4, 100), "open8-half": (0.50, 0.3, 0.3, 100)}
    assert len(ranked({**cells, "open4-full": (0.45, 0.2, 0.2, 100)})[1]) == 3
    assert ranked({**cells, "open4-full": (0.449, 0.2, 0.2, 100)})[1] == ["open8-none", "open8-half"]


def test_ties_fall_to_notes_then_tokens_then_fewer_points_then_less_cross_review():
    def first(a, b):
        return ranked({"open12-half": (0.5, 0.3, *a), "open8-none": (0.5, 0.3, *b)})[1][0]
    assert first((0.4, 100), (0.3, 90)) == "open12-half"
    assert first((0.3, 90), (0.3, 100)) == "open12-half"
    assert first((0.3, 100), (0.3, 100)) == "open8-none"
    assert ranked({"open8-half": (0.5, 0.3, 0.3, 100), "open8-none": (0.5, 0.3, 0.3, 100)})[1][0] == "open8-none"


def test_a_cell_must_beat_todays_recall_and_plains_lone_share_within_the_token_cap():
    assert ranked({"open8-none": (0.1, 0.9, 0.9, 50), "open8-half": (0.9, 0.1, 0.9, 50),
                   "open12-none": (0.9, 0.9, 0.9, 115.1)}) == [[], []]
    assert ranked({"open8-none": (0.2, 0.2, 0.2, 115)})[1] == ["open8-none"]
    # A recall equal to today's, but for how the mean was rounded, isn't above it.
    assert ranked({"open8-none": (0.1 + 1e-16 * 2, 0.9, 0.9, 50)}) == [[], []]


def test_the_reference_plain_is_the_closer_in_tokens_and_a_tie_goes_to_12():
    out = python("""import rank
print([rank.reference({"four-full": 100, "plain-12": a, "plain-16": b}) for a, b in ((90, 110), (80, 110), (95, 120))])""")
    assert out.strip() == "['plain-12', 'plain-16', 'plain-12']"


def test_each_judged_line_is_traced_to_the_seat_that_wrote_it():
    out = python("""
import rank
run = {"meta": {"seats": [{"id": s, "name": s.upper() + "x"} for s in ("aa", "bb")], "labels": {}}, "work": "", "map": None,
       "round1": {s: {"a": {"quote": "", "point": f"{s} one"}, "b": {"quote": "", "point": f"{s} two"}} for s in ("bb", "aa")},
       "cross": {"bb": {"missed": [{"quote": "", "point": "bb note"}], "wrong": []}}}
rank.common.name_patterns = lambda run: []
n, seats = rank.common.numbered(run, 7), rank.line_seats(run, 7)
print(len(seats) == n["n"] == 5 and all(line.startswith(s) for s, line in zip(seats, n["lines"])))
two = [i + 1 for i, s in enumerate(seats) if s == "aa"]
print(rank.one_seat({"x": {"points": two[:1]}, "y": {"points": two[1:]}}, n["records"], seats),
      rank.one_seat({"x": {"points": [1, 2, 3, 4, 5]}}, n["records"], seats))""")
    assert out.split() == ["True", "True", "False"]


@pytest.mark.parametrize("case, step, error", [("setup", "setup", "SystemExit: no llama-server attached"),
                                               ("save", "saving the labels", "OSError: disk full")])
def test_an_error_outside_the_judges_is_named_too(tmp_path, case, step, error):
    (tmp_path / "order.tsv").write_text(HEAD + "1\ta\tb12\tflawed\t101\ta-flawed-s101\truns/e1\n")
    python(SESSION, tmp_path, case)
    said = json.loads((tmp_path / "RESULT.json").read_text())
    assert (said["ok"], said["step"], said["error"]) == (False, step, error)
    assert json.loads((tmp_path / "calls.json").read_text())[-1] == "raised"
