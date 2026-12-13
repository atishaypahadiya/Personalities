"""The compute-matched test's result (evals/compute-matched-rules.md): primary recall and false alarms
on the items both judges label alike once the rebuttal rule is applied to each judge's label (and, for
comparison, unfiltered and without map-line tracing), the drop rule, the paired council-minus-plain
interval, the cost ratio and the rule, and the figures reported only (distinctness, map-alone recall, the audit, tokens,
chairman cuts, failures, reused prompt tokens and the checkpoint-cap switch). Prints aggregates only,
never answer text; writes analysis.json and tokens-vs-length.csv to --out.

  python -I analysis.py --order ORDER_TSV --keys KEYS [--judges JUDGE_DIR] [--out DIR] [--root DIR]
      [--cap-time T] [--allow-incomplete] [--unpinned-order] [--out-anywhere]

JUDGE_DIR and DIR default to judged/ and analysis/ under private/eval/compute-matched in the main
checkout. Run with the main checkout's .venv.
"""
from __future__ import annotations

import argparse
import csv
import json
import re
import statistics
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import common  # noqa: E402
import launch  # noqa: E402

distinct = common.pinned("distinct")
choose_n = common.pinned("choose_n")
rsj = common.pinned("recruiter_screen_judge")
from council.eval import flaws_for, load_key, load_run  # noqa: E402

JUDGES = ("gemma-4-12B-it-Q4_K_M.gguf", "gpt-oss-20b-Q8_0.gguf")
BAND = (0.85, 1.15)
REPS = 10_000
EPS = 1e-9  # equal false alarms pass; float noise must not fail them
# The server restart that brought in the checkpoint cap (rules, amendment of 10 December 2026), local time.
CAP_TIME = "2026-12-10T10:08:19"
# Primary applies the rebuttal rule and decides; the other two are reported to show what it changes.
VARIANTS = ("primary", "unfiltered", "no_tracing")
SHOWN = {"primary": "primary (rebuttal rule, map lines traced)", "unfiltered": "unfiltered (every cited line)",
         "no_tracing": "rebuttal rule, map lines never count"}
NO_CLAIM = "not cost-matched, no claim"
FAIL = "the personas and cross-review did not beat plain sampling plus merge at equal cost"


# Words in the judges' lists that could still tell the arms apart: plain fields are "Point N", only the
# council has strengths and notes, and "another seat" is what an echoed seat label became. Counted only.
LEAKS = {"point N": re.compile(r"\bpoints?\s+\d+\b", re.I),
         "field label": re.compile(r"\b(?:strength|weakness|delete|question|missing|double down)\b\s*[:)]", re.I),
         "note label": re.compile(r"\b(?:missed|wrong)\b\s*:", re.I),
         "seat": re.compile(r"\bseats?\b", re.I)}


def labels(judges: Path) -> dict[tuple, dict[str, dict]]:
    """Both judges' labels by (arm, run, flaw), refusing labels from other code, another model or twice over."""
    now = {"script": rsj.SELF_HASH, "wrapper": common.file_sha(HERE / "judge.py"),
           "common": common.file_sha(HERE / "common.py")}
    out: dict = {}
    for j in JUDGES:
        for r in read_jsonl(judges / f"judge-{j}.jsonl"):
            if bad := [k for k, v in now.items() if r.get(k) != v] + (["model"] if r.get("model") != j else []):
                raise SystemExit(f"judge-{j}.jsonl holds labels made with another {', '.join(bad)}")
            if bad := launch.differences(r["server"]):
                raise SystemExit(f"judge-{j}.jsonl holds labels from a server without the pinned {', '.join(bad)}")
            k = (r["arm"], r["run"], r["flaw"])
            if j in out.get(k, {}):
                raise SystemExit(f"judge-{j}.jsonl labels {k} twice")
            out.setdefault(k, {})[j] = r
    return out


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()] if path.exists() else []


