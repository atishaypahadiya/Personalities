"""The frontier-prompt test's blind audit (the rules' amendment of 8 December 2026, after the result):
Phi-4 relabels a sample of items both judges called found, strictly, to report how large the hosted
panel's judged recall is. It cannot change rules 1-3.

  python -I audit.py draw   --judges DIR --out DIR
  python -I audit.py size   --judges DIR --out DIR --council DIR --arm hosted=DIR --keys KEYS
  python -I audit.py label  (same options as size, with Phi-4 served on 8080)
  python -I audit.py report --out DIR

Phi-4 sees one item per call: the planted problem as the judges saw it (kind, anchor words, the
changed passage) and the points either judge cited for it. No arm, judge label or seat name. Prints
counts only. Run with the repo's .venv.
"""

import argparse
import asyncio
import hashlib
import json
import math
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
from council.eval import critical_items, load_key, load_run  # noqa: E402
from council.llm import Server  # noqa: E402

JUDGES = ("gemma-4-12B-it-Q4_K_M.gguf", "gpt-oss-20b-Q8_0.gguf")
MODEL = "phi-4-Q4_K.gguf"
SIZES = {"hosted": 60, "council": 30}
# Fixed in the amendment before the sample was drawn.
SEED = 20261208
MAX_TOKENS = 400
SELF_HASH = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()

SCHEMA = {"type": "object", "additionalProperties": False, "required": ["found", "why"],
          "properties": {"found": {"type": "boolean"}, "why": {"type": "string", "maxLength": 300}}}


def agreed_found(judges: Path) -> dict[str, list[tuple[str, str, str]]]:
    """(arm, run, flaw) of every flawed-run item both judges labelled raised, by arm."""
    rows = [{(r["arm"], r["run"], r["flaw"]): r for r in rsj.jsonl(judges / f"judge-{m}.jsonl") if r["side"] == "flawed"}
            for m in JUDGES]
    both = sorted(k for k in rows[0] if k in rows[1] and rows[0][k]["raised"] and rows[1][k]["raised"])
    out: dict = {}
    for k in both:
        out.setdefault(k[0], []).append(k)
    return out


def judge_rows(judges: Path, item: tuple[str, str, str]) -> list[dict]:
    return [r for m in JUDGES for r in rsj.jsonl(judges / f"judge-{m}.jsonl") if (r["arm"], r["run"], r["flaw"]) == item]


def cited(judges: Path, item: tuple[str, str, str]) -> list[int]:
    return sorted({n for r in judge_rows(judges, item) for n in r["points"]})


def check_launch(settings: dict) -> str:
    """Phi-4, served with reasoning off and no other flag that changes how it reasons."""
    model = (settings.get("model_path") or "").rsplit("/", 1)[-1]
    if model != MODEL:
        raise SystemExit(f"the server holds {model}, not {MODEL}")
    argv = ["--reasoning" if a == "-rea" else a for a in ((settings.get("launch") or {}).get("argv") or [])]
    if dict(zip(argv, argv[1:])).get("--reasoning") != "off":
        raise SystemExit(f"{MODEL} must be served with --reasoning off")
    if other := [a for a in argv if a != "--reasoning" and (a.startswith("--reasoning") or a.startswith("--chat-template")
                                                         or a in ("--think-budget", "--no-jinja"))]:
        raise SystemExit(f"{MODEL} is served with {', '.join(other)}, which change how it reasons")
    return model


def numbered_points(run: dict) -> dict[int, str]:
    """The judges' numbering of a run's points (rsj.points_text), kept as a mapping so a point with a
    line break stays whole."""
    ids = sorted(run["round1"])
    random.Random(run["meta"]["id"]).shuffle(ids)
    out, n = {}, 0
    for k, sid in enumerate(ids, 1):
        for _field, quote, point, _ in critical_items(run["round1"][sid]):
            if point.strip():
                n += 1
                out[n] = f"Seat {k}" + (f", quoting \"{quote}\"" if quote else "") + f": {point}"
    return out


def messages(flaw: dict, change: str, points: list[str]) -> list[dict]:
    shown = "\n".join(f"[{i}] {p}" for i, p in enumerate(points, 1)) or "(no points)"
    return [{"role": "user", "content": (
        "You check whether a reviewer's notes name a specific problem that was planted in a document.\n\n"
        f"## The planted problem\nKind: {rsj.KINDS.get(flaw['kind'], flaw['kind'])}.\n{rsj.about(flaw)}\n"
        f"{change or '(the changed passage could not be located; judge from the kind alone)'}\n\n"
        f"## The notes\n{shown}\n\n"
        "## Your answer\nBe strict. Answer found only if at least one note names this specific problem clearly "
        "enough that a reader could fix it from the note alone: it points at this change and says what is wrong "
        "with it. A note about the same section, a general worry, a different problem nearby, or a hint a reader "
        "would have to work out does not count. Give found (true or false) and one sentence why.")}]


