"""The three stages of a review, run as barriers, every call saved as it lands."""

from __future__ import annotations

import asyncio
import json
import os
import random
import re
import sys
import time
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

from . import prompts
from .sameness import sameness
from .checks import (GOOD_SOURCES, check_answer, check_chairman, check_cross, lone_point_refs,
                     seat_words, tally)
from .cards import Card
from .inputs import Work, fit
from .llm import CallError, Server, describe

# Measured on full runs: round one ~400 tokens (two of eleven hit 800 and
# retried), cross-review 400-1100 (three of eleven hit 1400; up to 8 long
# points), chairman ~1700-1900. A cut-off answer is regenerated in full, so
# caps sit well above what's been seen.
MAX_TOKENS = {"round1": 1200, "cross": 2200, "chairman": 2000, "repair": 2000}
STAGE_NO = {"round1": 1, "cross": 2, "chairman": 3, "repair": 4}
MIN_WARM_TOKENS = 256


class StageError(RuntimeError):
    def __init__(self, message: str, *, stage: str | None = None, stats: dict | None = None):
        super().__init__(message)
        self.stage = stage
        self.stats = stats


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
    prefer_slot: int | None = None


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


STEP_MARKERS = ("</work>\n\n", "</answers>\n\n")


def warm_steps(prefix: str) -> list[str]:
    """Points inside the shared prefix where a later stage's prompt will diverge:
    the end of the work (cross-review continues from round one there) and the
    end of the answer block (the chairman continues from cross-review there)."""
    steps = []
    for m in STEP_MARKERS:
        i = prefix.find(m)
        if i >= 0 and i + len(m) < len(prefix):
            steps.append(prefix[: i + len(m)])
    return sorted(steps, key=len)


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
            w = stats["warm"] = await server.warm(prefix, len(pending), steps=warm_steps(prefix))
            how = {"restore": f"read once, restored into {len(w['slots']) - 1}",
                   "process": "each slot read it", "mixed": "partly restored"}[w["method"]]
            progress.say(f"{stage:<9} warmed {len(w['slots'])} slots with {prefix_tokens} shared "
                         f"tokens in {w['seconds']:.1f}s ({how})")
            if w.get("fallback"):
                progress.say(f"{stage:<9} slot restore unavailable: {w['fallback']}")

    done = 0

    async def one(job: Job) -> None:
        nonlocal done
        r = await server.chat(job.messages, schema=job.schema, temperature=job.temperature,
                              seed=job.seed, max_tokens=job.max_tokens, prefer_slot=job.prefer_slot)
        write_json(job.path, {"key": job.key, "name": job.name, "stage": stage,
                              "temperature": job.temperature, "messages": job.messages,
                              **job.extra, "result": r})
        results[job.key] = r
        done += 1
        progress.call(stage, done, len(pending), job.name, r)

    outcomes = await asyncio.gather(*(one(j) for j in pending), return_exceptions=True)
    failures = [(j, o) for j, o in zip(pending, outcomes) if isinstance(o, BaseException)]
    for j, e in failures:
        record = e.record() if isinstance(e, CallError) else {"kind": type(e).__name__, "status": None,
                                                               "message": describe(e)}
        write_json(j.path.parent.parent / "errors" / f"{stage}-{j.key}.json",
                   {"stage": stage, "key": j.key, "name": j.name, "slot_count": server.settings["slots"],
                    "at": datetime.now().astimezone().isoformat(timespec="seconds"), **record})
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
        stats["failed"] = [{"key": j.key, "message": describe(e) if not isinstance(e, CallError) else str(e),
                            "status": getattr(e, "status", None)} for j, e in failures]
        kinds = sorted({str(e) if isinstance(e, CallError) else describe(e) for _, e in failures})
        detail = kinds[0] if len(kinds) == 1 else "; ".join(f"{j.name}: {describe(e)}" for j, e in failures)
        raise StageError(f"{stage}: {len(failures)} of {len(pending)} call(s) failed: {detail}",
                         stage=stage, stats=stats)
    return results, stats


CONTEXT_MARGIN = 64
MIN_CHAIR_WORK_TOKENS = 500


async def fit_chairman(server: Server, work: Work, chair: Card, seats: list[Card],
                       block: str, crosses: dict, labels: dict) -> tuple[Work, dict]:
    """The chairman's prompt is everything both rounds said plus the work. If that
    is over the slot's context, keep all the seats' words and trim the work.
    Trimming changes the shared prefix, so a trimmed chairman runs without cache."""
    limit = server.settings["ctx_per_slot"] - MAX_TOKENS["chairman"] - CONTEXT_MARGIN

    async def size(w: Work) -> int:
        msgs = prompts.chair_messages(w, chair, seats, block, crosses, labels)
        return await server.count(await server.render(msgs))

    full = await size(work)
    if full <= limit:
        return work, {"work_tokens": work.tokens, "work_cut": False}
    overhead = await size(replace(work, text=""))
    room = limit - overhead
    if room < MIN_CHAIR_WORK_TOKENS:
        raise StageError(f"chairman: the council's answers alone take {overhead} tokens, leaving {room} "
                         f"for the work within {server.settings['ctx_per_slot']} per slot. "
                         "Raise --ctx-per-slot in scripts/serve.sh or run fewer seats.")
    text, tokens, _, _ = await fit(work.text, room, server.count)
    return replace(work, text=text, tokens=tokens, cut=True), {"work_tokens": tokens, "work_cut": True}


