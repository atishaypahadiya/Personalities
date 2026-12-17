"""Round two's overlay, run apart since compute_matched's modules have names other tests use. A stand-in for set 5's
analysis module keeps these runnable without the private judging files."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

OVERLAY = Path(__file__).resolve().parents[1] / "evals" / "hybrid_tuning"
HEAD = "index\tpiece\tarm\tversion\tseed\tjob\teval\n"
STAND_IN = """
import sys, types
analysis = types.ModuleType("analysis")
analysis.JUDGES = ("g", "o")
analysis.raised = lambda g, variant, lists, rk: g["raised"]
sys.modules["analysis"] = analysis
"""


def python(code: str, *args) -> str:
    r = subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {str(OVERLAY)!r})\n{STAND_IN}\n{code}",
                        *map(str, args)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 0, r.stderr
    return r.stdout


def test_a_judge_raises_an_item_only_when_both_its_passes_do_and_either_pass_is_reported_apart():
    out = python("""
import json, round2
use = [{"arm": "a", "job": "r", "piece": "p", "version": "flawed", "flaws": ["f1", "f2", "f3"]}]
lab = lambda **by: {("a", "r", f): {j: {"raised": v} for j, v in js.items()} for f, js in by.items()}
labs = {1: lab(f1={"g": True, "o": True}, f2={"g": True, "o": True}, f3={"g": True, "o": True}),
        2: lab(f1={"g": True, "o": True}, f2={"g": False, "o": True}, f3={"g": True})}
ps = {1: {"lists": {}}, 2: {"lists": {}}}
print(json.dumps({h: [(x["flaw"], x["state"], x["label"]) for x in round2.item_rows(use, labs, ps, "primary", h)]
                  for h in round2.HOWS}))""")
    got = json.loads(out)
    assert got["both"] == [["f1", "agreed", True], ["f2", "split", None], ["f3", "unlabelled", None]]
    assert got["either"] == [["f1", "agreed", True], ["f2", "agreed", True], ["f3", "unlabelled", None]]


def test_the_passes_use_the_two_seeds_and_scoring_goes_back_to_set_fives():
    out = python("""
import round2
round2.use_pass(2); a = round2.common.SEED
round2.use_pass(1); print(a, round2.common.SEED)""")
    assert out.split() == ["20261215", "20261209"]


RUN = """
run = {"meta": {"seats": [{"id": s, "name": s.upper() + "x"} for s in ("aa", "bb")], "labels": {"A": "aa", "B": "bb"}},
       "work": "", "round1": {s: {f"point_{k}": {"quote": "", "point": f"{s} p{k}"} for k in (1, 2)} for s in ("bb", "aa")},
       "cross": {"bb": {"missed": [{"quote": "", "point": "bb note"}], "wrong": [{"quote": "", "point": "bb says no"}]}},
       "map": {"singletons": [{"quote": "", "point": "map one", "ids": ["A-point-1"]},
                              {"quote": "", "point": "map both", "ids": ["A-point-2", "B-point-1"]},
                              {"quote": "", "point": "map wrong", "ids": ["B-n2"]}]}}
round2.common.name_patterns = lambda run: []
round2.cells.trace_plain16()
"""


def test_each_line_is_traced_to_its_seat_in_each_passes_own_order_and_map_lines_have_none():
    out = python("import round2\n" + RUN + """
ok = []
for n in (1, 2):
    round2.use_pass(n)
    num, seats = round2.common.numbered(run, 7), round2.line_seats(run, 7)
    ok.append(len(seats) == num["n"] == 9 and all((s is None) == (k == "map") for s, k in zip(seats, num["kinds"]))
              and all(line.startswith(s) for s, line in zip(seats, num["lines"]) if s))
print(ok)""")
    assert out.strip() == "[True, True]"


def test_a_find_is_one_seat_only_when_every_counting_line_cited_in_either_pass_traces_to_one_seat():
    out = python("import round2\n" + RUN + """
ps = {}
for n in (1, 2):
    round2.use_pass(n)
    num = round2.common.numbered(run, 7)
    ps[n] = {"lists": {("a", "r"): (num["records"], round2.common.targets(run))}, "loaded": {("a", "r"): run},
             "seats": {("a", "r"): round2.line_seats(run, 7)}, "texts": {("a", "r"): num["lines"]}}
def at(n, text):
    return ps[n]["texts"][("a", "r")].index(text) + 1
def find(**cites):
    labs = {n: {("a", "r", "f"): {"g": {"points": [at(n, t) for t in cites.get(f"p{n}", [])]}}} for n in (1, 2)}
    return round2.seats_behind(labs, ps, ("a", "r", "f"))
