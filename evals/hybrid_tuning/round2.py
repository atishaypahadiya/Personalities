"""Round two of the tuning, by evals/hybrid-tuning-rules.md: each judge's two passes combined as the amendment of
15 December 2026 says, the audit drawn from the both-pass finds, the scores and the win rule. Set 5's code does every
count; this file only combines the passes. Prints and writes figures only, never answers or keys.

  python -I round2.py --order ORDER_TSV --keys KEYS --judges DIR --out FILE.json [--allow-unlabelled]

DIR holds p1/ and p2/, judge.py's labels from each pass, and audit/, the audit's sample, labels and report.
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
FINALIST, BASE, PLAIN = "open8-none", "four-full", "plain-16"
ARMS = (FINALIST, BASE, PLAIN)
SEEDS = {1: 20261209, 2: 20261215}
HOWS = ("both", "either")
TOKEN_CAP, BAND, BAND_GAP = 1.15, (0.90, 1.10), 0.10
# Equal false alarms pass; float noise must not decide a bound or a cap.
EPS = 1e-9
# Round one's pieces (the rules, "Pieces"); results on the other twelve are shown apart.
ROUND_ONE = {"boattrip", "storage", "archery", "translators", "chimney", "marquee",
             "codeclub", "beekeeping", "fieldtrip", "oralhistory", "heating", "regatta"}


def setup(order: Path, mac: bool = False) -> None:
    """Every overlay change round two needs, in the scorer, each judging step and the session alike: the order's arms,
    gpt-oss's longer slots (its labels record them), plain-16's points 13 to 16 and, for labels made on the Mac, its
    launches."""
    cells.use_arms(order)
    cells.use_longer_slots()
    if mac:
        cells.use_mac()
    cells.trace_plain16()


def mac_pieces(runs: list[dict]) -> set[str]:
    """Pieces with a run generated on the Mac: every Kaggle run records a model under /kaggle/."""
    def path(r: dict) -> str:
        return json.loads((Path(r["dir"]) / "run.json").read_text())["server"].get("model_path") or ""
    return {r["piece"] for r in runs if (Path(r["dir"]) / "run.json").exists() and not path(r).startswith("/kaggle/")}


def use_pass(n: int) -> None:
    common.SEED = SEEDS[n]


def pass_dirs(judges: Path) -> dict[int, Path]:
    return {n: judges / f"p{n}" for n in SEEDS}


def line_seats(run: dict, index: int) -> list[str | None]:
    """The seat behind each line of the judges' list, in this pass's shuffled order; None for a map line."""
    def lines(**only) -> int:
        return len(common.run_records({**run, "round1": {}, "cross": {}, "map": None, **only}))
    seats: list[str | None] = [sid for sid in sorted(run["round1"]) for _ in range(lines(round1={sid: run["round1"][sid]}))]
    seats += [sid for sid in sorted(run["cross"]) for _ in range(lines(cross={sid: run["cross"][sid]}))]
    seats += [None] * (len(common.run_records(run)) - len(seats))
    # The same length and seed as common.numbered, so the same order.
    random.Random(common.SEED + index).shuffle(seats)
    return seats


def passes(use: list[dict], labs: dict[int, dict]) -> dict[int, dict]:
    """Per pass: each run as loaded, its list's (records, targets), line texts and line seats, checked against
    what that pass's judges saw."""
    import analysis
    out = {}
    try:
        for n, lab in labs.items():
            use_pass(n)
            loaded, lists, texts = analysis.judged_lists(use, lab)
            seats = {(r["arm"], r["job"]): line_seats(loaded[(r["arm"], r["job"])], r["index"]) for r in use}
            out[n] = {"loaded": loaded, "lists": lists, "texts": texts, "seats": seats}
    finally:
        use_pass(1)
    return out