def raised(g: dict, variant: str, lists: dict | None, run_key: tuple) -> bool:
    """One judge's label under a variant: as given (unfiltered), or kept only when a cited line can raise
    a problem under the rebuttal rule, with map lines traced through their IDs (primary) or never
    counting (no_tracing)."""
    if variant == "unfiltered" or not g["raised"]:
        return g["raised"]
    records, tgt = lists[run_key]
    return any(common.counts(records[n - 1], tgt, trace=variant == "primary")
               for n in g["points"] if 1 <= n <= len(records))


def item_rows(runs: list[dict], lab: dict, variant: str = "unfiltered", lists: dict | None = None) -> list[dict]:
    """Per (run, planted problem): agreed, split or unlabelled under the variant, and (unfiltered) map-alone credit."""
    out = []
    for r in runs:
        for f in r["flaws"]:
            got = lab.get((r["arm"], r["job"], f), {})
            said = {j: raised(g, variant, lists, (r["arm"], r["job"])) for j, g in got.items()}
            if len(got) < len(JUDGES):
                state, label = "unlabelled", None
            elif len(set(said.values())) == 1:
                state, label = "agreed", next(iter(said.values()))
            else:
                state, label = "split", None
            on_map = None
            if variant == "unfiltered":
                on_map = bool(label) and all(set(g["points"]) & set(g.get("map_lines", [])) for g in got.values())
            out.append({"arm": r["arm"], "piece": r["piece"], "version": r["version"], "run": r["job"], "flaw": f,
                        "problems": len(r["flaws"]), "state": state, "label": label, "map": on_map})
    return out


def map_tracing(lists: dict, arm: str) -> dict:
    """How the arm's map lines trace through their point IDs, as counts."""
    out = {"map_lines": 0, "no_ids": 0, "all_ids_resolve": 0, "some_ids_resolve": 0, "no_id_resolves": 0,
           "trace_to_counting_line": 0, "trace_only_to_wrong_notes": 0, "ids": 0, "ids_unresolved": 0}
    for (a, _), (records, tgt) in lists.items():
        if a != arm:
            continue
        for rec in records:
            if rec["kind"] != "map":
                continue
            ids = rec.get("ids", [])
            known = [i for i in ids if i in tgt]
            out["map_lines"] += 1
            out["ids"] += len(ids)
            out["ids_unresolved"] += len(ids) - len(known)
            if not ids:
                out["no_ids"] += 1
            elif len(known) == len(ids):
                out["all_ids_resolve"] += 1
            elif known:
                out["some_ids_resolve"] += 1
            else:
                out["no_id_resolves"] += 1
            if common.counts(rec, tgt):
                out["trace_to_counting_line"] += 1
            elif known:
                out["trace_only_to_wrong_notes"] += 1
    return out


def per_piece(items: list[dict], side: str, field: str = "label") -> dict[str, float]:
    """Per piece, pooled agreed items: share raised (flawed), or that share times its problems (clean)."""
    by: dict[str, list[dict]] = {}
    for x in items:
        if x["version"] == side and x["state"] == "agreed":
            by.setdefault(x["piece"], []).append(x)
    out = {}
    for piece, xs in sorted(by.items()):
        share = sum(bool(x[field]) for x in xs) / len(xs)
        out[piece] = share if side == "flawed" else share * xs[0]["problems"]
    return out


def summary(values: dict[str, float]) -> dict:
    return distinct.summary([{"piece": p, "v": v} for p, v in values.items()], "v")


def primary(items: list[dict]) -> dict:
    n = len(items)
    split = sum(x["state"] == "split" for x in items)
    rec, fa = per_piece(items, "flawed"), per_piece(items, "clean")
    on_map = all(x["map"] is not None for x in items)
    return {"recall": summary(rec), "false_alarms_per_clean_run": summary(fa),
            **({"map_alone_recall": summary(per_piece(items, "flawed", "map"))} if on_map else {}),
            "per_piece_recall": rec, "per_piece_false_alarms": fa,
            "pieces_without_agreed_items": {s: sorted({x["piece"] for x in items if x["version"] == s} - set(v))
                                            for s, v in (("flawed", rec), ("clean", fa))},
            "items": n, "contested": split, "contested_share": split / n if n else None,
            "unlabelled": sum(x["state"] == "unlabelled" for x in items)}


