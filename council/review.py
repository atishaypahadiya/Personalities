"""The three stages of a review, run as barriers, every call saved as it lands."""

from __future__ import annotations

import asyncio
import json
import os
import random
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from . import prompts
from .cards import Card
from .inputs import Work
from .llm import Server

MAX_TOKENS = {"round1": 800, "cross": 1000, "chairman": 2500}
STAGE_NO = {"round1": 1, "cross": 2, "chairman": 3}
MIN_WARM_TOKENS = 256


class StageError(RuntimeError):
    pass


@dataclass
class Job:
    key: str          # seat id, or "chairman"
    name: str         # display name
    messages: list[dict]
    schema: dict
    temperature: float
    seed: int
    max_tokens: int
    path: Path
    extra: dict = field(default_factory=dict)


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False))
    tmp.replace(path)


def read_json(path: Path):
    return json.loads(path.read_text())


def shared_prefix(renders: list[str]) -> str:
    """Longest common start of the rendered prompts, cut back to a paragraph
    break so the warm-up ends on the same token boundary the real calls see."""
    common = os.path.commonprefix(renders)
    cut = common.rfind("\n\n")
    return common[: cut + 2] if cut > 0 else ""


def slugify(text: str) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:40].rstrip("-") or "review"


class Progress:
    def __init__(self, stream=sys.stderr):
        self.stream = stream

    def say(self, text: str) -> None:
        print(text, file=self.stream, flush=True)

    def call(self, stage: str, done: int, total: int, name: str, r: dict) -> None:
        cached, prompt = r.get("cached_tokens") or 0, r.get("prompt_tokens") or 0
        self.say(f"{stage:<9} {done:>2}/{total:<2}  {name:<34} {r['seconds']:6.1f}s"
                 f"  slot {r['slot']}  cached {cached}/{cached + prompt}")


async def run_stage(server: Server, stage: str, jobs: list[Job], progress: Progress) -> tuple[dict, dict]:
    """Run every job not already on disk, in parallel across the server's slots.
    Returns (results by key, stage stats)."""
    results = {j.key: read_json(j.path)["result"] for j in jobs if j.path.exists()}
    pending = [j for j in jobs if not j.path.exists()]
    stats: dict = {"calls": len(pending), "skipped": len(jobs) - len(pending)}
    if not pending:
        progress.say(f"{stage:<9} already done")
        return results, stats

    t0 = time.monotonic()
    renders = await asyncio.gather(*(server.render(j.messages) for j in pending))
    counts = await asyncio.gather(*(server.count(r) for r in renders))
    limit = server.settings["ctx_per_slot"]
    too_big = [(j.name, n) for j, n in zip(pending, counts) if n + j.max_tokens > limit]
    if too_big:
        detail = ", ".join(f"{name} {n}" for name, n in too_big)
        raise StageError(f"{stage}: prompts too long for {limit} tokens per slot "
                         f"(plus room to answer): {detail}. Lower --budget or raise --ctx-per-slot.")
    stats["prompt_tokens_max"] = max(counts)

    if len(pending) > 1:
        prefix = shared_prefix(list(renders))
        prefix_tokens = await server.count(prefix) if prefix else 0
        stats["shared_prefix_tokens"] = prefix_tokens
        if prefix_tokens >= MIN_WARM_TOKENS:
            stats["warm"] = await server.warm(prefix, len(pending))
            progress.say(f"{stage:<9} warmed {len(stats['warm']['slots'])} slots with "
                         f"{prefix_tokens} shared tokens in {stats['warm']['seconds']:.1f}s")

    done = 0

    async def one(job: Job) -> None:
        nonlocal done
        r = await server.chat(job.messages, schema=job.schema, temperature=job.temperature,
                              seed=job.seed, max_tokens=job.max_tokens)
        write_json(job.path, {"key": job.key, "name": job.name, "stage": stage,
                              "temperature": job.temperature, "messages": job.messages,
                              **job.extra, "result": r})
        results[job.key] = r
        done += 1
        progress.call(stage, done, len(pending), job.name, r)

    outcomes = await asyncio.gather(*(one(j) for j in pending), return_exceptions=True)
    failures = [(j.name, o) for j, o in zip(pending, outcomes) if isinstance(o, BaseException)]
    stats["wall_s"] = round(time.monotonic() - t0, 2)
    calls = [results[j.key] for j in pending if j.key in results]
    stats["prompt_tokens"] = sum(c.get("prompt_tokens") or 0 for c in calls)
    stats["cached_tokens"] = sum(c.get("cached_tokens") or 0 for c in calls)
    stats["generated_tokens"] = sum(c.get("generated_tokens") or 0 for c in calls)
    if "warm" in stats:
        need = stats["shared_prefix_tokens"] * 0.9
        stats["warm_reused"] = sum(1 for c in calls if (c.get("cached_tokens") or 0) >= need)
        if stats["warm_reused"] == 0 and calls:
            progress.say(f"{stage:<9} warning: no call reused the warm-up. If the server clears idle "
                         "slots, restart it with scripts/serve.sh (it passes --no-cache-idle-slots).")
    if failures:
        stats["failed"] = [f"{n}: {e}" for n, e in failures]
        raise StageError(f"{stage}: {len(failures)} call(s) failed: "
                         + "; ".join(f"{n}: {e}" for n, e in failures))
    return results, stats