def item_rows(use: list[dict], labs: dict[int, dict], ps: dict[int, dict], variant: str, how: str) -> list[dict]:
    """Set 5's item rows, with a judge's label raised only if both its filtered passes raise it (how="both"), or
    if either does ("either", reported only). A judge missing either pass's label leaves the item unlabelled."""
    import analysis
    out = []
    for r in use:
        rk = (r["arm"], r["job"])
        for f in r["flaws"]:
            k = (*rk, f)
            said = {}
            for j in analysis.JUDGES:
                gs = {n: labs[n].get(k, {}).get(j) for n in SEEDS}
                if None in gs.values():
                    continue
                got = [analysis.raised(g, variant, ps[n]["lists"], rk) for n, g in gs.items()]
                said[j] = all(got) if how == "both" else any(got)
            if len(said) < len(analysis.JUDGES):
                state, label = "unlabelled", None
            elif len(set(said.values())) == 1:
                state, label = "agreed", next(iter(said.values()))
            else:
                state, label = "split", None
            out.append({"arm": r["arm"], "piece": r["piece"], "version": r["version"], "run": r["job"], "flaw": f,
                        "problems": len(r["flaws"]), "state": state, "label": label, "map": None})
    return out


def cited(labs: dict[int, dict], ps: dict[int, dict], key: tuple) -> dict[int, set[int]]:
    """Per pass, the list lines either judge cited: a line counts as cited if either pass cited it."""
    rk = key[:2]
    out = {}
    for n in SEEDS:
        records = ps[n]["lists"][rk][0]
        out[n] = {m for g in labs[n].get(key, {}).values() for m in g["points"] if 1 <= m <= len(records)}
    return out


def seats_behind(labs: dict[int, dict], ps: dict[int, dict], key: tuple) -> set[str | None]:
    """The seats behind the counting lines either judge cited in either pass, a map line counting as the points it
    names (set 5's tracing)."""
    rk = key[:2]
    out: set[str | None] = set()
    for n, lines in cited(labs, ps, key).items():
        records, tgt = ps[n]["lists"][rk]
        run = ps[n]["loaded"][rk]
        labels = run["meta"].get("labels") or {}
        for m in lines:
            rec = records[m - 1]
            if rec["kind"] in common.COUNTING:
                out.add(ps[n]["seats"][rk][m - 1])
            elif common.counts(rec, tgt):
                out |= {labels.get(i.split("-")[0]) for i in rec.get("ids", []) if tgt.get(i) in common.COUNTING}
    return out


def use_audit(judges: Path, allow_unlabelled: bool = False) -> None:
    """Set 5's audit, drawn once from the both-pass agreed finds with set 5's seed, and Phi-4 shown the counting lines
    either judge cited in either pass. Like set 5's, the draw waits for every label unless allow_unlabelled, for an
    item whose calls failed every retry and stay unlabelled under the amendment."""
    import analysis
    import audit
    from council.eval import load_key
    state: dict = {}

    def load(rows: list[dict], root: Path, keys: Path) -> dict:
        if not state:
            _, _, use = analysis.kept_runs(rows, root, keys)
            labs = {n: analysis.labels(d) for n, d in pass_dirs(judges).items()}
            left = {n: c for n, lab in labs.items() if (c := analysis.unlabelled(use, lab))}
            if left and not allow_unlabelled:
                raise SystemExit(f"items lacking a judge's label, by pass: {left}; the sample waits for every label")
            state.update(use=use, labs=labs, ps=passes(use, labs))
        return state

    def pool(rows: list[dict], root: Path, keys: Path, _judges: Path) -> dict[str, list[tuple[str, str, str]]]:
        s = load(rows, root, keys)
        out: dict = {a: [] for a in common.ARMS}
        for x in item_rows(s["use"], s["labs"], s["ps"], "primary", "both"):
            if x["version"] == "flawed" and x["state"] == "agreed" and x["label"]:
                out[x["arm"]].append((x["arm"], x["run"], x["flaw"]))
        use_pass(1)
        return {a: sorted(v) for a, v in out.items()}

    def item_inputs(args, rows: list[dict], _lab: dict, item: tuple[str, str, str]) -> list[dict]:
        s = load(rows, args.root, args.keys)
        arm, name, flaw_id = item
        row = next(r for r in rows if r["arm"] == arm and r["job"] == name)
        clean, flawed = (p.read_text() for p in common.inputs_for(row, rows, args.root))
        key = {f["id"]: f for f in load_key(common.fixture(row, args.root), args.keys)["flawed"]}
        change = audit.rsj.change_for(key[flaw_id], clean, flawed, list(key.values()))
        lines: list[str] = []
        for n, ms in cited(s["labs"], s["ps"], item).items():
            records, tgt = s["ps"][n]["lists"][(arm, name)]
            texts = s["ps"][n]["texts"][(arm, name)]
            # Within a pass by line number, as set 5's audit; a line the other pass cited too is shown once.
            before = set(lines)
            lines += [texts[m - 1] for m in sorted(ms) if common.counts(records[m - 1], tgt) and texts[m - 1] not in before]
        return audit.fa.messages(key[flaw_id], change, lines)

    audit.pool, audit.item_inputs = pool, item_inputs


