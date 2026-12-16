"""Round one's ranking, by evals/hybrid-tuning-rules.md. Prints and writes figures only, never answers or keys.

  python -I rank.py --order ORDER_TSV --keys KEYS --judges JUDGE_DIR --out FILE.json
"""
from __future__ import annotations

import argparse
import json
import random
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cells  # noqa: E402

common = cells.common
BASE = "four-full"
PLAINS = ("plain-12", "plain-16")
# Set 5's mean per run for the calls that don't run here: chairman, placement and repair.
CHAIRMAN = {"council": 2929, "plain": 3503}
POINTS = {"four": 4, "open4": 4, "open8": 8, "open12": 12}
CROSS = {"none": 0, "half": 2, "full": 4}
TOKEN_CAP, CLOSE, THIRD = 1.15, 0.03, 0.05
# Float noise must not decide a tie, or whether a gap is 3 or 5 points.
EPS = 1e-9


def reference(tokens: dict[str, float]) -> str:
    """Plain's N whose mean tokens are closer to today's council's; a tie goes to 12."""
    return min(PLAINS, key=lambda p: (abs(tokens[p] - tokens[BASE]), PLAINS.index(p)))


def finalists(cells_: dict[str, dict], ref: str) -> tuple[list[str], list[str]]:
    """(who qualifies, who goes through), each cell having recall, lone, lone_notes and tokens."""
    base = cells_[BASE]
    left = [c for c, v in cells_.items() if c != BASE and c not in PLAINS and v["recall"] > base["recall"] + EPS
            and v["lone"] > cells_[ref]["lone"] + EPS and v["tokens"] <= TOKEN_CAP * base["tokens"] + EPS]
    qualified, through = list(left), []

    def rank(c: str) -> tuple:
        shape, cross = c.split("-")
        return -round(cells_[c]["lone"], 9), -round(cells_[c]["lone_notes"], 9), cells_[c]["tokens"], POINTS[shape], CROSS[cross]

    def recall(c: str) -> float:
        return cells_[c]["recall"]

    while left and len(through) < 3:
        top = max(map(recall, left))
        pick = min((c for c in left if recall(c) >= top - CLOSE - EPS), key=rank)
        if len(through) == 2 and recall(pick) < recall(through[1]) - THIRD - EPS:
            break
        through.append(pick)
        left.remove(pick)
    return qualified, through


def line_seats(run: dict, index: int) -> list[str]:
    """The seat behind each line of the judges' list, in the list's shuffled order."""
    def lines(**only) -> int:
        return len(common.run_records({**run, "round1": {}, "cross": {}, "map": None, **only}))
    seats = [sid for sid in sorted(run["round1"]) for _ in range(lines(round1={sid: run["round1"][sid]}))]
    seats += [sid for sid in sorted(run["cross"]) for _ in range(lines(cross={sid: run["cross"][sid]}))]
    random.Random(common.SEED + index).shuffle(seats)
    return seats


def one_seat(labels: dict[str, dict], records: list[dict], seats: list[str]) -> bool:
    """Whether all the counting lines either judge cited come from one seat."""
    cited = {n for g in labels.values() for n in g["points"] if 1 <= n <= len(records)}
    return len({seats[n - 1] for n in cited if records[n - 1]["kind"] in common.COUNTING}) == 1