def paired(council: dict[str, float], plain: dict[str, float], seed: int = common.SEED) -> dict:
    """Council minus plain recall per piece, with a 95% percentile bootstrap over pieces."""
    both = sorted(set(council) & set(plain))
    diffs = [council[p] - plain[p] for p in both]
    return {"mean": statistics.fmean(diffs) if diffs else None, "ci95": distinct.boot(diffs, REPS, seed),
            "pieces": len(diffs), "reps": REPS, "seed": seed,
            "left_out": sorted(set(council) ^ set(plain))}


def decide(ratio: float | None, diff: dict, fa_council: float | None, fa_plain: float | None) -> dict:
    """The rule, applied only when the cost ratio is within the band."""
    if ratio is None or not BAND[0] <= ratio <= BAND[1]:
        return {"cost_matched": False, "applied": False, "result": NO_CLAIM}
    if diff["ci95"] is None or fa_council is None or fa_plain is None:
        return {"cost_matched": True, "applied": False, "result": "a figure the rule needs has no value"}
    r1 = diff["ci95"][0] > 0
    r2 = fa_council <= fa_plain + EPS
    return {"cost_matched": True, "applied": True, "rule1_lower_bound_above_zero": r1,
            "rule2_false_alarms_no_higher": r2, "passes": r1 and r2,
            "result": "the council passes" if r1 and r2 else FAIL}


def stage_calls(run: Path) -> dict[str, dict]:
    """Per stage: generated tokens counted as choose_n counts them, calls, prompt reuse, retries and timeouts."""
    out: dict[str, dict] = {}

    def at(stage: str) -> dict:
        return out.setdefault(stage, {"tokens": 0, "calls": 0, "attempts": 0, "cached": 0, "processed": 0,
                                      "answer_retries": 0, "transport_retries": 0, "read_timeouts": 0, "failed": 0})

    for f, d in choose_n.call_files(run):
        s = at(d.get("stage") or f.stem)
        res = d["result"]
        s["calls"] += 1
        s["answer_retries"] += max(0, len(res["attempts"]) - 1)
        s["transport_retries"] += len(res.get("retries", []))
        s["read_timeouts"] += sum("ReadTimeout" in str(x) for x in res.get("retries", []))
        for a in res["attempts"]:
            t = a.get("timings") or {}
            s["attempts"] += 1
            s["tokens"] += t.get("predicted_n", 0)
            s["cached"] += t.get("cache_n") or 0
            s["processed"] += t.get("prompt_n") or 0
    for f in sorted((run / "errors").glob("*.json")) if (run / "errors").is_dir() else []:
        e = json.loads(f.read_text())
        s = at(e.get("stage") or "unknown")
        s["failed"] += 1
        s["read_timeouts"] += e.get("kind") == "ReadTimeout"
        s["tokens"] += sum((a.get("timings") or {}).get("predicted_n", 0) for a in e.get("attempts", []))
    return out


def call_times(run: Path) -> list[float]:
    """When each call ended: its saved file's time, or a failed call's recorded time."""
    # A restart stops the calls in flight, so a call that ended after it also started after it.
    times = [f.stat().st_mtime for f, _ in choose_n.call_files(run)]
    for f in (run / "errors").glob("*.json") if (run / "errors").is_dir() else []:
        if at := json.loads(f.read_text()).get("at"):
            times.append(datetime.fromisoformat(at).timestamp())
    return times