def lone_scores(run: dict) -> list[dict]:
    """Span distinctness of round one's quotes, then of round one's quotes plus 'missed' notes (set 5's counting)."""
    import analysis
    from council.eval import cross_items
    first = {s: [p.get("quote", "") for p in a.values() if isinstance(p, dict)] for s, a in run["round1"].items()}
    notes = {s: [q for kind, _, q, _ in cross_items(run["cross"].get(s, {})) if kind == "missed"] for s in first}
    return [analysis.distinct.run_scores(q, run["work"]) for q in (first, {s: first[s] + notes[s] for s in first})]


def one_point_share(runs: list[dict]) -> float | None:
    """Of the round-one seat answers in these runs, the share holding exactly one point."""
    from council.eval import load_run
    answers = [ans for r in runs for ans in load_run(r["dir"])["round1"].values()]
    ones = sum(sum(bool(p.strip()) for _, _, p in common.round_one_parts(a)) == 1 for a in answers)
    return ones / len(answers) if answers else None


def cost_match(runs: list[dict], n_pieces: int = 24) -> dict:
    """Plain's token ratio to today's council on the clean seed-101 runs of the shorter and the longer 12 pieces."""
    clean = [r for r in runs if r["version"] == "clean" and str(r["seed"]) == "101"]
    # A piece's size is its input's, the same in every arm, so a run missing in one arm can't move the bands.
    size = {r["piece"]: r["original_tokens"] for r in clean if r.get("original_tokens") is not None}
    if len(size) != n_pieces:
        raise SystemExit(f"the input size of {n_pieces - len(size)} pieces is unknown, so the length bands can't be drawn")
    clean = [r for r in clean if r["stats"]]
    order = sorted(size, key=lambda p: (size[p], p))
    half = len(order) // 2
    out = {}
    for band, pieces in (("shorter", order[:half]), ("longer", order[half:])):
        got = {a: [r["stats"]["tokens"] for r in clean if r["arm"] == a and r["piece"] in pieces] for a in (BASE, PLAIN)}
        if missing := [a for a, v in got.items() if len(v) != half]:
            raise SystemExit(f"{band} pieces: {', '.join(missing)} lacks clean seed-101 runs with token counts")
        mean = {a: statistics.fmean(v) for a, v in got.items()}
        out[band] = {"pieces": len(pieces), "input_tokens": [size[pieces[0]], size[pieces[-1]]],
                     "ratio": mean[PLAIN] / mean[BASE]}
    ratios = [v["ratio"] for v in out.values()]
    out["matched"] = all(BAND[0] - EPS <= x <= BAND[1] + EPS for x in ratios)
    out["per_band_n_for_confirming_set"] = abs(ratios[0] - ratios[1]) > BAND_GAP + EPS
    return out