print(sorted(find(p1=["aa p1"], p2=["map one"])), sorted(find(p1=["aa p1"], p2=["bb note"])),
      sorted(find(p1=["map both"])), sorted(find(p2=["aa p2", "map wrong", "bb says no"])))""")
    assert out.split("] ") == ["['aa'", "['aa', 'bb'", "['aa', 'bb'", "['aa']\n"]


def runs(base: dict, plain: dict) -> str:
    """Clean seed-101 runs of today's council and plain-16: {piece: (input tokens, tokens a run)}."""
    out = [{"arm": a, "piece": p, "version": "clean", "seed": "101", "original_tokens": n, "stats": {"tokens": t}}
           for a, table in (("four-full", base), ("plain-16", plain)) for p, (n, t) in table.items()]
    out.append({"arm": "plain-16", "piece": "x", "version": "flawed", "seed": "101", "original_tokens": 1,
                "stats": {"tokens": 10 ** 6}})
    return json.dumps(out)


@pytest.mark.parametrize("plain, matched, per_band", [((100, 100), True, False), ((109, 91), True, True),
                                                      ((111, 105), False, False), ((100, 89), False, True)])
def test_plain_is_cost_matched_only_inside_the_band_on_the_shorter_and_the_longer_pieces(plain, matched, per_band):
    base = {"s1": (10, 100), "s2": (11, 100), "l1": (20, 100), "l2": (21, 100)}
    short, long = plain
    table = {"s1": (10, short), "s2": (11, short), "l1": (20, long), "l2": (21, long)}
    out = json.loads(python("import json, sys, round2\nprint(json.dumps(round2.cost_match(json.loads(sys.argv[1]), n_pieces=4)))",
                            runs(base, table)))
    assert (out["matched"], out["per_band_n_for_confirming_set"]) == (matched, per_band)
    assert out["shorter"]["input_tokens"] == [10, 11] and round(out["shorter"]["ratio"], 2) == short / 100


def test_the_cost_match_refuses_when_a_piece_size_or_a_bands_runs_are_missing():
    base = {"s1": (10, 100), "s2": (11, 100), "l1": (20, 100), "l2": (21, 100)}
    code = "import json, sys, round2\nround2.cost_match(json.loads(sys.argv[1]), n_pieces=4)"
    for drop in ("four-full", "both"):
        rs = json.loads(runs(base, base))
        rs = [r for r in rs if not (r["piece"] == "s1" and (drop == "both" or r["arm"] == drop))]
        r = subprocess.run([sys.executable, "-c", f"import sys; sys.path.insert(0, {str(OVERLAY)!r})\n{STAND_IN}\n{code}",
                            json.dumps(rs)], capture_output=True, text=True, timeout=60)
        assert r.returncode != 0 and ("lacks clean seed-101 runs" in r.stderr if drop == "four-full"
                                      else "input size of 1 pieces is unknown" in r.stderr)


def test_setup_gives_gpt_oss_its_longer_slots_and_names_plain_points_13_to_16(tmp_path):
    (tmp_path / "o").write_text(HEAD + "1\ta\topen8-none\tflawed\t101\ta-flawed-s101\truns/e1\n")
    out = json.loads(python("""
import json, sys, round2
from pathlib import Path
round2.setup(Path(sys.argv[1]))
from council.prompts import LABELS
print(json.dumps([round2.cells.launch.pins()["gpt-oss"]["ctx_per_slot"], "point_16" in LABELS, round2.common.ARMS]))""",
                            tmp_path / "o"))
    assert out == [32768, True, ["open8-none"]]


def decided(recall_lo, lone_lo, fa, tokens, matched=True) -> dict:
    f = {"paired": {"recall_vs_today": {"ci95": [recall_lo, 0.5]}, "lone_vs_plain": {"ci95": [lone_lo, 0.5]}},
         "arms": {"open8-none": {"both": {"false_alarms_per_clean_run": {"mean": fa}}},
                  "four-full": {"both": {"false_alarms_per_clean_run": {"mean": 1.0}}}}}
    code = "import json, sys, round2\nprint(json.dumps(round2.decide(*map(json.loads, sys.argv[1:]))))"
    return json.loads(python(code, json.dumps(f), json.dumps({"matched": matched}),
                             json.dumps({"open8-none": tokens, "four-full": 100, "plain-16": 100})))


@pytest.mark.parametrize("args, wins", [((0.01, 0.01, 1.0, 115), True), ((0.0, 0.01, 0.5, 100), False),
                                        ((0.01, -0.01, 0.5, 100), False), ((0.01, 0.01, 1.01, 100), False),
                                        ((0.01, 0.01, 0.5, 116), False)])
