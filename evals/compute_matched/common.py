"""Shared by the compute-matched test's judge, audit and analysis: the pinned private modules, the
order file, run validity, the drop rule and the numbered list the judges see.

  python -I -B common.py --check [--model PATH]   # the private modules' pins, and one model file's
  python -I -B common.py --busy ORDER_TSV          # exit 1 if a writer holds an eval folder the order names

Run with the main checkout's .venv.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import os
import importlib.util
import json
import random
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
FRONTIER_MANIFEST = REPO / "evals" / "frontier-prompt-manifest.json"
CM_MANIFEST = REPO / "evals" / "compute-matched-manifest.json"
SEED = 20261209
ARMS = ("council", "plain")
VERSIONS = ("clean", "flawed")
ORDER_COLUMNS = ("index", "piece", "arm", "version", "seed", "job", "eval")


def main_checkout() -> Path:
    """The checkout holding private/ and runs/: this one, or the main one when this is a worktree."""
    if (REPO / "private").is_dir():
        return REPO
    r = subprocess.run(["git", "-C", str(REPO), "rev-parse", "--path-format=absolute", "--git-common-dir"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        raise SystemExit(f"{REPO} has no private/ and isn't a git worktree")
    return Path(r.stdout.strip()).parent


MAIN = main_checkout()
PRIVATE = MAIN / "private" / "eval"
OUT_ROOT = PRIVATE / "compute-matched"
# The frozen set 5 code is the main checkout's council; a script run alone imports it from there.
if "council" not in sys.modules:
    sys.path.insert(1, str(MAIN))


def require_council() -> None:
    """Stop unless council was imported from the main checkout, the code set 5 ran on."""
    import council
    if MAIN.resolve() not in Path(council.__file__).resolve().parents:
        raise SystemExit(f"council was imported from {council.__file__}, not from {MAIN}")


def file_sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def big_sha(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as fh:
        while chunk := fh.read(1 << 24):
            h.update(chunk)
    return h.hexdigest()


def _pins() -> dict[str, tuple[Path, str, tuple[str, ...]]]:
    """Module name: (file, pinned sha256, modules it imports by name and must find already checked)."""
    cm = json.loads(CM_MANIFEST.read_text())
    if file_sha(FRONTIER_MANIFEST) != cm["judges"]["frontier_manifest_sha256"]:
        raise SystemExit(f"{FRONTIER_MANIFEST} differs from the sha256 {CM_MANIFEST.name} pins")
    fm = json.loads(FRONTIER_MANIFEST.read_text())
    return {
        "recruiter_screen_judge": (PRIVATE / "recruiter_screen_judge.py",
                                   fm["live"]["private/eval/recruiter_screen_judge.py"], ()),
        "panel_common": (PRIVATE / "frontier" / "panel_common.py", fm["scripts"]["panel_common.py"], ()),
        "distinct": (PRIVATE / "frontier" / "distinct.py", fm["scripts"]["distinct.py"], ()),
        "frontier_judge": (PRIVATE / "frontier" / "judge.py", fm["scripts"]["judge.py"],
                           ("panel_common", "recruiter_screen_judge")),
        "frontier_audit": (PRIVATE / "frontier" / "audit.py", fm["scripts"]["audit.py"],
                           ("panel_common", "recruiter_screen_judge")),
        "choose_n": (PRIVATE / "compute-matched" / "choose_n.py", cm["private_files_hashed"]["token counter"], ()),
    }


def pinned(name: str):
    """A private module, loaded from its file only if the file matches its pin."""
    if name in sys.modules:
        return sys.modules[name]
    path, want, deps = _pins()[name]
    for d in deps:
        pinned(d)
    if file_sha(path) != want:
        raise SystemExit(f"{path} differs from its pin; the test reuses it unchanged")
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    # The frontier modules put their own folder first on the path, where analysis.py, judge.py and audit.py
    # share names with this folder's; their imports are all at the top, so the path can go back after.
    # No bytecode is written beside the private files: this code only reads that folder.
    saved, no_cache = list(sys.path), sys.dont_write_bytecode
    sys.dont_write_bytecode = True
    try:
        spec.loader.exec_module(mod)
    except BaseException:
        del sys.modules[name]
        raise
    finally:
        sys.path[:] = saved
        sys.dont_write_bytecode = no_cache
    return mod


def pinned_model(model_path: str | None) -> str:
    """The pin name of a served model file, matched by path; kaggle_run.py hashes the file itself."""
    models = json.loads(FRONTIER_MANIFEST.read_text())["models"]
    here = Path(model_path or "").expanduser().resolve()
    for name, m in models.items():
        if Path(m["path"]).expanduser().resolve() == here:
            return name
    raise SystemExit(f"{model_path} isn't one of the pinned model files")


def check(model: Path | None) -> None:
    bad = [str(p) for p, want, _ in _pins().values() if file_sha(p) != want]
    if model is not None:
        name = pinned_model(str(model))
        if big_sha(Path(model).expanduser()) != json.loads(FRONTIER_MANIFEST.read_text())["models"][name]["sha256"]:
            bad.append(f"model {name}")
    if bad:
        raise SystemExit("pins differ: " + "; ".join(bad))
    print("pins match" + (f" (model {Path(model).name} hashed)" if model else ""), file=sys.stderr)


def order_pin() -> str:
    cm = json.loads(CM_MANIFEST.read_text())["private_files_hashed"]
    return next(v for k, v in cm.items() if k.startswith("order file"))


def read_order(path: Path, unpinned: bool = False) -> list[dict]:
    """The order file's rows; set 5's file must match its pin, and only a tuning test passes unpinned."""
    if not unpinned and file_sha(path) != order_pin():
        raise SystemExit(f"{path} isn't the pinned order file; --unpinned-order is for the tuning test only")
    head, *lines = Path(path).read_text().splitlines()
    cols = head.split("\t")
    if missing := [c for c in ORDER_COLUMNS if c not in cols]:
        raise SystemExit(f"{path} lacks the columns {', '.join(missing)}")
    rows = [dict(zip(cols, line.split("\t"))) for line in lines if line.strip()]
    for r in rows:
        r["index"] = int(r["index"])
        if r["arm"] not in ARMS:
            raise SystemExit(f"{path}: arm {r['arm']!r} isn't one of {', '.join(ARMS)}")
    if len({r["index"] for r in rows}) != len(rows) or len({(r["arm"], r["job"]) for r in rows}) != len(rows):
        raise SystemExit(f"{path}: an index or an (arm, job) appears twice")
    return rows


def run_dir(row: dict, root: Path) -> Path:
    return Path(root) / row["eval"] / row["job"]


def status(run: Path) -> str:
    """As the set 5 driver reads a run (valid: finished with no failed call), a run still running kept apart."""
    meta = run / "run.json"
    if not meta.exists():
        return "missing"
    st = json.loads(meta.read_text()).get("status")
    if st == "running":
        return "running"
    failed_calls = (run / "errors").is_dir() and any((run / "errors").glob("*.json"))
    return "invalid" if st == "done" and failed_calls else ("valid" if st == "done" else "failed")


def require_complete(rows: list[dict], root: Path, allow: bool) -> None:
    """Stop while a run of the order is running or has not started, unless told to go on without it."""
    open_ = [r["index"] for r in rows if r["version"] in VERSIONS
             and status(run_dir(r, root)) in ("running", "missing")]
    if open_ and not allow:
        raise SystemExit(f"{len(open_)} runs of the order are running or missing (first order index {min(open_)}); "
                         "pass --allow-incomplete to go on without them")


def busy(rows: list[dict], root: Path) -> list[Path]:
    """Eval folders of the order whose run lock a writer holds, probed without waiting."""
    from council.runlock import locks
    out = []
    for folder in sorted({Path(root) / r["eval"] for r in rows}):
        for lock in locks(folder, folder.parent):
            try:
                fd = os.open(lock, os.O_RDONLY)
            except FileNotFoundError:
                continue
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                out.append(folder)
                break
            except OSError:
                pass
            finally:
                os.close(fd)
    return out


def out_dir(path: Path, anywhere: bool) -> Path:
    """An output folder, kept under the main checkout's private/ unless told otherwise."""
    if not anywhere and (MAIN / "private").resolve() not in Path(path).resolve().parents:
        raise SystemExit(f"{path} is outside {MAIN / 'private'}; outputs name set 5's pieces. Pass --out-anywhere "
                         "to write there")
    return Path(path)