def cap_switch(runs: list[dict], cap: float) -> dict:
    """The first run (by order index) with a call on the capped server, and the pieces with runs on both sides."""
    after = [r for r in runs if any(t > cap for t in r["times"])]
    before = [r for r in runs if r["times"] and all(t <= cap for t in r["times"])]
    pieces = sorted({r["piece"] for r in after} & {r["piece"] for r in before})
    return {"cap_time": datetime.fromtimestamp(cap).astimezone().isoformat(timespec="seconds"),
            "first_index_after": min((r["index"] for r in after), default=None),
            "runs_after": {a: sum(r["arm"] == a for r in after) for a in common.ARMS},
            "runs_before": {a: sum(r["arm"] == a for r in before) for a in common.ARMS},
            "runs_without_calls": sum(not r["times"] for r in runs),
            "straddling_indexes": sorted(r["index"] for r in after if any(t <= cap for t in r["times"])),
            "pieces_both_sides": pieces}


def mean(xs: list[float]) -> float | None:
    return statistics.fmean(xs) if xs else None


def tokens(runs: list[dict]) -> dict:
    """Per arm: generated tokens per run and per stage (mean per run and total), reused prompt tokens per call."""
    out = {}
    for a in common.ARMS:
        rs = [r for r in runs if r["arm"] == a and r["stats"]]
        stages = sorted({s for r in rs for s in r["stages"]})
        per_stage = {}
        for s in stages:
            calls = [r["stages"][s] for r in rs if s in r["stages"]]
            tot = {k: sum(c[k] for c in calls) for k in ("tokens", "calls", "attempts", "cached", "processed")}
            per_stage[s] = {"tokens_total": tot["tokens"], "tokens_per_run": tot["tokens"] / len(rs),
                            "calls": tot["calls"], "attempts": tot["attempts"],
                            "cached_per_attempt": tot["cached"] / tot["attempts"] if tot["attempts"] else None,
                            "processed_per_attempt": tot["processed"] / tot["attempts"] if tot["attempts"] else None}
        attempts = sum(v["attempts"] for v in per_stage.values())
        cached = sum(r["stages"][s]["cached"] for r in rs for s in r["stages"])
        out[a] = {"runs": len(rs), "tokens_per_run": mean([r["stats"]["tokens"] for r in rs]),
                  "tokens_total": sum(r["stats"]["tokens"] for r in rs),
                  "cached_per_attempt": cached / attempts if attempts else None, "attempts": attempts,
                  "stages": per_stage}
    c, p = out["council"]["tokens_per_run"], out["plain"]["tokens_per_run"]
    out["ratio_plain_over_council"] = p / c if c and p is not None else None
    return out


def failures(runs: list[dict]) -> dict:
    out = {}
    for a in common.ARMS:
        rs = [r for r in runs if r["arm"] == a]
        st = [s for r in rs for s in r["stages"].values()]
        out[a] = {"runs": len(rs), **{k: sum(r["status"] == k for r in rs) for k in ("valid", "invalid", "failed", "missing")},
                  "failed_calls": sum(s["failed"] for s in st), "read_timeouts": sum(s["read_timeouts"] for s in st),
                  "transport_retries_on_calls": sum(s["transport_retries"] for s in st),
                  "server_retries": sum((v or {}).get("retries", 0) for r in rs
                                        for v in (r["meta"].get("stages") or {}).values() if isinstance(v, dict)),
                  "answer_retries": sum(s["answer_retries"] for s in st),
                  "chairman_cut_runs": sum(bool(r["stats"] and r["stats"]["cut"]) for r in rs),
                  "chairman_failed_calls": sum(r["stats"]["chair_failed"] for r in rs if r["stats"])}
    return out


def distinctness(runs: list[dict], loaded: dict) -> dict:
    """Span distinctness on round-one quotes (every part of every answer), as the frontier test scored it."""
    out = {}
    for a in common.ARMS:
        scored = []
        for r in runs:
            if r["arm"] != a:
                continue
            run = loaded[(r["arm"], r["job"])]
            q = {sid: [p.get("quote", "") for p in ans.values() if isinstance(p, dict)] for sid, ans in run["round1"].items()}
            scored.append({"piece": r["piece"], **distinct.run_scores(q, run["work"])})
        pts = sum(x["points"] for x in scored)
        unfound = sum(x["unfound"] for x in scored)
        piece_unfound = distinct.piece_means([{**x, "u": x["unfound"] / x["points"] if x["points"] else None}
                                              for x in scored], "u")
        out[a] = {"lone_share": distinct.summary(scored, "lone_share"),
                  "pairwise_overlap": distinct.summary(scored, "pairwise"),
                  "unfound_share": unfound / pts if pts else None,
                  "unfound_share_piece_mean": mean(list(piece_unfound.values())), "points": pts}
    return out


