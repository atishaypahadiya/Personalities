"""Judge labels for the frontier-prompt test: every (run, planted flaw) of every arm, on the run's
round-one points, with the recruiter screen's judge prompt, schema, settings and call
(private/eval/recruiter_screen_judge.py, imported, unchanged). The judge sees the document, the
points by seat number in a shuffled order and the problem: no arm, no seat name. Run once per judge
with that judge served on 8080 (judges.sh does the swapping); labels append to
OUT_DIR/judge-<model>.jsonl and a rerun skips what is labelled. Exits 3 while items are left.

  python -I judge.py --council DIR --arm hosted=DIR --arm qwen=DIR --keys KEYS --out OUT_DIR [--dry-run]

--council is the council eval: its runs give every piece's clean and flawed input for the judge's
Before/After passages. Run with the repo's .venv.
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
REPO = HERE.parents[2]
sys.path.insert(0, str(REPO / "private" / "eval"))
sys.path.insert(0, str(HERE))
from panel_common import require_manifest  # noqa: E402
import recruiter_screen_judge as rsj  # noqa: E402  (puts the repo's council on the path)
from council.eval import flaws_for, load_key, load_run  # noqa: E402
from council.llm import Server  # noqa: E402
from council.provenance import code_record  # noqa: E402

VERSIONS = ("clean", "flawed")
SELF_HASH = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def items(arms: dict[str, Path], keys: Path) -> tuple[list[dict], list[str]]:
    out, skipped = [], []
    for arm, folder in arms.items():
        plan = json.loads((folder / "eval.json").read_text())
        for job in plan["jobs"]:
            if job["version"] not in VERSIONS:
                continue
            rd = folder / job["name"]
            if not (rd / "run.json").exists() or json.loads((rd / "run.json").read_text()).get("status") != "done":
                skipped.append(f"{arm}/{job['name']}")
                continue
            key = load_key(job["fixture"], keys)
            out += [{"arm": arm, "run": job["name"], "flaw": f["id"], "side": job["version"]}
                    for f in flaws_for(key, job["version"])]
    return out, skipped


def check_launch(settings: dict) -> tuple[str, dict]:
    """The recruiter screen's own checks: a known judge, served with its reasoning flags and no others."""
    model = (settings.get("model_path") or "").rsplit("/", 1)[-1]
    if model not in rsj.THINK:
        raise SystemExit(f"{model} isn't one of the judges: {', '.join(rsj.THINK)}")
    server_id = {"model_path": settings.get("model_path"), "build": settings.get("build"),
                 "slots": settings.get("slots"), "ctx_per_slot": settings.get("ctx_per_slot"),
                 "argv": (settings.get("launch") or {}).get("argv")}
    argv = ["--reasoning" if a == "-rea" else a for a in (server_id["argv"] or [])]
    last = dict(zip(argv, argv[1:]))
    pinned = {x[0] for x in rsj.LAUNCH[model]}
    if other := [a for a in argv if a not in pinned and (a.startswith("--reasoning") or a.startswith("--chat-template")
                                                         or a in ("--think-budget", "--no-jinja"))]:
        raise SystemExit(f"{model} is served with {', '.join(other)}, which change how it reasons")
    if missing := [" ".join(x) for x in rsj.LAUNCH[model] if last.get(x[0]) != x[1]]:
        raise SystemExit(f"{model} must be served with {'; '.join(missing)}")
    return model, server_id


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--council", type=Path, required=True)
    ap.add_argument("--arm", action="append", default=[], help="NAME=EVAL_DIR for each panel arm")
    ap.add_argument("--keys", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--server", default=rsj.DEFAULT_SERVER)
    ap.add_argument("--dry-run", action="store_true", help="list the items and calls; no server, no model")
    ap.add_argument("--only", nargs="*", help="fixtures (default: all)")
    args = ap.parse_args()
    require_manifest()
    arms = {"council": args.council, **{k: Path(v) for k, v in (a.split("=", 1) for a in args.arm)}}
    todo, skipped = items(arms, args.keys)
    if args.only:
        todo = [t for t in todo if t["run"].rsplit("-", 2)[0] in args.only]
    groups: dict = {}
    for t in todo:
        groups.setdefault((t["arm"], t["run"]), []).append(t)
    if args.dry_run:
        print(json.dumps({"items": len(todo), "calls": len(groups), "runs_not_done": skipped,
                          "per_arm": {a: sum(t["arm"] == a for t in todo) for a in arms}}))
        return
    args.out.mkdir(parents=True, exist_ok=True)
    async with Server(args.server) as server:
        settings = await server.connect()
        model, server_id = check_launch(settings)
        require_manifest(model=settings.get("model_path"))
        cache = args.out / f"judge-{model}.jsonl"
        code = code_record()
        done = set()
        if cache.exists():
            old = rsj.jsonl(cache)
            for field, now in (("script", rsj.SELF_HASH), ("wrapper", SELF_HASH), ("code", code), ("server", server_id)):
                if any(r.get(field) != now for r in old):
                    raise SystemExit(f"{cache} holds labels made with another {field}; move it aside and label "
                                     "again, since a resume would mix the two")
            done = {(r["arm"], r["run"], r["flaw"]) for r in old}
        pending = {k: [t for t in ts if (t["arm"], t["run"], t["flaw"]) not in done] for k, ts in groups.items()}
        pending = {k: v for k, v in pending.items() if v}
        order = list(pending)
        # Arms interleaved, so no judge sees one arm's runs in a block.
        random.Random(0).shuffle(order)
        print(f"{model}: {len(done)} labelled before, {sum(map(len, pending.values()))} to label in "
              f"{len(pending)} calls", flush=True)
        gate = asyncio.Semaphore(settings["slots"])
        counts = {"calls": 0, "labelled": 0, "failed": 0, "no_change": 0}

        async def one(ts: list[dict]) -> None:
            arm, name = ts[0]["arm"], ts[0]["run"]
            run = load_run(arms[arm] / name)
            fixture, seed = name.rsplit("-", 2)[0], name.rsplit("-", 1)[1]
            clean_text = args.council / f"{fixture}-clean-{seed}" / "input.md"
            flawed_text = args.council / f"{fixture}-flawed-{seed}" / "input.md"
            if not (clean_text.exists() and flawed_text.exists()):
                counts["failed"] += len(ts)
                print(f"{arm}/{name}: the clean or flawed input is missing; skipped", flush=True)
                return
            key = {f["id"]: f for f in load_key(fixture, args.keys)["flawed"]}
            problems = [(key[t["flaw"]], rsj.change_for(key[t["flaw"]], clean_text.read_text(), flawed_text.read_text(),
                                                        list(key.values())))
                        for t in ts]
            pts, n = rsj.points_text(run)
            async with gate:
                try:
                    r = await server.chat(rsj.messages(run["work"], pts, problems, ts[0]["side"] == "clean"),
                                          schema=rsj.schema(len(ts)), temperature=0.0, seed=1,
                                          max_tokens=180 * len(ts) + rsj.THINK[model])
                    got = r["content"]["answers"]
                    answers = ({a["problem"]: a for a in got} if sorted(a["problem"] for a in got) == list(range(1, len(ts) + 1))
                               else dict(enumerate(got, 1)))
                except Exception as e:  # noqa: BLE001 - one failed call is reported and rerun later
                    counts["failed"] += len(ts)
                    print(f"{arm}/{name}: failed: {type(e).__name__}: {str(e)[:160]}", flush=True)
                    return
            rows = []
            for i, (t, (flaw, change)) in enumerate(zip(ts, problems), 1):
                a = answers.get(i)
                if a is None:
                    counts["failed"] += 1
                    continue
                rows.append({**t, "raised": bool(a["raised"]), "points": [p for p in a["points"] if 1 <= p <= n],
                             "why": a["why"], "change_found": bool(change), "model": model,
                             "script": rsj.SELF_HASH, "wrapper": SELF_HASH, "server": server_id, "code": code,
                             "think": rsj.THINK[model], "key": rsj.key_hash(fixture, args.keys),
                             "inputs": rsj.inputs_hash(run, pts), "seed": r.get("seed"),
                             "tries": len(r.get("attempts", []))})
                counts["no_change"] += not change
            if rows:
                with cache.open("a") as fh:
                    fh.writelines(json.dumps(row) + "\n" for row in rows)
            counts["calls"] += 1
            counts["labelled"] += len(rows)

        await asyncio.gather(*(one(pending[k]) for k in order))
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
    asyncio.run(main())
