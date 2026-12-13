"""The compute-matched test's Phi-4 strict audit, reported only: 40 items per arm drawn from the items
both judges called raised in valid flawed runs of the pieces the drop rule keeps, with seed 20261209,
shuffled together. The pool is the primary's agreed-found items (the rebuttal rule applied). The prompt,
schema, settings and launch check are the frontier audit's (imported unchanged and pinned). Phi-4 sees
one item per call: the planted problem as the judges saw it and the cited lines that count under the
primary, with no arm, judge label or seat name. Prints counts only.

  python -I audit.py draw   --order ORDER_TSV --keys KEYS [--out JUDGE_DIR] [--root DIR]
  python -I audit.py size   (same options, with Phi-4 served)
  python -I audit.py label  (same options, with Phi-4 served)
  python -I audit.py report [--out JUDGE_DIR]
  (also --allow-incomplete, --unpinned-order, --out-anywhere)

JUDGE_DIR (default private/eval/compute-matched/judged in the main checkout) holds judge.py's two label
files; the sample, labels and report are written beside them. Run with the main checkout's .venv.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import random
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import analysis  # noqa: E402
import common  # noqa: E402
import launch  # noqa: E402

rsj = common.pinned("recruiter_screen_judge")
fa = common.pinned("frontier_audit")
from council.eval import load_key, load_run  # noqa: E402
from council.llm import Server  # noqa: E402

PER_ARM = 40
SELF_HASH = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def pool(rows: list[dict], root: Path, keys: Path, judges: Path) -> dict[str, list[tuple[str, str, str]]]:
    """(arm, run, flaw) of the primary's agreed-found items (flawed runs of kept pieces), by arm."""
    _, _, use = analysis.kept_runs(rows, root, keys)
    lab = analysis.labels(judges)
    if n := analysis.unlabelled(use, lab):
        raise SystemExit(f"{n} items of valid runs of kept pieces lack a judge's label; the sample waits for both")
    _, lists, _ = analysis.judged_lists(use, lab)
    out: dict = {a: [] for a in common.ARMS}
    for x in analysis.item_rows(use, lab, "primary", lists):
        if x["version"] == "flawed" and x["state"] == "agreed" and x["label"]:
            out[x["arm"]].append((x["arm"], x["run"], x["flaw"]))
    return {a: sorted(v) for a, v in out.items()}


def draw(p: dict[str, list[tuple]]) -> list[tuple]:
    rng = random.Random(common.SEED)
    drawn = [k for arm in common.ARMS for k in rng.sample(p[arm], min(PER_ARM, len(p[arm])))]
    rng.shuffle(drawn)
    return drawn


def item_inputs(args, rows: list[dict], lab: dict, item: tuple[str, str, str]) -> list[dict]:
    """Phi-4's messages: the problem as the judges saw it and the lines either judge cited that count."""
    arm, name, flaw_id = item
    row = next(r for r in rows if r["arm"] == arm and r["job"] == name)
    run = load_run(common.run_dir(row, args.root))
    num = common.numbered(run, row["index"])
    by = lab[item]
    if {r["inputs"] for r in by.values()} != {rsj.inputs_hash(run, num["text"])}:
        raise SystemExit(f"order index {row['index']}: the run's list differs from what the judges saw")
    clean, flawed = (p.read_text() for p in common.inputs_for(row, rows, args.root))
    key = {f["id"]: f for f in load_key(common.fixture(row, args.root), args.keys)["flawed"]}
    change = rsj.change_for(key[flaw_id], clean, flawed, list(key.values()))
    tgt = common.targets(run)
    # Only lines that can raise a problem under the rebuttal rule, as the primary counted them.
    cited = sorted({n for r in by.values() for n in r["points"]
                    if 1 <= n <= num["n"] and common.counts(num["records"][n - 1], tgt)})
    return fa.messages(key[flaw_id], change, [num["lines"][n - 1] for n in cited])


def report(sample: list[dict], labels: Path) -> dict:
    rows = rsj.jsonl(labels) if labels.exists() else []
    if len({(r["script"], r["model"]) for r in rows}) > 1:
        raise SystemExit(f"{labels} mixes labels from different scripts or models")
    if any(launch.differences(r["server"]) for r in rows):
        raise SystemExit(f"{labels} holds labels from a server without the pinned launch")
    got = {r["n"]: r for r in rows}
    out = {}
    for arm in common.ARMS:
        ns = [s["n"] for s in sample if s["arm"] == arm]
        done = [got[n]["found"] for n in ns if n in got]
        lo, hi = fa.wilson(sum(done), len(done))
        out[arm] = {"drawn": len(ns), "labelled": len(done), "strict_pass": sum(done),
                    "rate": round(sum(done) / len(done), 4) if done else None, "wilson95": [round(lo, 4), round(hi, 4)]}
    return out