def item_inputs(args, item: tuple[str, str, str]) -> list[dict]:
    arm, name, flaw_id = item
    folders = {"council": args.council, **{k: Path(v) for k, v in (a.split("=", 1) for a in args.arm)}}
    run = load_run(folders[arm] / name)
    fixture, seed = name.rsplit("-", 2)[0], name.rsplit("-", 1)[1]
    clean = (args.council / f"{fixture}-clean-{seed}" / "input.md").read_text()
    flawed = (args.council / f"{fixture}-flawed-{seed}" / "input.md").read_text()
    key = {f["id"]: f for f in load_key(fixture, args.keys)["flawed"]}
    change = rsj.change_for(key[flaw_id], clean, flawed, list(key.values()))
    if {r["inputs"] for r in judge_rows(args.judges, item)} != {rsj.inputs_hash(run, rsj.points_text(run)[0])}:
        raise SystemExit(f"item {item}: the run's points differ from what the judges saw")
    pts = numbered_points(run)
    return messages(key[flaw_id], change, [pts[n] for n in cited(args.judges, item) if n in pts])


def wilson(k: int, n: int) -> tuple[float, float]:
    if not n:
        return (0.0, 0.0)
    z, p = 1.96, k / n
    mid, half = (p + z * z / (2 * n)) / (1 + z * z / n), z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return (mid - half, mid + half)


async def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("step", choices=("draw", "size", "label", "report"))
    ap.add_argument("--judges", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--council", type=Path)
    ap.add_argument("--arm", action="append", default=[])
    ap.add_argument("--keys", type=Path)
    ap.add_argument("--server", default=rsj.DEFAULT_SERVER)
    args = ap.parse_args()
    require_manifest()
    sample_file, labels = args.out / "audit-sample.json", args.out / "audit-labels.jsonl"

    if args.step == "draw":
        if sample_file.exists():
            raise SystemExit(f"{sample_file} exists; the sample is drawn once")
        pool = agreed_found(args.judges)
        rng = random.Random(SEED)
        drawn = [k for arm, size in SIZES.items() for k in rng.sample(pool[arm], min(size, len(pool[arm])))]
        rng.shuffle(drawn)
        args.out.mkdir(parents=True, exist_ok=True)
        sample_file.write_text(json.dumps({"seed": SEED, "script": SELF_HASH, "drawn": datetime.now().astimezone().isoformat(),
                                           "pool": {a: len(v) for a, v in pool.items()},
                                           "items": [{"n": i, "arm": a, "run": r, "flaw": f} for i, (a, r, f) in enumerate(drawn, 1)]},
                                          indent=1))
        print(json.dumps({"pool": {a: len(v) for a, v in pool.items()}, "drawn": {a: sum(k[0] == a for k in drawn) for a in SIZES}}))
        return

    sample = json.loads(sample_file.read_text())["items"]
    if args.step == "report":
        rows = rsj.jsonl(labels) if labels.exists() else []
        if len({(r["script"], r["model"]) for r in rows}) > 1:
            raise SystemExit(f"{labels} mixes labels from different scripts or models")
        got = {r["n"]: r for r in rows}
        out = {}
        for arm in SIZES:
            ns = [s["n"] for s in sample if s["arm"] == arm]
            done = [got[n]["found"] for n in ns if n in got]
            lo, hi = wilson(sum(done), len(done))
            out[arm] = {"drawn": len(ns), "labelled": len(done), "strict_pass": sum(done),
                        "rate": round(sum(done) / len(done), 4) if done else None, "wilson95": [round(lo, 4), round(hi, 4)]}
        print(json.dumps(out, indent=1))
        (args.out / "audit-report.json").write_text(json.dumps(out, indent=1))
        return

    async with Server(args.server) as server:
        settings = await server.connect()
        model = check_launch(settings)
        require_manifest(model=settings.get("model_path"))
        if args.step == "size":
            longest = max([await server.count(await server.render(item_inputs(args, (s["arm"], s["run"], s["flaw"]))))
                           for s in sample])
            print(json.dumps({"longest_prompt_tokens": longest, "ctx_needed": longest + MAX_TOKENS + 256}))
            return
        old = rsj.jsonl(labels) if labels.exists() else []
        if any(r["script"] != SELF_HASH or r["model"] != model for r in old):
            raise SystemExit(f"{labels} holds labels from another script or model; a resume would mix them")
        done = {r["n"] for r in old}
        counts = {"labelled": 0, "failed": 0}
        for s in sample:
            if s["n"] in done:
                continue
            msgs = item_inputs(args, (s["arm"], s["run"], s["flaw"]))
            # Server.chat retries a failed call once itself: that is the amendment's one retry.
            try:
                r = await server.chat(msgs, schema=SCHEMA, temperature=0.0, seed=1, max_tokens=MAX_TOKENS)
            except Exception as e:  # noqa: BLE001 - the item is reported as failed and left out
                counts["failed"] += 1
                print(f"item {s['n']}: failed ({type(e).__name__})", flush=True)
                continue
            with labels.open("a") as fh:
                fh.write(json.dumps({"n": s["n"], "found": bool(r["content"]["found"]), "why": r["content"]["why"],
                                     "model": model, "script": SELF_HASH, "seed": r.get("seed")}) + "\n")
            counts["labelled"] += 1
        print(json.dumps({**counts, "left": len(sample) - len(done) - counts["labelled"]}))


if __name__ == "__main__":
    asyncio.run(main())
