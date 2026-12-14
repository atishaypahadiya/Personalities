"""Judge labels for the compute-matched test: every (run, planted problem) of both arms, with the
frontier test's judge prompt, schema, settings, call and launch checks (recruiter_screen_judge and
the frontier judge.py, imported unchanged and pinned). Per run the judge sees the document, one
numbered list of every round-one point, cross-review note and chairman map line with no seat named,
shuffled with 20261209 plus the run's order index, and all the run's problems. Only valid runs are
judged. Run once per judge with that judge served (kaggle_run.py does it); labels append to
OUT/judge-<model>.jsonl and a rerun skips what is labelled. Exits 3 while items are left.

  python -I judge.py --order ORDER_TSV --keys KEYS [--out OUT] [--root DIR] [--dry-run | --size]
      [--allow-incomplete] [--unpinned-order] [--out-anywhere]

--dry-run lists the items and estimates the longest call against the judges' context (no server);
--size counts it exactly with the served judge and exits 4 if it doesn't fit. OUT defaults to
private/eval/compute-matched/judged in the main checkout. Run with the main checkout's .venv.
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import math
import random
import re
import sys
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import common  # noqa: E402

rsj = common.pinned("recruiter_screen_judge")
fj = common.pinned("frontier_judge")
from council.eval import flaws_for, load_key, load_run  # noqa: E402
from council.llm import Server  # noqa: E402
from council.provenance import code_record  # noqa: E402

SELF_HASH = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
COMMON_HASH = common.file_sha(Path(common.__file__))
# Room for what the rendered template may leave out of the real request: the response schema is a grammar,
# not prompt text, but a template kwarg or a tokenizer edge can add a few tokens.
MARGIN = 512
OUT = common.OUT_ROOT / "judged"
CHARS_PER_TOKEN = 4


def items(rows: list[dict], root: Path, keys: Path) -> tuple[list[dict], dict[str, list[int]]]:
    """Every planted problem of every valid run, and the order indexes of runs not judged, by status."""
    out, skipped = [], {}
    for r in rows:
        if r["version"] not in common.VERSIONS:
            continue
        st = common.status(common.run_dir(r, root))
        if st != "valid":
            skipped.setdefault(st, []).append(r["index"])
            continue
        key = load_key(common.fixture(r, root), keys)
        out += [{"arm": r["arm"], "run": r["job"], "flaw": f["id"], "side": r["version"], "index": r["index"],
                 "piece": r["piece"]} for f in flaws_for(key, r["version"])]
    return out, skipped


def call(row: dict, ts: list[dict], rows: list[dict], root: Path, keys: Path) -> dict | None:
    """One judge call's messages and what goes into its labels; None if the piece's inputs are missing."""
    found = common.inputs_for(row, rows, root)
    if found is None:
        return None
    clean, flawed = (p.read_text() for p in found)
    fixture = common.fixture(row, root)
    key = {f["id"]: f for f in load_key(fixture, keys)["flawed"]}
    problems = [(key[t["flaw"]], rsj.change_for(key[t["flaw"]], clean, flawed, list(key.values()))) for t in ts]
    run = load_run(common.run_dir(row, root))
    num = common.numbered(run, row["index"])
    return {"messages": rsj.messages(run["work"], num["text"], problems, ts[0]["side"] == "clean"),
            "problems": problems, "num": num, "fixture": fixture, "inputs": rsj.inputs_hash(run, num["text"])}


def room(k: int, model: str) -> int:
    """Answer room a call must leave: Server.chat retries a cut answer once with twice the limit."""
    return 2 * (180 * k + rsj.THINK[model])


def serve_ctx() -> int:
    """The context per slot scripts/serve.sh gives a judge by default."""
    m = re.search(r"^CTX_PER_SLOT=(\d+)", (common.REPO / "scripts" / "serve.sh").read_text(), re.M)
    return int(m.group(1))


def group(todo: list[dict]) -> dict[int, list[dict]]:
    groups: dict[int, list[dict]] = {}
    for t in todo:
        groups.setdefault(t["index"], []).append(t)
    return groups


async def size(server: Server, model: str, ctx: int, calls: list[tuple[int, dict]]) -> int:
    worst = 0
    for k, c in calls:
        prompt = await server.count(await server.render(c["messages"]))
        worst = max(worst, prompt + room(k, model))
    fits = worst + MARGIN <= ctx
    print(json.dumps({"model": model, "calls": len(calls), "longest_prompt_plus_room": worst, "margin": MARGIN,
                      "ctx_per_slot": ctx, "fits": fits}))
    return 0 if fits else 4


async def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--order", type=Path, required=True)
    ap.add_argument("--keys", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=OUT)
    ap.add_argument("--root", type=Path, default=common.MAIN, help="what the order file's eval paths are under")
    ap.add_argument("--server", default=rsj.DEFAULT_SERVER)
    ap.add_argument("--allow-incomplete", action="store_true", help="go on while runs are running or missing")
    ap.add_argument("--unpinned-order", action="store_true", help="an order file other than set 5's (tuning test)")
    ap.add_argument("--out-anywhere", action="store_true", help="allow OUT outside the main checkout's private/")
    ap.add_argument("--dry-run", action="store_true", help="list the items and size the calls; no server")
    ap.add_argument("--size", action="store_true", help="count the longest call with the served judge")
    args = ap.parse_args(argv)
    common.out_dir(args.out, args.out_anywhere)
    rows = common.read_order(args.order, args.unpinned_order)
    common.require_complete(rows, args.root, args.allow_incomplete)
    by_index = {r["index"]: r for r in rows}
    todo, skipped = items(rows, args.root, args.keys)
    groups = group(todo)

    if args.dry_run:
        worst, worst_k, longest_list = 0, 0, 0
        missing = []
        for i, ts in groups.items():
            c = call(by_index[i], ts, rows, args.root, args.keys)
            if c is None:
                missing.append(i)
                continue
            chars = sum(len(m["content"]) for m in c["messages"])
            if chars > worst:
                worst, worst_k = chars, len(ts)
            longest_list = max(longest_list, c["num"]["n"])
        est = math.ceil(worst / CHARS_PER_TOKEN)
        ctx = serve_ctx()
        print(json.dumps({"items": len(todo), "calls": len(groups), "not_judged": skipped,
                          "inputs_missing": missing,
                          "per_arm": {a: sum(t["arm"] == a for t in todo) for a in common.ARMS},
                          "longest_list_lines": longest_list,
                          "longest_prompt_est_tokens": est,
                          "judges": {m: {"prompt_plus_room": est + room(worst_k, m), "ctx_per_slot": ctx,
                                         "fits": est + room(worst_k, m) + MARGIN <= ctx} for m in rsj.THINK},
                          "estimate": f"characters / {CHARS_PER_TOKEN}; --size counts with the served judge"}))
        return

    args.out.mkdir(parents=True, exist_ok=True)
    async with Server(args.server) as server:
        settings = await server.connect()
        model, server_id = fj.check_launch(settings)
        common.pinned_model(settings.get("model_path"))
        if args.size:
            calls = [(len(ts), c) for i, ts in groups.items()
                     if (c := call(by_index[i], ts, rows, args.root, args.keys)) is not None]
            sys.exit(await size(server, model, settings["ctx_per_slot"], calls))
        cache = args.out / f"judge-{model}.jsonl"
        code = code_record()
        done = set()
        if cache.exists():
            old = rsj.jsonl(cache)
            for field, now in (("script", rsj.SELF_HASH), ("wrapper", SELF_HASH), ("common", COMMON_HASH),
                               ("code", code), ("server", server_id)):
                if any(r.get(field) != now for r in old):
                    raise SystemExit(f"{cache} holds labels made with another {field}; move it aside and label "
                                     "again, since a resume would mix the two")
            done = {(r["arm"], r["run"], r["flaw"]) for r in old}
        pending = {i: [t for t in ts if (t["arm"], t["run"], t["flaw"]) not in done] for i, ts in groups.items()}
        pending = {i: ts for i, ts in pending.items() if ts}
        order = list(pending)
        # Arms interleaved, so no judge sees one arm's runs in a block.
        random.Random(0).shuffle(order)
        print(f"{model}: {len(done)} labelled before, {sum(map(len, pending.values()))} to label in "
              f"{len(pending)} calls", flush=True)
        gate = asyncio.Semaphore(settings["slots"])
        counts = {"calls": 0, "labelled": 0, "failed": 0, "no_change": 0}

        async def one(i: int, ts: list[dict]) -> None:
            row = by_index[i]
            c = call(row, ts, rows, args.root, args.keys)
            if c is None:
                counts["failed"] += len(ts)
                print(f"order index {i}: the piece's clean or flawed input is missing; skipped", flush=True)
                return
            async with gate:
                try:
                    r = await server.chat(c["messages"], schema=rsj.schema(len(ts)), temperature=0.0, seed=1,
                                          max_tokens=180 * len(ts) + rsj.THINK[model])
                    got = r["content"]["answers"]
                    answers = ({a["problem"]: a for a in got}
                               if sorted(a["problem"] for a in got) == list(range(1, len(ts) + 1))
                               else dict(enumerate(got, 1)))
                except Exception as e:  # noqa: BLE001 - one failed call is reported and rerun later
                    counts["failed"] += len(ts)
                    print(f"order index {i}: failed: {type(e).__name__}: {str(e)[:160]}", flush=True)
                    return
            n, kinds = c["num"]["n"], c["num"]["kinds"]
            lines = {"map_lines": [k for k in range(1, n + 1) if kinds[k - 1] == "map"],
                     "wrong_lines": [k for k in range(1, n + 1) if kinds[k - 1] == "wrong"]}
            out = []
            for k, (t, (_, change)) in enumerate(zip(ts, c["problems"]), 1):
                a = answers.get(k)
                if a is None:
                    counts["failed"] += 1
                    continue
                out.append({**t, "raised": bool(a["raised"]), "points": [p for p in a["points"] if 1 <= p <= n],
                            "why": a["why"], "change_found": bool(change), "lines": n, **lines, "model": model,
                            "script": rsj.SELF_HASH, "wrapper": SELF_HASH, "common": COMMON_HASH,
                            "server": server_id, "code": code, "think": rsj.THINK[model],
                            "key": rsj.key_hash(c["fixture"], args.keys), "inputs": c["inputs"],
                            "seed": r.get("seed"), "tries": len(r.get("attempts", []))})
                counts["no_change"] += not change
            if out:
                with cache.open("a") as fh:
                    fh.writelines(json.dumps(x) + "\n" for x in out)
            counts["calls"] += 1
            counts["labelled"] += len(out)

        await asyncio.gather(*(one(i, pending[i]) for i in order))
    left = sum(map(len, pending.values())) - counts["labelled"]
    with (args.out / "judging-attempts.jsonl").open("a") as fh:
        fh.write(json.dumps({"model": model, "script": rsj.SELF_HASH, "wrapper": SELF_HASH,
                             "at": datetime.now().astimezone().isoformat(), "to_label": sum(map(len, pending.values())),
                             "labelled": counts["labelled"], "failed": counts["failed"], "left": left}) + "\n")
    print(f"{model}: calls {counts['calls']}, labelled {counts['labelled']}, failed {counts['failed']}, "
          f"change not located {counts['no_change']}, left {left}")
    if left:
        sys.exit(3)


if __name__ == "__main__":
    common.require_council()
    asyncio.run(main())