async def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=("draw", "size", "label", "report"))
    ap.add_argument("--order", type=Path)
    ap.add_argument("--keys", type=Path)
    ap.add_argument("--out", type=Path, default=common.OUT_ROOT / "judged", help="the judges' label folder")
    ap.add_argument("--root", type=Path, default=common.MAIN)
    ap.add_argument("--server", default=rsj.DEFAULT_SERVER)
    ap.add_argument("--allow-incomplete", action="store_true", help="draw while runs are running or missing")
    ap.add_argument("--unpinned-order", action="store_true", help="an order file other than set 5's (tuning test)")
    ap.add_argument("--out-anywhere", action="store_true", help="allow --out outside the main checkout's private/")
    args = ap.parse_args(argv)
    common.out_dir(args.out, args.out_anywhere)
    if args.step != "report" and not (args.order and args.keys):
        ap.error(f"{args.step} needs --order and --keys")
    sample_file, labels = args.out / "audit-sample.json", args.out / "audit-labels.jsonl"

    if args.step == "draw":
        rows = common.read_order(args.order, args.unpinned_order)
        common.require_complete(rows, args.root, args.allow_incomplete)
        p = pool(rows, args.root, args.keys, args.out)
        drawn = draw(p)
        # A rerun after a stopped audit keeps the sample; the seeded draw only repeats if the labels haven't changed.
        if sample_file.exists():
            kept = [(x["arm"], x["run"], x["flaw"]) for x in json.loads(sample_file.read_text())["items"]]
            if kept != drawn:
                raise SystemExit(f"{sample_file} exists and today's labels would draw another sample")
            print(json.dumps({"kept": {a: sum(k[0] == a for k in kept) for a in common.ARMS}}))
            return
        sample_file.write_text(json.dumps({"seed": common.SEED, "script": SELF_HASH,
                                           "drawn": datetime.now().astimezone().isoformat(),
                                           "pool": {a: len(v) for a, v in p.items()},
                                           "items": [{"n": i, "arm": a, "run": r, "flaw": f}
                                                     for i, (a, r, f) in enumerate(drawn, 1)]}, indent=1))
        print(json.dumps({"pool": {a: len(v) for a, v in p.items()},
                          "drawn": {a: sum(k[0] == a for k in drawn) for a in common.ARMS}}))
        return

    sample = json.loads(sample_file.read_text())["items"]
    if args.step == "report":
        out = report(sample, labels)
        print(json.dumps(out, indent=1))
        (args.out / "audit-report.json").write_text(json.dumps(out, indent=1))
        return

    rows = common.read_order(args.order, args.unpinned_order)
    lab = analysis.labels(args.out)
    async with Server(args.server) as server:
        settings = await server.connect()
        model = fa.check_launch(settings)
        launch.require(settings)
        server_id = {"model_path": settings["model_path"], "build": settings.get("build"), "slots": settings["slots"],
                     "ctx_per_slot": settings["ctx_per_slot"], "argv": settings["launch"]["argv"]}
        if args.step == "size":
            longest = max([await server.count(await server.render(item_inputs(args, rows, lab, (s["arm"], s["run"], s["flaw"]))))
                           for s in sample], default=0)
            need = longest + fa.MAX_TOKENS + 256
            print(json.dumps({"longest_prompt_tokens": longest, "ctx_needed": need,
                              "ctx_per_slot": settings["ctx_per_slot"], "fits": need <= settings["ctx_per_slot"]}))
            if need > settings["ctx_per_slot"]:
                sys.exit(4)
            return
        old = rsj.jsonl(labels) if labels.exists() else []
        if any(r["script"] != SELF_HASH or r["model"] != model for r in old):
            raise SystemExit(f"{labels} holds labels from another script or model; a resume would mix them")
        done = {r["n"] for r in old}
        counts = {"labelled": 0, "failed": 0}
        for s in sample:
            if s["n"] in done:
                continue
            msgs = item_inputs(args, rows, lab, (s["arm"], s["run"], s["flaw"]))
            # Server.chat already resends a transport failure and gives a cut or unparsable answer one more
            # attempt; an item that still fails is left for the next run of this step.
            try:
                r = await server.chat(msgs, schema=fa.SCHEMA, temperature=0.0, seed=1, max_tokens=fa.MAX_TOKENS)
            except Exception as e:  # noqa: BLE001 - reported, and left for a rerun
                counts["failed"] += 1
                print(f"item {s['n']}: failed ({type(e).__name__})", flush=True)
                continue
            with labels.open("a") as fh:
                fh.write(json.dumps({"n": s["n"], "found": bool(r["content"]["found"]), "why": r["content"]["why"],
                                     "model": model, "script": SELF_HASH, "server": server_id, "seed": r.get("seed")}) + "\n")
            counts["labelled"] += 1
        left = len(sample) - len(done) - counts["labelled"]
        print(json.dumps({**counts, "left": left}))
        if left:
            sys.exit(3)


if __name__ == "__main__":
    common.require_council()
    asyncio.run(main())