def new_run(runs_dir: Path, work: Work, seats: list[Card], chair: Card, settings: dict,
            seed: int, budget: int, name: str | None = None) -> Path:
    stamp = datetime.now().strftime("%Y-%m-%d-%H%M%S")
    run_dir = runs_dir / (name or f"{stamp}-{slugify(work.title)}")
    run_dir.mkdir(parents=True)
    (run_dir / "input.md").write_text(work.text)
    ids = [s.id for s in seats]
    random.Random(seed).shuffle(ids)
    meta = {
        "id": run_dir.name,
        "created": datetime.now().astimezone().isoformat(timespec="seconds"),
        "status": "running",
        "title": work.title,
        "about": work.about,
        "source": work.source,
        "input": {"tokens": work.tokens, "original_tokens": work.original_tokens,
                  "cut": work.cut, "budget": budget,
                  # Runs from before this field: URL digests were version 1.
                  "digest": work.digest or {"kind": "unknown", "version": None}},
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
    return {"id": c.id, "name": c.name, "kind": c.kind, "revision": c.revision,
            "temperature": c.temperature, "shape": c.shape}


def load_work(run_dir: Path, meta: dict) -> Work:
    inp = meta["input"]
    return Work(title=meta["title"], source=meta["source"], text=(run_dir / "input.md").read_text(),
                tokens=inp["tokens"], original_tokens=inp["original_tokens"], cut=inp["cut"],
                about=meta.get("about", ""))


async def settle_singletons(server: Server, run_dir: Path, job: Job, first: dict, seats: list[Card],
                            labels: dict, seed: int, progress: Progress, record) -> tuple[dict, dict]:
    """A singleton must stand alone. If any refers to other seats, the chairman
    gets one follow-up call to fix them (on its own slot, so it reads from
    cache). Any still referring to other seats are dropped from the map and
    kept in the record. Returns (the map to report, what happened)."""
    name_of = {lab: next(c.name for c in seats if c.id == sid) for lab, sid in labels.items()}
    names = [c.name for c in seats]

    def offenders(m: dict) -> list[tuple[int, list[str]]]:
        found = []
        for n, s in enumerate(m["singletons"]):
            refs = lone_point_refs(s["point"], name_of.get(s["seat"], s["seat"]), names)
            if refs:
                found.append((n, refs))
        return found

    final = first["content"]
    bad = offenders(final)
    lone = {"first_map": len(bad), "repaired": False, "removed": []}
    if bad:
        progress.say(f"check     chairman: {len(bad)} of {len(final['singletons'])} singletons refer to "
                     "other seats; asking the chairman to fix them")
        listing = [f'{final["singletons"][n]["point"]} (refers to: {", ".join(r)})' for n, r in bad]
        rjob = Job("repair", f"{job.name}, fixing singletons", prompts.repair_messages(job.messages, final, listing),
                   job.schema, job.temperature, seed, MAX_TOKENS["repair"], run_dir / "chairman-repair.json",
                   prefer_slot=first.get("slot"))
        try:
            out, stats = await run_stage(server, "repair", [rjob], progress)
            record("repair", stats)
            final, lone["repaired"] = out["repair"]["content"], True
            bad = offenders(final)
        except (StageError, CallError) as e:
            progress.say(f"check     chairman: the fix call failed ({describe(e)}); dropping those singletons")
    if bad:
        drop = {n for n, _ in bad}
        lone["removed"] = [{**final["singletons"][n], "refers_to": r} for n, r in bad]
        final = {**final, "singletons": [s for n, s in enumerate(final["singletons"]) if n not in drop]}
        progress.say(f"check     chairman: dropped {len(drop)} singletons that still refer to other seats")
    return final, lone


def report_checks(progress: Progress, stage: str, checks: dict) -> None:
    t = tally(checks)
    bad = {s: n for s, n in t["quotes"].items() if s not in GOOD_SOURCES}
    if bad:
        progress.say(f"check     {stage}: of {t['total']} quotes, "
                     + ", ".join(f"{n} {s}" for s, n in sorted(bad.items())))
    if t["cut"]:
        progress.say(f"check     {stage}: {t['cut']} points cut at the length limit")
    if t["copied"]:
        progress.say(f"check     {stage}: {t['copied']} points only copy text instead of saying something")
    if t["banned"]:
        progress.say(f"check     {stage}: stock phrases in {t['banned']} answers: "
                     + "; ".join(f"{sid}: {', '.join(c['banned'])}" for sid, c in checks.items() if c["banned"]))


async def review(server: Server, run_dir: Path, seats: list[Card], chair: Card,
                 progress: Progress) -> dict:
    meta = read_json(run_dir / "run.json")
    work = load_work(run_dir, meta)
    seed = meta["seed"]
    t_run = time.monotonic()

    def save(**changes) -> None:
        meta.update(changes)
        write_json(run_dir / "run.json", meta)

    def record(stage: str, stats: dict) -> None:
        """Keep what an earlier session measured when a resumed stage had
        nothing (or only part) left to run."""
        old = meta["stages"].get(stage)
        if old and stats["calls"] == 0:
            return
        if old and stats.get("skipped"):
            stats["earlier"] = old
        meta["stages"][stage] = stats

    def seed_for(stage: str, i: int) -> int:
        return seed + 1000 * STAGE_NO[stage] + i

    try:
        # Round 1: every seat alone.
        jobs = [Job(c.id, c.name, prompts.round1_messages(work, c), prompts.round1_schema(c.shape),
                    c.temperature, seed_for("round1", i), MAX_TOKENS["round1"],
                    run_dir / "round1" / f"{c.id}.json")
                for i, c in enumerate(seats)]
        answers, stats = await run_stage(server, "round1", jobs, progress)
        record("round1", stats)
        save()
        answers = {k: v["content"] for k, v in answers.items()}

        # Quotes must be in the work; stock phrases are counted. Both are
        # flagged, never fixed, so the report shows what the seat really said.
        seen = f"What this is: {work.about}\n{work.text}"  # the work as the seats were shown it
        meta["checks"] = {"round1": {
            c.id: check_answer(answers[c.id], c, [
                ("work", seen), ("card", c.body),
                ("prompt", prompts.COUNCIL_SYSTEM + prompts.ROUND1_RULES + prompts.round1_task(c.shape))],
                prompts.POINT_MAX["round1"])
            for c in seats}}
        meta["sameness"] = sameness(answers)
        save()
        report_checks(progress, "round1", meta["checks"]["round1"])

        # Cross-review: one shared, shuffled, name-scrubbed block for everyone.
        labels: dict[str, str] = meta["labels"]
        seat_to_label = {sid: lab for lab, sid in labels.items()}
        patterns = prompts.name_patterns(seats)
        scrubbed, scrub_count = {}, 0
        for sid, ans in answers.items():
            clean = {}
            for f, part in ans.items():
                point, n = prompts.scrub(part["point"], patterns)
                quote, m = prompts.scrub(part["quote"], patterns)
                clean[f] = {"quote": quote, "point": point}
                scrub_count += n + m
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
        record("cross", stats)
        save()
        crosses = {k: v["content"] for k, v in crosses.items()}
        meta["checks"]["cross"] = {
            c.id: check_cross(crosses[c.id], c, [
                ("work", seen), ("answers", block), ("card", c.body),
                ("prompt", prompts.COUNCIL_SYSTEM + prompts.CROSS_RULES + prompts.CROSS_TASK)],
                prompts.POINT_MAX["cross"])
            for c in seats}
        save()
        report_checks(progress, "cross", meta["checks"]["cross"])

        # Angle map: the chairman alone, names restored. Its prompt grows with
        # every seat, so if it doesn't fit, the work is trimmed for this stage only.
        chair_work, work_stats = await fit_chairman(server, work, chair, seats, block, crosses, labels)
        job = Job("chairman", chair.name,
                  prompts.chair_messages(chair_work, chair, seats, block, crosses, labels),
                  prompts.chair_schema(sorted(labels)),
                  chair.temperature, seed_for("chairman", 0), MAX_TOKENS["chairman"],
                  run_dir / "chairman.json")
        if work_stats["work_cut"]:
            progress.say(f"chairman  work trimmed to {work_stats['work_tokens']} of {work.tokens} tokens "
                         f"to fit {server.settings['ctx_per_slot']} per slot")
        chair_out, stats = await run_stage(server, "chairman", [job], progress)
        record("chairman", {**stats, **work_stats})
        final, lone = await settle_singletons(server, run_dir, job, chair_out["chairman"], seats, labels,
                                              seed_for("repair", 0), progress, record)
        write_json(run_dir / "angle-map.json", final)
        words = {seat_to_label[c.id]: seat_words(answers[c.id], crosses[c.id]) for c in seats}
        meta["checks"]["chairman"] = attribution = check_chairman(final, words)
        attribution["lone"] = lone
        flat = attribution["singletons"] + [o for side in attribution["clashes"] for o in side]
        wrong = [o for o in flat if o != "ok"]
        if wrong:
            progress.say(f"check     chairman: {len(wrong)} of {len(flat)} attributions not in that seat's words")
        save(status="done", finished=datetime.now().astimezone().isoformat(timespec="seconds"),
             last_session_s=round(time.monotonic() - t_run, 2))
    except BaseException as e:
        if isinstance(e, StageError) and e.stage and e.stats:
            record(e.stage, e.stats)
        save(status="incomplete", last_session_s=round(time.monotonic() - t_run, 2))
        raise
    return meta