_plans: dict[Path, dict] = {}


def fixture(row: dict, root: Path) -> str:
    """The fixture the eval plan ran for this job, which names its answer key."""
    plan_file = Path(root) / row["eval"] / "eval.json"
    if plan_file not in _plans:
        _plans[plan_file] = {j["name"]: j for j in json.loads(plan_file.read_text())["jobs"]}
    job = _plans[plan_file].get(row["job"])
    if job is None or job["version"] != row["version"]:
        raise SystemExit(f"order index {row['index']}: {row['job']} isn't a {row['version']} job of {plan_file}")
    return job["fixture"]


def drop_rule(rows: list[dict], valid: set[int]) -> tuple[list[str], dict[str, list[str]]]:
    """Pieces with at least one valid seed for each version in both arms, and what every other piece lacks."""
    have = {(r["piece"], r["arm"], r["version"]) for r in rows if r["index"] in valid}
    kept, dropped = [], {}
    for piece in sorted({r["piece"] for r in rows}):
        lacks = [f"{a} {v}" for a in ARMS for v in VERSIONS if (piece, a, v) not in have]
        if lacks:
            dropped[piece] = lacks
        else:
            kept.append(piece)
    return kept, dropped


def round_one_parts(answer: dict) -> list[tuple[str, str, str]]:
    """(field, quote, point) of every field, strengths too: the rules score everything a run outputs."""
    return [(f, p.get("quote", ""), p.get("point", "")) for f, p in answer.items() if isinstance(p, dict)]


