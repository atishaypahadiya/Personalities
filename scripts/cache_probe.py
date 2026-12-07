"""Compare two ways to get a shared prefix into every slot:
  warm-all:  process the prefix in every slot in parallel
  restore:   process it in slot 0, save slot 0 to disk, restore into the others
Then run one greedy seat call per slot and check (a) the prefix was reused and
(b) the output matches the same prompt computed from scratch with no cache.

usage: uv run python scripts/cache_probe.py warm-all|restore|both
"""
import asyncio, json, sys, time
from pathlib import Path

import httpx

from council import prompts
from council.cards import council, load_cards
from council.inputs import load
from council.llm import auth_headers
from council.review import shared_prefix

URL = "http://localhost:8080"
PLAN = sys.argv[2] if len(sys.argv) > 2 else "private/PLAN.md"


async def post(c, path, body):
    r = await c.post(path, json=body)
    if r.status_code >= 400:
        raise RuntimeError(f"{path} {r.status_code}: {r.text[:300]}")
    return r.json()


async def greedy(c, prompt, slot=None, cache=True):
    body = {"prompt": prompt, "n_predict": 48, "temperature": 0, "seed": 1, "cache_prompt": cache}
    if slot is not None:
        body["id_slot"] = slot
    t = time.monotonic()
    r = await post(c, "/completion", body)
    return {"text": r["content"], "s": round(time.monotonic() - t, 2),
            "cached": r["timings"].get("cache_n"), "processed": r["timings"].get("prompt_n")}


async def main(mode):
    async with httpx.AsyncClient(base_url=URL, timeout=900, headers=auth_headers(URL)) as c:
        n = (await c.get("/props")).json()["total_slots"]
        seats, _ = council(load_cards())
        seats = seats[:n]

        async def count(t):
            return len((await post(c, "/tokenize", {"content": t}))["tokens"])

        # Unique tag so nothing from earlier runs is cached.
        tag = f"probe {time.time():.0f} {mode}"
        work = await load(PLAN, 6000, count, title=tag)
        renders = [(await post(c, "/apply-template", {"messages": prompts.round1_messages(work, s)}))["prompt"]
                   for s in seats]
        prefix = shared_prefix(renders)
        out = {"mode": mode, "slots": n, "prefix_tokens": await count(prefix)}

        # Reference: seat 0's prompt from scratch, no cache, in slot 0.
        ref = await greedy(c, renders[0], slot=0, cache=False)
        out["reference_s"] = ref["s"]

        t0 = time.monotonic()
        if mode == "warm-all":
            await asyncio.gather(*(post(c, "/completion", {"prompt": prefix, "n_predict": 0,
                                                            "cache_prompt": True, "id_slot": i})
                                   for i in range(n)))
            out["fill_s"] = round(time.monotonic() - t0, 2)
        else:
            await post(c, "/completion", {"prompt": prefix, "n_predict": 0, "cache_prompt": True, "id_slot": 0})
            out["warm_one_s"] = round(time.monotonic() - t0, 2)
            t1 = time.monotonic()
            saved = await post(c, "/slots/0?action=save", {"filename": "probe.bin"})
            out["save_s"] = round(time.monotonic() - t1, 2)
            out["save_report"] = saved
            restores = []
            for i in range(1, n):
                t2 = time.monotonic()
                r = await post(c, f"/slots/{i}?action=restore", {"filename": "probe.bin"})
                restores.append({"slot": i, "s": round(time.monotonic() - t2, 2), "report": r})
            out["restores"] = restores
            out["fill_s"] = round(time.monotonic() - t0, 2)

        # One greedy call per slot, all with seat 0's prompt, so each can be
        # compared with the reference token for token.
        results = await asyncio.gather(*(greedy(c, renders[0], slot=i) for i in range(n)))
        out["calls"] = [{"slot": i, "s": r["s"], "cached": r["cached"], "processed": r["processed"],
                         "matches_reference": r["text"] == ref["text"]} for i, r in enumerate(results)]
        out["reference_text"] = ref["text"][:120]
        mism = [r["text"][:120] for r in results if r["text"] != ref["text"]]
        if mism:
            out["mismatched_texts"] = mism
        print(json.dumps(out, indent=2))


if __name__ == "__main__":
    modes = ["warm-all", "restore"] if sys.argv[1] == "both" else [sys.argv[1]]
    for m in modes:
        asyncio.run(main(m))