def test_the_finalist_wins_only_on_both_lower_bounds_no_more_false_alarms_and_the_token_cap(args, wins):
    assert decided(*args)["wins"] is wins


def test_without_the_cost_match_no_claim_is_made_against_plain():
    d = decided(0.1, 0.1, 0.5, 100, matched=False)
    assert d["wins"] is False and "no claim against plain" in d["result"]


SESSION = """
import json, sys, types
from pathlib import Path
out, case = Path(sys.argv[1]), sys.argv[2]
judge = types.ModuleType("judge"); judge.items = lambda *a: ([], {}); sys.modules["judge"] = judge
import cells, kaggle_judge2, kaggle_run as kr
kr.OUT, kr.JUDGED, kr.INPUT = out, out / "judged", out / "input"
calls = []
def step(self, kr_, name, script, *args):
    which, inner = script.split(":")
    folder = args[args.index("--out") + 1].rsplit("/", 1)[1] if "--out" in args else ""
    calls.append(" ".join([name, which, inner, *[a for a in args if a in ("--size", "served", "draw", "size", "label", "report")], folder]))
    if case == "judge" and name == "gpt-oss" and which == "2": return 1
    if case in ("left", "any") and name == "gemma" and which == "1" and inner == "judge.py" and "--size" not in args:
        return 3
    return 0
kaggle_judge2.run_step = step
kr.Session.fetch = lambda self, name: calls.append(f"fetch {name}")
kr.Session.serve = lambda self, name: types.SimpleNamespace(poll=lambda: 0)
kr.Session.stop = lambda self, p: None
kr.launch.frozen = lambda: None
kr.launch.would_run = lambda name: [name]
kr.launch.url = lambda name: f"http://{name}"
cells.common.check = lambda _: None
kr.use_llama_server = lambda: None
kr.smi = lambda *a: ["Tesla T4"] * 2
kaggle_judge2.memory_check.require_room = lambda servers: calls.append("memory " + str(sorted(servers))) or "fits"
kaggle_judge2.memory_check.free_ram = lambda: 9000
sys.argv = ["x", "--order", str(out / "order.tsv"), "--keys", str(out), "--hours", "1"] + (["--allow-unlabelled"] if case == "any" else [])
try:
    kaggle_judge2.main()
except SystemExit:
    calls.append("raised")
(out / "calls.json").write_text(json.dumps(calls))
"""


def session(tmp_path, case):
    (tmp_path / "order.tsv").write_text(HEAD + "1\ta\topen8-none\tflawed\t101\ta-flawed-s101\truns/e1\n")
    python(SESSION, tmp_path, case)
    return json.loads((tmp_path / "RESULT.json").read_text()), json.loads((tmp_path / "calls.json").read_text())


def test_each_judge_labels_pass_one_then_pass_two_into_their_own_folders_then_phi_4_audits_both(tmp_path):
    said, calls = session(tmp_path, "fine")
    assert said["ok"] is True
    for j in ("gemma", "gpt-oss"):
        assert [c for c in calls if c.startswith(j)] == [
            f"{j} 1 launch.py served ", f"{j} 1 judge.py --size p1", f"{j} 1 judge.py p1",
            f"{j} 2 judge.py --size p2", f"{j} 2 judge.py p2"]
    audit = [c for c in calls if c.startswith("phi-4")]
    assert audit == ["phi-4 audit audit.py draw audit", "phi-4 1 launch.py served ", "phi-4 audit audit.py size audit",
                     "phi-4 audit audit.py label audit", "phi-4 audit audit.py report audit"]
    assert calls.index("memory [0, 1]") < calls.index("gemma 1 launch.py served ")
    assert max(calls.index(f"{j} 2 judge.py p2") for j in ("gemma", "gpt-oss")) < calls.index(audit[0])


def test_no_audit_is_drawn_unless_both_judges_finish_both_passes(tmp_path):
    said, calls = session(tmp_path, "judge")
    assert said["ok"] is False and said["step"] == "judge gpt-oss"
    assert not [c for c in calls if c.startswith("phi-4")]


def test_the_labels_of_both_passes_and_the_audit_are_saved_and_carried_on(tmp_path):
    out = python("""
import sys, kaggle_judge2, kaggle_run as kr
from pathlib import Path
t = Path(sys.argv[1])
kr.OUT, kr.JUDGED, kr.INPUT = t / "out", t / "judged", t / "input"
kr.OUT.mkdir()
for d, text in (("p1", "a\\n"), ("p2", "b\\nc\\npart"), ("audit", "s")):
    (kr.JUDGED / d).mkdir(parents=True)
    (kr.JUDGED / d / ("judge-x.jsonl" if d != "audit" else "audit-sample.json")).write_text(text)
kaggle_judge2.save(kr)
kr.INPUT.mkdir(); (kr.OUT / "labels.dat").rename(kr.INPUT / "labels.dat")
kr.JUDGED = t / "again"
print(kaggle_judge2.restore(kr), sorted(str(p.relative_to(kr.JUDGED)) for p in kr.JUDGED.rglob("*") if p.is_file()),
      (kr.JUDGED / "p2" / "judge-x.jsonl").read_text().count("\\n"))""", tmp_path)
    assert out.strip() == "3 ['audit/audit-sample.json', 'p1/judge-x.jsonl', 'p2/judge-x.jsonl'] 2"