def arm_figures(a: str, use: list[dict], items: dict, labs: dict, ps: dict, pieces: set[str]) -> dict:
    """One arm's figures over the given pieces."""
    import analysis
    mine = [r for r in use if r["arm"] == a and r["piece"] in pieces]
    lone = [{"piece": r["piece"], **dict(zip(("first", "notes"), lone_scores(ps[1]["loaded"][(a, r["job"])])))}
            for r in mine]
    out = {}
    for how in HOWS:
        rows = [x for x in items[how]["primary"] if x["arm"] == a and x["piece"] in pieces]
        p = analysis.primary(rows)
        found = [x for x in rows if x["version"] == "flawed" and x["state"] == "agreed" and x["label"]]
        one = sum(len(seats_behind(labs, ps, (a, x["run"], x["flaw"]))) == 1 for x in found)
        out[how] = {"recall": p["recall"], "false_alarms_per_clean_run": p["false_alarms_per_clean_run"],
                    "per_piece_recall": p["per_piece_recall"], "per_piece_false_alarms": p["per_piece_false_alarms"],
                    "contested_share": p["contested_share"], "items": p["items"], "unlabelled": p["unlabelled"],
                    "found": len(found), "found_by_one_seat": one, "one_seat_share": one / len(found) if found else None,
                    "variants": {v: {k: analysis.primary([x for x in items[how][v] if x["arm"] == a
                                                          and x["piece"] in pieces])[k]
                                     for k in ("recall", "false_alarms_per_clean_run", "contested_share")}
                                 for v in analysis.VARIANTS if v != "primary"}}
    firsts = [{"piece": x["piece"], "v": x["first"]["lone_share"]} for x in lone]
    out["lone"] = analysis.distinct.summary(firsts, "v")
    out["lone_per_piece"] = analysis.distinct.piece_means(firsts, "v")
    out["lone_with_missed_notes"] = analysis.distinct.summary(
        [{"piece": x["piece"], "v": x["notes"]["lone_share"]} for x in lone], "v")
    out["lone_points_per_run"] = statistics.fmean(
        [(x["first"]["lone_share"] or 0) * x["first"]["span_points"] for x in lone]) if lone else None
    out["points_per_run"] = statistics.fmean([x["first"]["points"] for x in lone]) if lone else None
    out["valid_runs"] = len(mine)
    return out


def decide(f: dict, cost: dict, tokens: dict) -> dict:
    """The win rule: recall above today's council's and round-one lone share above plain's (paired 95% lower bounds
    above zero), false alarms no higher than today's council's and tokens at most 1.15 times (point estimates)."""
    recall, lone = f["paired"]["recall_vs_today"]["ci95"], f["paired"]["lone_vs_plain"]["ci95"]
    fa = {a: f["arms"][a]["both"]["false_alarms_per_clean_run"]["mean"] for a in (FINALIST, BASE)}
    checks = {"recall_lower_bound_above_zero": recall is not None and recall[0] > 0,
              "lone_share_lower_bound_above_zero": lone is not None and lone[0] > 0,
              "false_alarms_no_higher": None not in fa.values() and fa[FINALIST] <= fa[BASE] + EPS,
              "tokens_within_cap": tokens[FINALIST] <= TOKEN_CAP * tokens[BASE] + EPS}
    if not cost["matched"]:
        return {**checks, "cost_matched": False, "wins": False,
                "result": "not cost-matched: no claim against plain, and today's council stays the default"}
    wins = all(checks.values())
    return {**checks, "cost_matched": True, "wins": wins,
            "result": "the finalist wins: a reason to run the confirming set, not a result" if wins
            else "no win: today's council stays the default"}