def name_patterns(run: dict) -> list[re.Pattern]:
    """The patterns council's cross-review uses to take seat names out of answers, for this run's seats."""
    from council.cards import Card
    from council.prompts import name_patterns as patterns
    cards = [Card(s["id"], s["name"], s.get("kind", "seat"), 0, 0.0, 0, "", Path()) for s in run["meta"]["seats"]]
    # The work as the seats were shown it, as review.py passes it.
    return patterns(cards, f"What this is: {run['meta'].get('about', '')}\n{run['work']}")


def label_patterns() -> list[tuple[re.Pattern, str]]:
    """Seat labels and point IDs that notes and map lines echo ("Seat B", "A-weakness", "C-n1", "B-point-11")."""
    # They name a seat, and only the council's IDs have a strength or a note, so they would reveal the arm.
    from council.prompts import LABELS
    fields = "|".join(sorted({re.escape(v.lower().replace(" ", "-")) for v in LABELS.values()}, key=len, reverse=True))
    return [(re.compile(rf"\b[A-Z]{{1,2}}-(?:n\d+|{fields})\b"), "another point"),
            (re.compile(r"\b[Ss]eats?\s+[A-Z]\b(?:\s*(?:,|and|&|or)\s*[A-Z]\b)*"), "another seat")]


def unlabel(text: str, pats: list[tuple[re.Pattern, str]]) -> str:
    for p, by in pats:
        text = p.sub(by, text)
    return text


def map_records(amap: dict) -> list[tuple[str, str, str, list[str]]]:
    """(section, quote, text, point IDs) of every map line, in council.eval.map_items' order and wording."""
    out = [("singletons", s.get("quote", ""), s.get("point", ""), s.get("ids", [])) for s in amap.get("singletons", [])]
    out += [("agreed", "", a.get("point", ""), a.get("ids", [])) for a in amap.get("agreed", [])]
    for c in amap.get("clashes", []):
        out += [("clashes", side.get("quote", ""), f"{c.get('about', '')} {side.get('position', '')}", side.get("ids", []))
                for side in c["sides"]]
    out += [("questions", "", q, []) for q in amap.get("questions", [])]
    return out