def new_run(runs_dir: Path, work: Work, seats: list[Card], chair: Card, settings: dict,
            seed: int, budget: int) -> Path:
    stamp = datetime.now().strftime("%Y-%m-%d-%H%M%S")
    run_dir = runs_dir / f"{stamp}-{slugify(work.title)}"
    run_dir.mkdir(parents=True)
    (run_dir / "input.md").write_text(work.text)
    ids = [s.id for s in seats]
    random.Random(seed).shuffle(ids)
    meta = {
        "id": run_dir.name,
        "created": datetime.now().astimezone().isoformat(timespec="seconds"),
        "status": "running",
        "title": work.title,
        "source": work.source,
        "input": {"tokens": work.tokens, "original_tokens": work.original_tokens,
                  "cut": work.cut, "budget": budget},
        "seed": seed,
        "seats": [card_meta(c) for c in seats],
        "chairman": card_meta(chair),
        "labels": {chr(65 + i): sid for i, sid in enumerate(ids)},
        "server": settings,
        "stages": {},
    }
    write_json(run_dir / "run.json", meta)
    return run_dir


def card_meta(c: Card) -> dict:
    return {"id": c.id, "name": c.name, "revision": c.revision, "temperature": c.temperature}


def load_work(run_dir: Path, meta: dict) -> Work:
    inp = meta["input"]
    return Work(title=meta["title"], source=meta["source"], text=(run_dir / "input.md").read_text(),
                tokens=inp["tokens"], original_tokens=inp["original_tokens"], cut=inp["cut"])


async def review(server: Server, run_dir: Path, seats: list[Card], chair: Card,
                 progress: Progress) -> dict:
    meta = read_json(run_dir / "run.json")
    work = load_work(run_dir, meta)
    seed = meta["seed"]
    t_run = time.monotonic()

    def save(**changes) -> None:
        meta.update(changes)
        write_json(run_dir / "run.json", meta)

    def seed_for(stage: str, i: int) -> int:
        return seed + 1000 * STAGE_NO[stage] + i

    try:
        # Round 1: every seat alone.
        jobs = [Job(c.id, c.name, prompts.round1_messages(work, c), prompts.ROUND1_SCHEMA,
                    c.temperature, seed_for("round1", i), MAX_TOKENS["round1"],
                    run_dir / "round1" / f"{c.id}.json")
                for i, c in enumerate(seats)]
        answers, stats = await run_stage(server, "round1", jobs, progress)
        meta["stages"]["round1"] = stats
        save()
        answers = {k: v["content"] for k, v in answers.items()}

        # Cross-review: one shared, shuffled, name-scrubbed block for everyone.
        labels: dict[str, str] = meta["labels"]
        seat_to_label = {sid: lab for lab, sid in labels.items()}
        patterns = prompts.name_patterns(seats)
        scrubbed, scrub_count = {}, 0
        for sid, ans in answers.items():
            clean = {}
            for f in prompts.FIELDS:
                clean[f], n = prompts.scrub(ans[f], patterns)
                scrub_count += n
            scrubbed[sid] = clean
        order = sorted(labels.items())
        block = prompts.answers_block(order, scrubbed)
        all_labels = [lab for lab, _ in order]
        jobs = [Job(c.id, c.name,
                    prompts.cross_messages(work, c, seat_to_label[c.id], block),
                    prompts.cross_schema([l for l in all_labels if l != seat_to_label[c.id]]),
                    c.temperature, seed_for("cross", i), MAX_TOKENS["cross"],
                    run_dir / "cross" / f"{c.id}.json", extra={"own_label": seat_to_label[c.id]})
                for i, c in enumerate(seats)]
        crosses, stats = await run_stage(server, "cross", jobs, progress)
        stats["names_scrubbed"] = scrub_count
        meta["stages"]["cross"] = stats
        save()
        crosses = {k: v["content"] for k, v in crosses.items()}

        # Angle map: the chairman alone, names restored.
        job = Job("chairman", chair.name,
                  prompts.chair_messages(work, chair, seats, answers, crosses, labels),
                  prompts.chair_schema([c.name for c in seats]),
                  chair.temperature, seed_for("chairman", 0), MAX_TOKENS["chairman"],
                  run_dir / "chairman.json")
        _, stats = await run_stage(server, "chairman", [job], progress)
        meta["stages"]["chairman"] = stats
        save(status="done", finished=datetime.now().astimezone().isoformat(timespec="seconds"),
             last_session_s=round(time.monotonic() - t_run, 2))
    except BaseException:
        save(status="incomplete", last_session_s=round(time.monotonic() - t_run, 2))
        raise
    return meta