def figures(rows: list[dict], root: Path, keys: Path, judges: Path) -> dict:
    import analysis
    from council.eval import cross_items, flaws_for, load_key
    distinct, choose_n = analysis.distinct, analysis.choose_n
    labels, runs, seats, quotes = analysis.labels(judges), [], {}, {}
    tokens: dict[str, list[int]] = {}
    for r in rows:
        d = common.run_dir(r, root)
        tokens.setdefault(r["arm"], []).append(choose_n.run_stats(d)["tokens"])
        if common.status(d) != "valid":
            continue
        flaws = [f["id"] for f in flaws_for(load_key(common.fixture(r, root), keys), r["version"])]
        runs.append({**r, "dir": d, "flaws": flaws})
    # Stops if a run's list isn't the one the judges saw.
    loaded, lists, _ = analysis.judged_lists(runs, labels)
    for r in runs:
        k = (r["arm"], r["job"])
        run = loaded[k]
        seats[k] = line_seats(run, r["index"])
        first = {s: [p.get("quote", "") for p in a.values() if isinstance(p, dict)] for s, a in run["round1"].items()}
        notes = {s: [q for kind, _, q, _ in cross_items(run["cross"].get(s, {})) if kind == "missed"] for s in first}
        quotes[k] = [distinct.run_scores(q, run["work"]) for q in (first, {s: first[s] + notes[s] for s in first})]
    items = analysis.item_rows(runs, labels, "primary", lists)
    everywhere = {p for p in {r["piece"] for r in runs} if sum(r["piece"] == p for r in runs) == len(common.ARMS)}
    if missing := sum(x["state"] == "unlabelled" and x["piece"] in everywhere for x in items):
        raise SystemExit(f"{missing} items lack a judge's label; finish judging first")
    arms = common.ARMS
    recall = {a: analysis.per_piece([x for x in items if x["arm"] == a], "flawed") for a in arms}
    pieces = {r["piece"] for r in rows}
    # per_piece holds only pieces with a valid run and an agreed item.
    kept = sorted(p for p in pieces if all(p in recall[a] for a in arms))
    if not kept:
        raise SystemExit("no piece has a valid run and an agreed item in every cell")
    out = {}
    for a in arms:
        mine = [x for x in items if x["arm"] == a and x["piece"] in kept]
        found = [x for x in mine if x["state"] == "agreed" and x["label"]]
        share = [quotes[(a, r["job"])] for r in runs if r["arm"] == a and r["piece"] in kept]
        kind = "plain" if a in PLAINS else "council"
        out[a] = {"recall": statistics.fmean(recall[a][p] for p in kept),
                  "lone": _mean(s[0]["lone_share"] for s in share), "lone_notes": _mean(s[1]["lone_share"] for s in share),
                  "lone_points_per_run": _mean((s[0]["lone_share"] or 0) * s[0]["span_points"] for s in share),
                  "points_per_run": _mean(s[0]["points"] for s in share),
                  "contested_share": sum(x["state"] == "split" for x in mine) / len(mine), "items": len(mine),
                  "found_by_one_seat": sum(one_seat(labels[(a, x["run"], x["flaw"])], lists[(a, x["run"])][0],
                                                    seats[(a, x["run"])]) for x in found), "found": len(found),
                  "tokens": statistics.fmean(tokens[a]) + CHAIRMAN[kind],
                  "valid_runs": sum(r["arm"] == a for r in runs)}
    ref = reference({a: v["tokens"] for a, v in out.items()})
    for v in out.values():
        v["tokens_vs_base"] = v["tokens"] / out[BASE]["tokens"]
    qualified, through = finalists(out, ref)
    return {"pieces_kept": len(kept), "pieces_left_out": len(pieces) - len(kept), "reference_plain": ref,
            "qualified": qualified, "through": through, "cells": out}


def _mean(values) -> float:
    return statistics.fmean([v for v in values if v is not None])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--order", type=Path, required=True)
    ap.add_argument("--keys", type=Path, required=True)
    ap.add_argument("--judges", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--root", type=Path, default=common.MAIN)
    args = ap.parse_args()
    cells.use_order(args.order)
    cells.use_longer_slots()
    expected = {f"{s}-{x}" for s in ("four", "open8", "open12") for x in CROSS} | {"open4-full", *PLAINS}
    if set(common.ARMS) != expected:
        raise SystemExit("the order file doesn't hold the ten cells and the two plain settings")
    got = figures(common.read_order(args.order, unpinned=True), args.root, args.keys, args.judges)
    args.out.write_text(json.dumps(got, indent=1))
    print(json.dumps({k: v for k, v in got.items() if k != "cells"}, indent=1))
    print(f"{'cell':12} recall  lone  +notes  lone pts  split  one-seat  tokens   vs today")
    for a, v in sorted(got["cells"].items(), key=lambda x: -x[1]["recall"]):
        print(f"{a:12} {v['recall']:6.1%} {v['lone']:5.1%}  {v['lone_notes']:5.1%}  {v['lone_points_per_run']:8.1f}  "
              f"{v['contested_share']:5.1%}  {v['found_by_one_seat']:3}/{v['found']:<3}  {v['tokens']:7.0f}  {v['tokens_vs_base']:.2f}")


if __name__ == "__main__":
    common.require_council()
    main()