@pytest.mark.parametrize("argv", [["3", "judge.py", "--order", "o"], ["1", "audit.py", "--order", "o"],
                                  ["audit", "judge.py", "--order", "o"]])
def test_only_round_twos_steps_run(argv, tmp_path):
    (tmp_path / "o").write_text(HEAD)
    r = subprocess.run([sys.executable, str(OVERLAY / "with_round2.py"), *argv], capture_output=True, text=True,
                       cwd=tmp_path, timeout=60)
    assert r.returncode != 0 and "isn't a step of round two" in r.stderr


@pytest.mark.parametrize("case, token", [("left", "audit"), ("any", "audit-any")])
def test_a_pass_with_items_left_after_every_retry_goes_on_to_the_next_and_reports_them_apart(tmp_path, case, token):
    said, calls = session(tmp_path, case)
    assert said["ok"] is True and said["left"] == {"gemma pass 1": "items left after 3 tries"}
    assert calls.count("gemma 1 judge.py p1") == 3 and "gemma 2 judge.py p2" in calls
    assert f"phi-4 {token} audit.py draw audit" in calls


def test_the_scorer_writes_its_figures_only_under_private(tmp_path):
    out = python("""
import sys, round2
from pathlib import Path
private = round2.common.MAIN / "private"
for p in (private / "x.json", private / "a" / "x.json", Path(sys.argv[1]) / "x.json"):
    try:
        round2.common.out_dir(p, False); print("ok")
    except SystemExit:
        print("refused")""", tmp_path)
    assert out.split() == ["ok", "ok", "refused"]


def test_on_the_mac_the_pins_lose_only_the_t4_flags_and_gpu_and_their_files_move_home():
    out = json.loads(python("""
import json, round2
from pathlib import Path
round2.cells.use_longer_slots()
kaggle = round2.cells.launch.pins()
round2.cells.use_mac()
print(json.dumps({"home": str(Path.home()), "kaggle": kaggle, "mac": round2.cells.launch.pins()}))"""))
    home, kaggle, mac = out["home"], out["kaggle"], out["mac"]
    assert set(mac) == set(kaggle) == {"gemma", "gpt-oss", "phi-4"}
    for name, pin in mac.items():
        want = {k: v for k, v in kaggle[name].items() if k != "gpu"}
        for key in ("serve", "argv"):
            args = " ".join(kaggle[name][key]).replace(" -ngl 99", "").replace(" --load-mode none", "")
            want[key] = args.replace("/root/", home + "/").split(" ")
        assert pin == want
        assert pin["argv"][pin["argv"].index("-m") + 1].startswith(home + "/models/")
    assert (mac["gpt-oss"]["slots"], mac["gpt-oss"]["ctx_per_slot"]) == (3, 32768)


def test_pieces_with_a_run_made_off_kaggle_are_found_by_the_model_path_each_run_records(tmp_path):
    use = []
    for piece, path in (("a", "/kaggle/input/x/Qwen.gguf"), ("b", str(Path.home() / "models/Qwen.gguf")),
                        ("c", "/kaggle/input/x/Qwen.gguf")):
        d = tmp_path / piece
        d.mkdir()
        (d / "run.json").write_text(json.dumps({"server": {"model_path": path}}))
        use.append({"piece": piece, "dir": str(d)})
    out = python("import json, sys, round2\nprint(json.dumps(sorted(round2.mac_pieces(json.loads(sys.argv[1])))))",
                 json.dumps(use))
    assert json.loads(out) == ["b"]


@pytest.mark.parametrize("argv", [["--mac", "3", "judge.py", "--order", "o"], ["--mac", "1", "audit.py", "--order", "o"]])
def test_the_mac_switch_still_runs_only_round_twos_steps(argv, tmp_path):
    (tmp_path / "o").write_text(HEAD)
    r = subprocess.run([sys.executable, str(OVERLAY / "with_round2.py"), *argv], capture_output=True, text=True,
                       cwd=tmp_path, timeout=60)
    assert r.returncode != 0 and "isn't a step of round two" in r.stderr