def collect(rows: list[dict], root: Path) -> list[dict]:
    runs = []
    for r in rows:
        d = common.run_dir(r, root)
        st = common.status(d)
        meta = json.loads((d / "run.json").read_text()) if st != "missing" else {}
        runs.append({**r, "dir": d, "status": st, "meta": meta,
                     "stats": choose_n.run_stats(d) if st != "missing" else None,
                     "stages": stage_calls(d) if d.is_dir() else {}, "times": call_times(d) if d.is_dir() else [],
                     "original_tokens": (meta.get("input") or {}).get("original_tokens")})
    return runs


def write_csv(path: Path, runs: list[dict]) -> None:
    with path.open("w", newline="") as fh:
        w = csv.writer(fh)
        w.writerow(["index", "arm", "version", "status", "original_tokens", "tokens"])
        for r in sorted(runs, key=lambda r: r["index"]):
            if r["stats"]:
                w.writerow([r["index"], r["arm"], r["version"], r["status"], r["original_tokens"], r["stats"]["tokens"]])


def kept_runs(rows: list[dict], root: Path, keys: Path, runs: list[dict] | None = None) -> tuple[list, dict, list]:
    """The drop rule's kept and dropped pieces, and the valid runs of kept pieces with their planted problems."""
    rows = [r for r in rows if r["version"] in common.VERSIONS]
    if runs is None:
        runs = [{**r, "dir": common.run_dir(r, root), "status": common.status(common.run_dir(r, root))} for r in rows]
    kept, dropped = common.drop_rule(rows, {r["index"] for r in runs if r["status"] == "valid"})
    use = [r for r in runs if r["status"] == "valid" and r["piece"] in kept]
    for r in use:
        r["flaws"] = [f["id"] for f in flaws_for(load_key(common.fixture(r, root), keys), r["version"])]
    return kept, dropped, use


def unlabelled(use: list[dict], lab: dict) -> int:
    return sum(len(lab.get((r["arm"], r["job"], f), {})) < len(JUDGES) for r in use for f in r["flaws"])


def judged_lists(use: list[dict], lab: dict) -> tuple[dict, dict, dict]:
    """Each run as loaded, its list's (records, ID targets) and its line texts, checked against what the judges saw."""
    seen: dict = {}
    for (a, job, _), by in lab.items():
        seen.setdefault((a, job), set()).update(g.get("inputs") for g in by.values())
    loaded, lists, texts = {}, {}, {}
    for r in use:
        k = (r["arm"], r["job"])
        loaded[k] = run = load_run(r["dir"])
        num = common.numbered(run, r["index"])
        if seen.get(k, set()) - {rsj.inputs_hash(run, num["text"])}:
            raise SystemExit(f"order index {r['index']}: the run's list differs from what the judges saw")
        lists[k], texts[k] = (num["records"], common.targets(run)), num["lines"]
    return loaded, lists, texts


def uncited(use: list[dict], lab: dict) -> dict:
    """Per arm and judge: raised labels, and how many of them cite no line at all."""
    runs = {(r["arm"], r["job"]) for r in use}
    out = {a: {j: {"raised": 0, "citing_no_line": 0} for j in JUDGES} for a in common.ARMS}
    for (a, job, _), by in lab.items():
        if (a, job) in runs:
            for j, g in by.items():
                if g["raised"]:
                    out[a][j]["raised"] += 1
                    out[a][j]["citing_no_line"] += not g["points"]
    return out


