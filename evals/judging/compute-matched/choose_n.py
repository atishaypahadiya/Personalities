"""Choose N for the compute-matched test from token counts only (rules: Choosing N, and the 9 December amendment).

  python3 -I choose_n.py COUNCIL_EVAL PLAIN_EVAL [PLAIN_EVAL ...]

Per eval: mean generated tokens per run (every call's attempts, thinking and retries included, failed
calls too), whether any run cut the chairman's work or had a chairman, repair or placement call fail on
its length, and the chairman's largest input against its slot. Reads no answers.
"""
import json
import statistics
import sys
from pathlib import Path


def call_files(run: Path):
    for f in run.rglob("*.json"):
        if f.name in ("run.json", "angle-map.json"):
            continue
        try:
            d = json.loads(f.read_text())
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(d, dict) and isinstance(d.get("result"), dict) and "attempts" in d["result"]:
            yield f, d


CHAIR_STAGES = ("chairman", "repair", "place")


def run_stats(run: Path) -> dict:
    tokens, chair_in, overflow, failed = 0, [], 0, 0
    for f in (run / "errors").glob("*.json") if (run / "errors").is_dir() else []:
        e = json.loads(f.read_text())
        tokens += sum((a.get("timings") or {}).get("predicted_n", 0) for a in e.get("attempts", []))
        if e.get("stage") in CHAIR_STAGES:
            failed += 1
            overflow += "context" in str(e.get("message", "")).lower()
    for f, d in call_files(run):
        for a in d["result"]["attempts"]:
            t = a.get("timings") or {}
            tokens += t.get("predicted_n", 0)
            if d.get("stage") in ("chairman", "place", "repair") or f.name.startswith("chairman"):
                chair_in.append(t.get("prompt_n", 0) + t.get("cache_n", 0))
    meta = json.loads((run / "run.json").read_text())
    stages = meta.get("stages", {})
    cut = any(bool((s or {}).get("work_cut")) for k, s in stages.items() if k.startswith(CHAIR_STAGES)) or overflow > 0
    return {"tokens": tokens, "chair_in": max(chair_in or [0]), "cut": cut, "chair_failed": failed,
            "done": meta.get("status") == "done"}


def summary(eval_dir: Path) -> dict:
    plan = json.loads((eval_dir / "eval.json").read_text())
    runs = [run_stats(eval_dir / j["name"]) for j in plan["jobs"] if (eval_dir / j["name"] / "run.json").exists()]
    return {"name": f"plain N={plan['plain']}" if plan.get("plain") else "council", "plain": plan.get("plain"),
            "leads": bool(plan.get("leads")), "jobs": len(plan["jobs"]),
            "runs": len(runs), "done": sum(r["done"] for r in runs), "mean": statistics.fmean(r["tokens"] for r in runs),
            "cut": sum(r["cut"] for r in runs), "chair_failed": sum(r["chair_failed"] for r in runs),
            "chair_max": max(r["chair_in"] for r in runs), "slot": plan["server"].get("ctx_per_slot")}


def main() -> int:
    council, *plains = (summary(Path(p)) for p in sys.argv[1:])
    if council["plain"] or not council["leads"] or council["done"] != council["jobs"]:
        print("the first eval must be a finished council eval with the facts check on")
        return 2
    print(f"{council['name']:12s} runs {council['done']}/{council['runs']}  mean tokens/run {council['mean']:8.0f}  "
          f"chairman cut in {council['cut']} runs (other chairman-stage failures {council['chair_failed']})  "
          f"largest chairman input {council['chair_max']} of {council['slot']}")
    fits = []
    for p in plains:
        ratio = p["mean"] / council["mean"]
        ok = p["cut"] == 0 and council["cut"] == 0 and p["done"] == p["jobs"]
        print(f"{p['name']:12s} runs {p['done']}/{p['jobs']}  mean tokens/run {p['mean']:8.0f}  ratio {ratio:.3f}  "
              f"chairman cut in {p['cut']} runs (other chairman-stage failures {p['chair_failed']})  "
              f"largest chairman input {p['chair_max']} of {p['slot']}"
              + ("" if ok else "  EXCLUDED (truncation or unfinished runs)"))
        if ok and 0.85 <= ratio <= 1.15:
            fits.append((abs(ratio - 1), p["plain"], ratio))
    if not fits:
        print("no N fits: the test stops before set 5 and the owner decides")
        return 1
    _, n, ratio = min(fits)
    print(f"chosen N = {n} (ratio {ratio:.3f})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