def figures(rows: list[dict], root: Path, keys: Path, judges: Path, allow_unlabelled: bool) -> dict:
    import analysis
    runs = analysis.collect(rows, root)
    kept, dropped, use = analysis.kept_runs(rows, root, keys, runs)
    labs = {n: analysis.labels(d) for n, d in pass_dirs(judges).items()}
    left = {n: analysis.unlabelled(use, lab) for n, lab in labs.items()}
    # A label still missing after set 5's retries leaves its item unlabelled; scoring early would count the rest.
    if any(left.values()) and not allow_unlabelled:
        raise SystemExit(f"items lacking a judge's label, by pass: {left}; judging isn't finished, or pass "
                         "--allow-unlabelled once every call has failed its retries")
    ps = passes(use, labs)
    items = {how: {v: item_rows(use, labs, ps, v, how) for v in analysis.VARIANTS} for how in HOWS}
    tokens = {a: statistics.fmean(r["stats"]["tokens"] for r in runs if r["arm"] == a and r["stats"]) for a in ARMS}
    out: dict = {"pieces": {"kept": len(kept), "dropped": dropped}, "unlabelled_by_pass": left,
                 "tokens_per_run": tokens, "tokens_vs_today": {a: tokens[a] / tokens[BASE] for a in ARMS},
                 "cost_match": cost_match(runs)}
    mac = mac_pieces(runs)
    out["pieces_with_a_mac_run"] = sorted(mac)
    out["tokens_per_run_kaggle_pieces"] = {a: statistics.fmean(
        r["stats"]["tokens"] for r in runs if r["arm"] == a and r["stats"] and r["piece"] not in mac) for a in ARMS}
    for name, pieces in (("all", set(kept)), ("unused_in_round_one", set(kept) - ROUND_ONE),
                         ("kaggle_pieces", set(kept) - mac)):
        f = {"arms": {a: arm_figures(a, use, items, labs, ps, pieces) for a in ARMS}}
        f["paired"] = {"recall_vs_today": analysis.paired(f["arms"][FINALIST]["both"]["per_piece_recall"],
                                                          f["arms"][BASE]["both"]["per_piece_recall"], seed=SEEDS[1]),
                       "lone_vs_plain": analysis.paired(f["arms"][FINALIST]["lone_per_piece"],
                                                        f["arms"][PLAIN]["lone_per_piece"], seed=SEEDS[1]),
                       "recall_vs_today_either_pass": analysis.paired(
                           f["arms"][FINALIST]["either"]["per_piece_recall"],
                           f["arms"][BASE]["either"]["per_piece_recall"], seed=SEEDS[1])}
        out[name] = f
    out["decision"] = decide(out["all"], out["cost_match"], tokens)
    out["one_point_share"] = {a: one_point_share([r for r in runs if r["arm"] == a and r["status"] == "valid"])
                              for a in ARMS}
    out["map_tracing"] = {a: analysis.map_tracing(ps[1]["lists"], a) for a in ARMS}
    audit = judges / "audit" / "audit-report.json"
    out["audit"] = json.loads(audit.read_text()) if audit.exists() else None
    return out


def show(res: dict) -> None:
    def pct(x):
        return "  -  " if x is None else f"{100 * x:5.1f}%"
    print(f"pieces kept {res['pieces']['kept']}, dropped {len(res['pieces']['dropped'])}")
    for name in ("all", "unused_in_round_one", "kaggle_pieces"):
        print(f"\n{name}: arm          recall  either  lone  +notes  false alarms  split  one-seat  tokens")
        for a in ARMS:
            v = res[name]["arms"][a]
            print(f"  {a:12} {pct(v['both']['recall']['mean'])} {pct(v['either']['recall']['mean'])} "
                  f"{pct(v['lone']['mean'])} {pct(v['lone_with_missed_notes']['mean'])} "
                  f"{v['both']['false_alarms_per_clean_run']['mean'] or 0:12.2f}  {pct(v['both']['contested_share'])} "
                  f"{pct(v['both']['one_seat_share'])}  {res['tokens_vs_today'][a]:.2f}x")
        for k, d in res[name]["paired"].items():
            print(f"  {k}: {pct(d['mean'])}, 95% {d['ci95'] and [round(100 * x, 1) for x in d['ci95']]} on {d['pieces']} pieces")
    print(f"\npieces with a Mac run: {len(res['pieces_with_a_mac_run'])}; tokens on the others:",
          {a: round(t) for a, t in res["tokens_per_run_kaggle_pieces"].items()})
    print("cost match:", {k: (round(v["ratio"], 3) if isinstance(v, dict) else v) for k, v in res["cost_match"].items()})
    print("one-point answers:", {a: pct(x) for a, x in res["one_point_share"].items()})
    print("decision:", res["decision"]["result"])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--order", type=Path, required=True)
    ap.add_argument("--keys", type=Path, required=True)
    ap.add_argument("--judges", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--root", type=Path, default=common.MAIN)
    ap.add_argument("--allow-unlabelled", action="store_true")
    ap.add_argument("--mac", action="store_true", help="the labels were made on the Mac (amendment of 16 December)")
    args = ap.parse_args()
    common.out_dir(args.out, False)
    setup(args.order, args.mac)
    if set(common.ARMS) != set(ARMS):
        raise SystemExit(f"the order file's arms aren't {', '.join(ARMS)}")
    rows = common.read_order(args.order, unpinned=True)
    common.require_complete(rows, args.root, False)
    res = figures(rows, args.root, args.keys, args.judges, args.allow_unlabelled)
    args.out.write_text(json.dumps(res, indent=1, default=str))
    show(res)


if __name__ == "__main__":
    common.require_council()
    main()