def leaks(texts: dict, arm: str) -> dict:
    """Per arm: lines in the judges' lists, and occurrences of each word that could reveal the arm."""
    lines = [t for (a, _), ts in texts.items() if a == arm for t in ts]
    return {"lines": len(lines), **{k: sum(len(p.findall(t)) for t in lines) for k, p in LEAKS.items()},
            "lines_with_any": sum(any(p.search(t) for p in LEAKS.values()) for t in lines)}


def analyse(rows: list[dict], root: Path, keys: Path, judges: Path, cap: float) -> dict:
    rows = [r for r in rows if r["version"] in common.VERSIONS]
    runs = collect(rows, root)
    kept, dropped, use = kept_runs(rows, root, keys, runs)
    lab = labels(judges)
    # Partial labels would print a result early, and from whichever items happened to finish first.
    if n := unlabelled(use, lab):
        raise SystemExit(f"{n} items of valid runs of kept pieces lack a judge's label; nothing is scored yet")
    loaded, lists, texts = judged_lists(use, lab)
    arms = {a: {v: primary(item_rows([r for r in use if r["arm"] == a], lab, v, lists)) for v in VARIANTS}
            for a in common.ARMS}
    diffs = {v: paired(arms["council"][v]["per_piece_recall"], arms["plain"][v]["per_piece_recall"]) for v in VARIANTS}
    tok = tokens(runs)
    kept_tok = tokens(use)
    fa = {a: arms[a]["primary"]["false_alarms_per_clean_run"]["mean"] for a in common.ARMS}
    audit_file = judges / "audit-report.json"
    return {"pieces": {"kept": len(kept), "dropped": dropped}, "arms": arms, "paired_recall_difference": diffs,
            "map_tracing": {a: map_tracing(lists, a) for a in common.ARMS},
            "raised_citing_no_line": uncited(use, lab), "arm_revealing_words": {a: leaks(texts, a) for a in common.ARMS},
            # Every run with a run.json decides, as choose_n and the driver compute it; the owner may change that.
            "cost": {"ratio": tok["ratio_plain_over_council"], "band": BAND,
                     "ratio_valid_runs_of_kept_pieces_reported_only": kept_tok["ratio_plain_over_council"]},
            "decision": decide(tok["ratio_plain_over_council"], diffs["primary"], fa["council"], fa["plain"]),
            "distinctness": distinctness(use, loaded), "tokens": tok, "failures": failures(runs),
            "cap_switch": cap_switch(runs, cap),
            "audit": json.loads(audit_file.read_text()) if audit_file.exists() else None,
            "runs": runs}


def pct(x) -> str:
    return "-" if x is None else f"{100 * x:.1f}%"


def ci(s: dict, as_pct: bool = True) -> str:
    if not s or s.get("mean") is None:
        return "-"
    f = pct if as_pct else (lambda v: f"{v:.2f}")
    lo, hi = s["ci95"] or (None, None)
    return f"{f(s['mean'])} ({f(lo)} to {f(hi)})"