def run_records(run: dict) -> list[dict]:
    """Every round-one point, cross-review note and map line, unshuffled, with its kind (and a map line's
    section and IDs); only the text, with no seat name, label or point ID in it, goes to the judges."""
    from council.eval import cross_items
    from council.prompts import scrub
    pats, labels = name_patterns(run), label_patterns()

    def line(quote: str, point: str) -> str | None:
        if not point.strip():
            return None
        # Quotes keep the document's words, where "Seats A and B" can be the work's own.
        point, quote = unlabel(scrub(point, pats)[0], labels), scrub(quote, pats)[0]
        return f"Quoting \"{quote}\": {point}" if quote.strip() else point

    out = []
    for sid in sorted(run["round1"]):
        out += [{"kind": "round1", "text": t} for _, q, p in round_one_parts(run["round1"][sid]) if (t := line(q, p))]
    for sid in sorted(run["cross"]):
        out += [{"kind": kind, "text": t} for kind, _, q, p in cross_items(run["cross"][sid]) if (t := line(q, p))]
    if run["map"]:
        out += [{"kind": "map", "text": t, "section": section, "ids": list(ids)}
                for section, q, p, ids in map_records(run["map"]) if (t := line(q, p))]
    return out


def run_lines(run: dict) -> list[tuple[str, str]]:
    """(kind, text) of every line, unshuffled."""
    return [(r["kind"], r["text"]) for r in run_records(run)]


def numbered(run: dict, index: int) -> dict:
    """The judges' list for a run (shuffled with SEED + order index), with each line's kind and record."""
    recs = run_records(run)
    random.Random(SEED + index).shuffle(recs)
    return {"text": "\n".join(f"[{n}] {r['text']}" for n, r in enumerate(recs, 1)), "n": len(recs),
            "kinds": [r["kind"] for r in recs], "lines": [r["text"] for r in recs],
            "records": [{k: v for k, v in r.items() if k != "text"} for r in recs]}


COUNTING = ("round1", "missed")


def targets(run: dict) -> dict[str, str]:
    """The kind of the line each council point ID names; a part or note with no text has no line."""
    from council.prompts import LABELS, note_ids, round1_id
    seats = run["meta"].get("labels") or {}
    out = {}
    for lab, sid in seats.items():
        for f, _, p in round_one_parts(run["round1"].get(sid, {})):
            if f in LABELS and p.strip():
                out[round1_id(lab, f)] = "round1"
    crosses = {sid: {k: run["cross"].get(sid, {}).get(k, []) for k in ("missed", "wrong")} for sid in seats.values()}
    for nid, _, kind, item in note_ids(crosses, seats):
        if item.get("point", "").strip():
            out[nid] = kind
    return out


def counts(record: dict, tgt: dict[str, str], trace: bool = True) -> bool:
    """Whether a cited line can raise a problem under the rebuttal rule: a round-one point or a 'missed'
    note does; a 'wrong' note never does; a map line does, with tracing, when one of its IDs names a
    line that does."""
    if record["kind"] in COUNTING:
        return True
    return trace and record["kind"] == "map" and any(tgt.get(i) in COUNTING for i in record.get("ids", []))


def inputs_for(row: dict, rows: list[dict], root: Path) -> tuple[Path, Path] | None:
    """The piece's clean and flawed input as loaded, from this run's arm and seed when saved there."""
    out = []
    for version in VERSIONS:
        cands = sorted((r for r in rows if r["piece"] == row["piece"] and r["version"] == version),
                       key=lambda r: (r["seed"] != row["seed"], r["arm"] != row["arm"], r["index"]))
        found = next((p for r in cands if (p := run_dir(r, root) / "input.md").exists()), None)
        if found is None:
            return None
        out.append(found)
    return out[0], out[1]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--model", type=Path, help="also hash this model file against its pin")
    ap.add_argument("--busy", type=Path, metavar="ORDER_TSV")
    ap.add_argument("--root", type=Path, default=MAIN)
    args = ap.parse_args()
    if args.busy:
        held = busy(read_order(args.busy, unpinned=True), args.root)
        if held:
            raise SystemExit("a writer holds " + ", ".join(str(f) for f in held))
        return
    if not args.check:
        ap.error("give --check or --busy")
    check(args.model)


if __name__ == "__main__":
    main()