def show(res: dict) -> None:
    d, cost = res["decision"], res["cost"]
    print(f"pieces kept {res['pieces']['kept']}, dropped {len(res['pieces']['dropped'])}")
    ratio = "-" if cost["ratio"] is None else f"{cost['ratio']:.3f}"
    alt = cost["ratio_valid_runs_of_kept_pieces_reported_only"]
    print(f"cost: plain/council generated tokens per run {ratio}, every run with a run.json (band {BAND[0]} to "
          f"{BAND[1]}); over valid runs of kept pieces {'-' if alt is None else f'{alt:.3f}'} (reported only)")
    descriptive = " (descriptive only: not cost-matched)" if not d["cost_matched"] else ""
    for a in common.ARMS:
        print(f"\n{a}{descriptive}")
        for v in VARIANTS:
            p = res["arms"][a][v]
            print(f"  {SHOWN[v]}: recall {ci(p['recall'])}, false alarms per clean run "
                  f"{ci(p['false_alarms_per_clean_run'], False)}, contested {pct(p['contested_share'])} of "
                  f"{p['items']} items, unlabelled {p['unlabelled']}")
        p = res["arms"][a]["primary"]
        print("  pieces without agreed items (primary) "
              + ", ".join(f"{s} {len(v)}" for s, v in p["pieces_without_agreed_items"].items()))
        print(f"  map-alone recall (reported, unfiltered labels) {ci(res['arms'][a]['unfiltered']['map_alone_recall'])}")
        print(f"  map lines traced through their IDs {json.dumps(res['map_tracing'][a])}")
        print(f"  raised labels citing no line {json.dumps(res['raised_citing_no_line'][a])}")
        print(f"  arm-revealing words in the judges' lists {json.dumps(res['arm_revealing_words'][a])}")
        ds = res["distinctness"][a]
        print(f"  lone share {ci(ds['lone_share'])}, pairwise overlap {ci(ds['pairwise_overlap'])}, "
              f"unfound share {pct(ds['unfound_share'])}")
        t = res["tokens"][a]
        print(f"  tokens per run {t['tokens_per_run'] or 0:.0f} over {t['runs']} runs; reused prompt tokens per call "
              f"{t['cached_per_attempt'] or 0:.0f}")
        print("  per stage: " + ", ".join(f"{s} {v['tokens_per_run']:.0f}/run (reused {v['cached_per_attempt'] or 0:.0f}/call)"
                                        for s, v in t["stages"].items()))
        print(f"  runs and failures {json.dumps(res['failures'][a])}")
    print(f"\npaired recall difference, council minus plain{descriptive}:")
    for v in VARIANTS:
        diff = res["paired_recall_difference"][v]
        print(f"  {SHOWN[v]}: {ci(diff)} over {diff['pieces']} pieces ({diff['reps']} resamples, seed {diff['seed']})")
    sw = {**res["cap_switch"], "pieces_both_sides": len(res["cap_switch"]["pieces_both_sides"])}
    print(f"cap switch {json.dumps(sw)}")
    if res["audit"]:
        print(f"Phi-4 audit (reported only) {json.dumps(res['audit'])}")
    if d["applied"]:
        print(f"rule 1 (lower bound above zero): {'pass' if d['rule1_lower_bound_above_zero'] else 'fail'}; "
              f"rule 2 (false alarms no higher): {'pass' if d['rule2_false_alarms_no_higher'] else 'fail'}")
    else:
        print("the rule is not applied")
    print(f"\nRESULT: {d['result']}")


def main(argv: list[str] | None = None) -> dict:
    ap = argparse.ArgumentParser()
    ap.add_argument("--order", type=Path, required=True)
    ap.add_argument("--keys", type=Path, required=True)
    ap.add_argument("--judges", type=Path, default=common.OUT_ROOT / "judged")
    ap.add_argument("--out", type=Path, default=common.OUT_ROOT / "analysis")
    ap.add_argument("--root", type=Path, default=common.MAIN)
    ap.add_argument("--cap-time", default=CAP_TIME, help="the capped server's start, ISO, local time if no zone")
    ap.add_argument("--allow-incomplete", action="store_true", help="go on while runs are running or missing")
    ap.add_argument("--unpinned-order", action="store_true", help="an order file other than set 5's (tuning test)")
    ap.add_argument("--out-anywhere", action="store_true", help="allow --out outside the main checkout's private/")
    args = ap.parse_args(argv)
    common.out_dir(args.out, args.out_anywhere)
    rows = common.read_order(args.order, args.unpinned_order)
    common.require_complete(rows, args.root, args.allow_incomplete)
    cap = datetime.fromisoformat(args.cap_time)
    res = analyse(rows, args.root, args.keys, args.judges, (cap if cap.tzinfo else cap.astimezone()).timestamp())
    runs = res.pop("runs")
    args.out.mkdir(parents=True, exist_ok=True)
    write_csv(args.out / "tokens-vs-length.csv", runs)
    (args.out / "analysis.json").write_text(json.dumps(res, indent=1))
    show(res)
    return res


if __name__ == "__main__":
    common.require_council()
    main()
