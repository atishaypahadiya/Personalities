"""The three stages of a review, run as barriers, every call saved as it lands."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import random
import re
import shutil
import sys
import time
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path

from . import checklist, leads, prompts
from .sameness import sameness
from .checks import (GOOD_SOURCES, RULE_LINES, check_answer, check_chairman, check_cross, lone_point_refs, strip_echoed_labels,
                     map_rules, rule_counts, seat_words, tally)
from .cards import Card, review_settings
from .inputs import Work, fit
from .llm import CallError, Server, describe
from .paths import make_dir
from .provenance import code_record
from .recruiter import CORE
from .runlock import writes

# Measured on full runs: round one ~400 tokens (two of eleven hit 800 and
# retried), cross-review 400-1100 (three of eleven hit 1400; up to 8 long
# points), chairman ~1700-1900. A cut-off answer is regenerated in full, so
# caps sit well above what's been seen.
# The chairman's map also lists the IDs behind every entry and a dropped list,
# which adds roughly 400-800 tokens to the ~1800 a map took before.
MAX_TOKENS = {"items": 1000, "checklist": 2500, "leads": 6000, "round1": 1200, "cross": 2200, "chairman": 4000, "repair": 4000, "place": 2000}
STAGE_NO = {"round1": 1, "cross": 2, "chairman": 3, "repair": 4, "place": 5, "leads": 6, "items": 7, "checklist": 8}
MIN_WARM_TOKENS = 256


def round1_room(shape: str) -> int:
    """Output room for a round-one answer: long lists need more than the four-part answers do."""
    # Twelve-point answers averaged about 940 tokens and hit the 1,200 cap in 3% of calls, each regenerated in full.
    return max(MAX_TOKENS["round1"], 200 * len(prompts.SHAPES[shape]))


def card_offsets(card_ids: list[str]) -> dict[str, int]:
    """Each card's round-one seed offset: the core cards' are the same on every panel."""
    # Keyed by id, not position, so a core card answers the same request with the same seed on any
    # panel; under 1000 to stay inside the stage's band. Core first, then the rest in id order, each
    # clash moved to the next free offset, so no two seats in a run share a seed.
    taken: dict[str, int] = {}
    for cid in sorted(card_ids, key=lambda c: (c not in CORE, CORE.index(c) if c in CORE else 0, c)):
        off = int(hashlib.sha256(cid.encode()).hexdigest(), 16) % 1000
        while off in taken.values():
            off = (off + 1) % 1000
        taken[cid] = off
    return taken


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


STEP_MARKERS = ("</work>\n\n", "</leads>\n\n", "</answers>\n\n")
# Only used when the checklist block is in the prompt, so a work that happens to contain the tag
# warms exactly as it did before the checklist existed.
CHECKLIST_MARKER = "</checklist>\n\n"


def warm_steps(prefix: str, extra: tuple[str, ...] = ()) -> list[str]:
    """Points inside the shared prefix where a later stage's prompt will diverge:
    the end of the work (cross-review continues from round one there) and the
    end of the answer block (the chairman continues from cross-review there)."""
    steps = []
    for m in STEP_MARKERS + extra:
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


# Room held for a picture's tokens, which the server adds after rendering;
# scripts/serve.sh --mmproj caps a picture at this many with --image-max-tokens.
PICTURE_TOKENS = 2048


def without_pictures(messages: list[dict]) -> list[dict]:
    """Messages as saved with each call: the picture is in the run folder, so its
    data isn't copied into every call's file."""
    def part(p: dict) -> dict:
        return {"type": "image_url", "image_url": {"url": "(the run's input picture)"}} if p.get("type") == "image_url" else p
    return [{**m, "content": [part(p) for p in m["content"]]} if isinstance(m["content"], list) else m
            for m in messages]


async def run_stage(server: Server, stage: str, jobs: list[Job], progress: Progress,
                    markers: tuple[str, ...] = ()) -> tuple[dict, dict]:
    """Run every job not already on disk, in parallel across the server's slots.
    Returns (results by key, stage stats)."""
    results = {j.key: read_json(j.path)["result"] for j in jobs if j.path.exists()}
    pending = [j for j in jobs if not j.path.exists()]
    stats: dict = {"calls": len(pending), "skipped": len(jobs) - len(pending)}
    if not pending:
        progress.say(f"{stage:<9} already done")
        return results, stats

    t0 = time.monotonic()
    retried_before = server.retried
    renders = await asyncio.gather(*(server.render(j.messages) for j in pending))
    counts = await asyncio.gather(*(server.count(r) for r in renders))
    counts = [n + PICTURE_TOKENS * any(isinstance(m["content"], list) for m in j.messages)
              for j, n in zip(pending, counts)]
    limit = server.settings["ctx_per_slot"]
    too_big = [(j.name, n) for j, n in zip(pending, counts) if n + j.max_tokens > limit]
    if too_big:
        detail = ", ".join(f"{name} {n}" for name, n in too_big)
        raise StageError(f"{stage}: prompts too long for {limit} tokens per slot "
                         f"(plus room to answer): {detail}. Lower --budget or raise --ctx-per-slot.")
    stats["prompt_tokens_max"] = max(counts)

    # The server's own picture tokens aren't in a rendered prompt, and a text-only
    # warm-up can't hold the picture, so stages with one skip the warm-up.
    has_picture = any(isinstance(m["content"], list) for j in pending for m in j.messages)
    if has_picture:
        stats["warm_skipped"] = "picture"
    if len(pending) > 1 and not has_picture:
        prefix = shared_prefix(list(renders))
        prefix_tokens = await server.count(prefix) if prefix else 0
        stats["shared_prefix_tokens"] = prefix_tokens
        if prefix_tokens >= MIN_WARM_TOKENS:
            w = stats["warm"] = await server.warm(prefix, len(pending), steps=warm_steps(prefix, markers))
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
                              "temperature": job.temperature, "messages": without_pictures(job.messages),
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
    # The server's own count, so retries of warm-ups, renders and calls that later failed count too.
    if retried := server.retried - retried_before:
        stats["retries"] = retried
        progress.say(f"{stage:<9} {retried} server call(s) retried after a dropped connection or server error")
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


def same_requests(jobs: list[Job]) -> None:
    """Stop if a saved call answered a different prompt from the one this run would send."""
    # Comparing the prompts themselves covers the title, the about line, leads, the checklist and code changes.
    if bad := [j.name for j in jobs if j.path.exists() and (
            (d := read_json(j.path))["messages"] != without_pictures(j.messages) or d["temperature"] != j.temperature)]:
        raise StageError(f"the reused answers of {', '.join(bad)} came from a different prompt")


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
        return await server.count(await server.render(msgs)) + (PICTURE_TOKENS if w.image else 0)

    full = await size(work)
    if full <= limit:
        return work, {"work_tokens": work.tokens, "work_cut": False}
    overhead = await size(replace(work, text=""))
    room = limit - overhead
    if room < MIN_CHAIR_WORK_TOKENS:
        if work.image:
            raise StageError(f"chairman: the council's answers and the picture take {overhead} tokens, over "
                             f"{server.settings['ctx_per_slot']} per slot. Raise --ctx-per-slot in scripts/serve.sh "
                             "or run fewer seats.")
        raise StageError(f"chairman: the council's answers alone take {overhead} tokens, leaving {room} "
                         f"for the work within {server.settings['ctx_per_slot']} per slot. "
                         "Raise --ctx-per-slot in scripts/serve.sh or run fewer seats.")
    text, tokens, _, _ = await fit(work.text, room, server.count)
    return replace(work, text=text, tokens=tokens, cut=True), {"work_tokens": tokens, "work_cut": True}


def new_run(runs_dir: Path, work: Work, seats: list[Card], chair: Card, settings: dict,
            seed: int, budget: int, name: str | None = None, leads: bool | None = None,
            checklist: bool | None = None, round_one_only: bool = False, round1_seeds: str = "card",
            cross_review: bool = True, cross_cap: int = prompts.CROSS_CAP, no_map: bool = False) -> Path:
    stamp = datetime.now().strftime("%Y-%m-%d-%H%M%S")
    run_dir = runs_dir / (name or f"{stamp}-{slugify(work.title)}")
    # Two reviews of one source can start in the same second (a quick --like rerun, say).
    n = 2
    while not name and run_dir.exists():
        run_dir, n = runs_dir / f"{stamp}-{slugify(work.title)}-{n}", n + 1
    make_dir(runs_dir)
    run_dir.mkdir(parents=True)
    (run_dir / "input.md").write_text(work.text)
    picture = None
    if work.image:
        picture = "input" + Path(work.image).suffix.lower()
        shutil.copyfile(work.image, run_dir / picture)
    ids = [s.id for s in seats]
    random.Random(seed).shuffle(ids)
    meta = {
        "id": run_dir.name,
        "created": datetime.now().astimezone().isoformat(timespec="seconds"),
        "status": "running",
        "title": work.title,
        "about": work.about,
        **({"pinned": True} if work.pinned else {}),
        "source": work.source,
        "input": {"tokens": work.tokens, "original_tokens": work.original_tokens,
                  "cut": work.cut, "budget": budget,
                  **({"left_out": work.left_out} if work.left_out else {}),
                  **({"partial": True} if work.partial else {}),
                  **({"cut_pct": work.cut_pct} if work.cut_pct else {}),
                  # Runs from before this field: URL digests were version 1.
                  "digest": work.digest or {"kind": "unknown", "version": None},
                  **({"image": picture} if picture else {}),
                  # Written only when found, so it reads the same in runs from before the check.
                  **({"addressed_to_ai": work.addressed} if work.addressed else {}),
                  **({"invisible": work.invisible} if work.invisible else {}),
                  **({"comments": work.comments} if work.comments else {})},
        # Factual checks on the work (facts.py): reported directly, no model decides them.
        "found": work.found,
        "profile": work.profile,
        "seed": seed,
        "seats": [card_meta(c) for c in seats],
        "chairman": card_meta(chair),
        "labels": {chr(65 + i): sid for i, sid in enumerate(ids)},
        # Decided when the run starts, so a resumed run never shows leads to only some seats. By default
        # a one-line question or decision skips it: there are no two statements of one fact to compare.
        "leads": {"on": (review_settings().get("leads", False)
                         and (work.digest or {}).get("kind") not in ("question", "decision"))
                  if leads is None else leads},
        "checklist": checklist_meta(review_settings().get("checklist", False) if checklist is None else checklist),
        "server": settings,
        "stages": {},
        # A run.json without this key ran position seeds; a resume keeps whichever the run started with.
        "round1_seeds": round1_seeds,
        "code": code_record(),
    }
    if round_one_only:
        meta["round_one_only"] = True
    if not cross_review or cross_cap == 0:
        meta["cross_review"] = False
    elif cross_cap != prompts.CROSS_CAP:
        meta["cross_cap"] = cross_cap
    if no_map:
        meta["no_map"] = True
    write_json(run_dir / "run.json", meta)
    return run_dir


async def checklist_stage(server: Server, run_dir: Path, work: Work, meta: dict, progress: Progress,
                          record, seed_for) -> None:
    """Fills work.missing; a failed call leaves the review without them, as a failed facts check does."""
    if meta["checklist"].get("prompt") not in (None, checklist.prompt_hash()):
        # Saved calls from the old prompts would be mixed with new ones under one label.
        raise RuntimeError(f"the checklist prompts changed since this run started ({meta['checklist']['prompt']}, "
                           f"now {checklist.prompt_hash()}); restore them or start the run again")
    stage = "items"
    try:
        item_job = Job("items", "checklist items", checklist.items_messages(work.about, work.text),
                       checklist.ITEMS_SCHEMA, 0.0, seed_for("items", 0), MAX_TOKENS["items"],
                       run_dir / "checklist" / "items.json")
        out, stats = await run_stage(server, "items", [item_job], progress)
        record("items", stats)
        items = checklist.parse_items(out["items"]["content"])
        if not items:
            raise StageError("items: the checklist came back empty", stage="items", stats={"calls": 0})
        stage = "checklist"
        parts = checklist.parts(work.text)
        jobs = [Job(f"part-{i + 1}", f"checklist {i + 1}/{len(parts)}",
                    checklist.check_messages(p, work.about, items, i, len(parts)), checklist.check_schema(len(items)),
                    0.0, seed_for("checklist", i), MAX_TOKENS["checklist"], run_dir / "checklist" / f"part-{i + 1}.json")
                for i, p in enumerate(parts)]
        out, stats = await run_stage(server, "checklist", jobs, progress)
        record("checklist", stats)
    except (StageError, CallError) as e:
        meta["checklist"]["failed"] = str(e)
        record(stage, getattr(e, "stats", None) or {"calls": 0})
        progress.say(f"{'checklist':<9} skipped: {e}")
        return
    meta["checklist"].pop("failed", None)
    work.missing, counts = checklist.missing(items, [out[j.key]["content"] for j in jobs], work.text)
    meta["checklist"].update(counts, prompt=checklist.prompt_hash(), parts=len(parts))
    write_json(run_dir / "checklist.json", {"items": items, "missing": work.missing})
    progress.say(f"{'checklist':<9} {counts['missing']} of {counts['items']} items not shown present "
                 f"({counts['unshown']} claims without a quote in the work)")


def checklist_meta(on: bool) -> dict:
    """Its prompts' hash is fixed when the run starts, so a resume can tell if they changed."""
    return {"on": True, "prompt": checklist.prompt_hash()} if on else {"on": False}


def card_meta(c: Card) -> dict:
    return {"id": c.id, "name": c.name, "kind": c.kind, "revision": c.revision,
            "temperature": c.temperature, "shape": c.shape}


def load_work(run_dir: Path, meta: dict) -> Work:
    inp = meta["input"]
    return Work(title=meta["title"], source=meta["source"], text=(run_dir / "input.md").read_text(),
                tokens=inp["tokens"], original_tokens=inp["original_tokens"], cut=inp["cut"],
                about=meta.get("about", ""), pinned=bool(meta.get("pinned")), profile=meta.get("profile"),
                image=str(run_dir / inp["image"]) if inp.get("image") else None)


def accounted(m: dict) -> set[str]:
    """IDs the map places somewhere: an entry or the dropped list."""
    ids = {i for s in m.get("singletons", []) for i in s.get("ids", [])}
    ids |= {i for a in m.get("agreed", []) for i in a.get("ids", [])}
    ids |= {i for c in m.get("clashes", []) for side in c["sides"] for i in side.get("ids", [])}
    ids |= {i for d in m.get("dropped", []) for i in d.get("ids", [])}
    return ids


def repeated(m: dict) -> list[str]:
    """IDs the map places in more than one entry (each belongs in exactly one)."""
    seen: dict[str, int] = {}
    groups = ([s.get("ids", []) for s in m.get("singletons", [])] + [a.get("ids", []) for a in m.get("agreed", [])]
              + [side.get("ids", []) for c in m.get("clashes", []) for side in c["sides"]]
              + [d.get("ids", []) for d in m.get("dropped", [])])
    for g in groups:
        for i in set(g):
            seen[i] = seen.get(i, 0) + 1
    return sorted(i for i, n in seen.items() if n > 1)


def place_once(m: dict) -> tuple[dict, list[dict]]:
    """Each ID in exactly one place, by the order clash > agreed > singleton >
    dropped: an ID already placed higher leaves every later group. Within a
    kind the first group keeps it. A group left with no IDs goes; a clash left
    with fewer than two sides goes too, and its remaining IDs are freed for the
    groups below. Returns the map and what was removed, as {id, from}."""
    taken: set[str] = set()
    removed: list[dict] = []

    def keep(ids: list[str], where: str) -> list[str]:
        out = []
        for i in ids:
            if i in taken or i in out:
                removed.append({"id": i, "from": where})
            else:
                out.append(i)
        return out

    clashes = []
    for c in m.get("clashes", []):
        before = set(taken)
        sides = [{**side, "ids": ids} for side in c["sides"] if (ids := keep(side.get("ids", []), "clash"))]
        taken |= {i for side in sides for i in side["ids"]}
        if len(sides) >= 2:
            clashes.append({**c, "sides": sides})
        else:
            taken = before  # the clash is gone; what it held can be placed below
    out = {**m, "clashes": clashes}
    for kind, where in (("agreed", "agreed"), ("singletons", "singleton"), ("dropped", "dropped")):
        groups = []
        for g in m.get(kind, []):
            if ids := keep(g.get("ids", []), where):
                taken |= set(ids)
                groups.append({**g, "ids": ids})
        out[kind] = groups
    return out, removed


OVERTURNED = "overturned in cross-review"


def merge_placements(m: dict, placements: list[dict], missing: list[str],
                     new_finds: frozenset[str] = frozenset()) -> tuple[dict, dict]:
    """Add each missing ID where the placement call put it. Only IDs that were
    missing are placed, each once (the first placement wins). `new_finds` are
    "missed" notes, which no seat had raised, so nothing overturned them: that
    reason is refused for them and they stay unplaced. Returns the map and a
    record: how many were asked, placed in an entry, dropped by reason, and any
    placement that was ignored."""
    m = json.loads(json.dumps(m))
    want, done = set(missing), set()
    rec = {"asked": len(missing), "to_entry": 0, "dropped": {}, "ignored": []}
    for p in placements:
        i, to = p.get("id"), p.get("to", "")
        if i not in want or i in done:
            rec["ignored"].append(p)
            continue
        if to.startswith("dropped: "):
            reason = to[len("dropped: "):]
            if reason == OVERTURNED and i in new_finds:
                rec["ignored"].append(p)
                continue
            group = next((d for d in m.setdefault("dropped", []) if d["reason"] == reason), None)
            if group is None:
                m["dropped"].append(group := {"ids": [], "reason": reason})
            group["ids"].append(i)
            rec["dropped"][reason] = rec["dropped"].get(reason, 0) + 1
        elif mt := re.fullmatch(r"agreed (\d+)", to):
            n = int(mt.group(1)) - 1
            if not 0 <= n < len(m.get("agreed", [])):
                rec["ignored"].append(p)
                continue
            m["agreed"][n]["ids"].append(i)
            rec["to_entry"] += 1
        elif mt := re.fullmatch(r"clash (\d+), side (\d+)", to):
            n, k = int(mt.group(1)) - 1, int(mt.group(2)) - 1
            if not (0 <= n < len(m.get("clashes", [])) and 0 <= k < len(m["clashes"][n]["sides"])):
                rec["ignored"].append(p)
                continue
            m["clashes"][n]["sides"][k]["ids"].append(i)
            rec["to_entry"] += 1
        else:
            rec["ignored"].append(p)
            continue
        done.add(i)
    return m, rec


def split_missing(missing: list[str], all_ids: list[str]) -> dict:
    """Unplaced IDs counted apart: seat points from round one, and cross-review
    notes. A map can lose many notes and still be whole; it can't lose seat points."""
    seat = [i for i in missing if not prompts.is_note(i)]
    return {"seat_points": sum(not prompts.is_note(i) for i in all_ids), "missing_seat": seat,
            "cross_notes": sum(prompts.is_note(i) for i in all_ids),
            "missing_cross": [i for i in missing if prompts.is_note(i)]}


def unoverturn(m: dict, new_finds: frozenset[str]) -> tuple[dict, list[str]]:
    """Take "missed" notes out of the "overturned in cross-review" drop group:
    a note raising something no answer did can't have been overturned."""
    taken = [i for d in m.get("dropped", []) if d["reason"] == OVERTURNED for i in d["ids"] if i in new_finds]
    if not taken:
        return m, []
    dropped = [{**d, "ids": [i for i in d["ids"] if i not in new_finds]} if d["reason"] == OVERTURNED else d
               for d in m["dropped"]]
    return {**m, "dropped": [d for d in dropped if d["ids"]]}, taken


async def settle_map(server: Server, run_dir: Path, job: Job, first: dict, seats: list[Card],
                     labels: dict, all_ids: list[str], seed: int, progress: Progress,
                     record, new_finds: frozenset[str] = frozenset()) -> tuple[dict, dict, dict]:
    """Two rules the schema can't enforce: a singleton stands alone, and every
    seat point is accounted for. If either fails, the chairman gets one
    follow-up call covering both (on its own slot, so it reads from cache).
    Singletons still referring to other seats are then dropped from the map and
    kept in the record; IDs still missing are recorded. Returns (the map to
    report, singleton record, ID record)."""
    name_of = {lab: next(c.name for c in seats if c.id == sid) for lab, sid in labels.items()}
    names = [c.name for c in seats]

    def offenders(m: dict) -> list[tuple[int, list[str]]]:
        found = []
        for n, s in enumerate(m["singletons"]):
            refs = lone_point_refs(s["point"], name_of.get(s["seat"], s["seat"]), names)
            if refs:
                found.append((n, refs))
        return found

    def missing(m: dict) -> list[str]:
        have = accounted(m)
        return [i for i in all_ids if i not in have]

    final = first_map = first["content"]
    bad, gone = offenders(final), missing(final)
    lone = {"first_map": len(bad), "repaired": False, "removed": []}
    ids = {"total": len(all_ids), "missing_first": gone, "missing": gone, "repaired": False}
    if bad:
        # Singletons that refer to other seats need rewriting, so this call
        # returns the whole map. Points it leaves out are placed next.
        progress.say(f"check     chairman: {len(bad)} of {len(final['singletons'])} singletons refer to other seats; "
                     "asking the chairman to fix them")
        listing = [f'{final["singletons"][n]["point"]} (refers to: {", ".join(r)})' for n, r in bad]
        rjob = Job("repair", f"{job.name}, fixing singletons",
                   prompts.repair_messages(job.messages, final, listing),
                   job.schema, job.temperature, seed, MAX_TOKENS["repair"], run_dir / "chairman-repair.json",
                   prefer_slot=first.get("slot"))
        try:
            out, stats = await run_stage(server, "repair", [rjob], progress)
            record("repair", stats)
            final = out["repair"]["content"]
            lone["repaired"] = True
            # Asked to return the whole map, the chairman can rewrite its dropped
            # list and lose groups it had set aside (seen: 16 missing became 76).
            # Its first map's dropped groups are its own decisions, so they carry
            # over for any point the fix no longer places.
            placed = accounted(final)
            carried = [{"ids": keep, "reason": d["reason"]} for d in first_map.get("dropped", [])
                       if (keep := [i for i in d["ids"] if i not in placed])]
            if carried:
                final = {**final, "dropped": final.get("dropped", []) + carried}
                ids["carried_over"] = sum(len(d["ids"]) for d in carried)
        except (StageError, CallError) as e:
            record("repair", {"calls": 1, "failed": describe(e)})
            progress.say(f"check     chairman: the fix call failed ({describe(e)}); keeping the first map")
    final, moved = place_once(final)
    final, taken = unoverturn(final, new_finds)
    if taken:
        ids["unoverturned"] = len(taken)
    left = missing(final)
    if left:
        # Ask only where each missing point goes, and merge the answer in code:
        # a whole new map would have to copy everything back and could lose more.
        progress.say(f"check     chairman: {len(left)} of {len(all_ids)} points are in no section; "
                     "asking the chairman where each goes")
        pjob = Job("place", f"{job.name}, placing missing points",
                   prompts.place_messages(job.messages, final, left, [i for i in left if i in new_finds]),
                   prompts.place_schema(left, final),
                   job.temperature, seed, MAX_TOKENS["place"], run_dir / "chairman-place.json",
                   prefer_slot=first.get("slot"))
        try:
            out, stats = await run_stage(server, "place", [pjob], progress)
            record("place", stats)
            final, ids["placement"] = merge_placements(final, out["place"]["content"].get("placements", []), left,
                                                       new_finds)
            ids["repaired"] = True
            final, again = place_once(final)
            moved += again
        except (StageError, CallError) as e:
            record("place", {"calls": 1, "failed": describe(e)})
            progress.say(f"check     chairman: the placement call failed ({describe(e)}); points stay unplaced")
    if moved:
        ids["placed_twice"] = moved
        progress.say(f"check     chairman: {len({m['id'] for m in moved})} points were in more than one place; "
                     "each kept in one (clash, then agreed, then singleton, then dropped)")
    bad, ids["missing"] = offenders(final), missing(final)
    ids.update(split_missing(ids["missing"], all_ids))
    if ids["missing"]:
        progress.say(f"check     chairman: {len(ids['missing_seat'])} of {ids['seat_points']} seat points and "
                     f"{len(ids['missing_cross'])} of {ids['cross_notes']} cross-review notes still in no section")
    ids["dropped"] = sum(len(d["ids"]) for d in final.get("dropped", []))
    ids["repeated"] = repeated(final)
    if bad:
        drop = {n for n, _ in bad}
        lone["removed"] = [{**final["singletons"][n], "refers_to": r} for n, r in bad]
        final = {**final, "singletons": [s for n, s in enumerate(final["singletons"]) if n not in drop]}
        progress.say(f"check     chairman: dropped {len(drop)} singletons that still refer to other seats")
    final, ids["labels_stripped"] = strip_echoed_labels(final)
    if ids["labels_stripped"]:
        progress.say(f"check     chairman: cut an echoed section label from the start of {ids['labels_stripped']} points")
    return final, lone, ids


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


@writes("run_dir")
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
        # Runs from before leads existed had none. After a failed leads stage, a resume retries
        # it only if no seat has answered yet, so no seat sees leads another seat didn't.
        # A run that reuses another's calls takes its failed check too, or the two would no longer be comparable.
        retry = not any((run_dir / "round1").glob("*.json")) and not meta.get("reused")
        if meta.setdefault("leads", {"on": False})["on"] and not work.image and (
                "failed" not in meta["leads"] or retry):
            parts = leads.chunks(work.text)
            jobs = [Job(f"part-{i + 1}", f"facts {i + 1}/{len(parts)}", leads.messages(p, work.about, i, len(parts)),
                        leads.SCHEMA, 0.0, seed_for("leads", i), MAX_TOKENS["leads"],
                        run_dir / "leads" / f"part-{i + 1}.json")
                    for i, p in enumerate(parts)]
            if meta.get("reused"):
                same_requests(jobs)
            try:
                out, stats = await run_stage(server, "leads", jobs, progress)
            except StageError as e:
                # Leads are an aid to the seats; without them the review is still a review.
                meta["leads"]["failed"] = str(e)
                record("leads", e.stats or {"calls": len(jobs)})
                progress.say(f"{'leads':<9} skipped: {e}")
            else:
                record("leads", stats)
                meta["leads"].pop("failed", None)
                facts = [f for j in jobs for f in leads.parse(out[j.key]["content"])]
                work.leads, counts = leads.find(facts, work.text)
                meta["leads"].update(counts, prompt=leads.prompt_hash(), parts=len(parts))
                write_json(run_dir / "leads.json", work.leads)
                progress.say(f"{'leads':<9} {counts['leads']} from {counts['facts']} facts "
                             f"({counts['ungrounded']} not found in the work)")
            save()

        if meta.setdefault("checklist", {"on": False})["on"] and not work.image and (
                "failed" not in meta["checklist"] or retry):
            await checklist_stage(server, run_dir, work, meta, progress, record, seed_for)
            save()

        marks = (CHECKLIST_MARKER,) if work.missing else ()
        # A seat may quote a checklist item it was shown; that's neither the work nor invented.
        shown = [("checklist", prompts.missing_block(work.missing))] if work.missing else []

        # Round 1: every seat alone.
        offsets = card_offsets([c.id for c in seats])
        jobs = [Job(c.id, c.name, prompts.round1_messages(work, c), prompts.round1_schema(c.shape),
                    c.temperature,
                    seed_for("round1", offsets[c.id] if meta.get("round1_seeds") == "card" else i),
                    round1_room(c.shape),
                    run_dir / "round1" / f"{c.id}.json")
                for i, c in enumerate(seats)]
        if meta.get("reused"):
            same_requests(jobs)
        answers, stats = await run_stage(server, "round1", jobs, progress, marks)
        record("round1", stats)
        save()
        answers = {k: v["content"] for k, v in answers.items()}

        # Quotes must be in the work; stock phrases are counted. Both are
        # flagged, never fixed, so the report shows what the seat really said.
        seen = f"What this is: {work.about}\n{work.text}"  # the work as the seats were shown it
        picture = [("picture", "")] if work.image else []  # last, so a quote from a card or prompt is still caught
        unmatched = [("unmatched", "")] if work.image else []
        meta["checks"] = {"round1": {
            c.id: check_answer(answers[c.id], c, [
                ("work", seen), *shown, ("card", c.body + prompts.look_block(prompts.seat_look(work, c))),
                ("prompt", prompts.COUNCIL_SYSTEM + prompts.ROUND1_RULES + prompts.round1_task(c.shape)
                 + prompts.context_line(work))] + picture,
                prompts.POINT_MAX["round1"])
            for c in seats}}
        meta["sameness"] = sameness(answers)
        save()
        report_checks(progress, "round1", meta["checks"]["round1"])
        if meta.get("round_one_only"):
            # A screen of what seats find alone; no cross-review or map, so the run has no report.
            save(status="done", finished=datetime.now().astimezone().isoformat(timespec="seconds"),
                 last_session_s=round(time.monotonic() - t_run, 2))
            return meta

        # Cross-review: one shared, shuffled, name-scrubbed block for everyone.
        labels: dict[str, str] = meta["labels"]
        seat_to_label = {sid: lab for lab, sid in labels.items()}
        patterns = prompts.name_patterns(seats, seen)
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
        if meta.get("cross_review", True):
            # Endorsing is set once per run, so a resumed run keeps what it started with.
            endorse = meta.setdefault("endorse", review_settings()["endorse"])
            cap = meta.get("cross_cap", prompts.CROSS_CAP)
            jobs = [Job(c.id, c.name,
                        prompts.cross_messages(work, c, seat_to_label[c.id], block, endorse, cap),
                        prompts.cross_schema([l for l in all_labels if l != seat_to_label[c.id]],
                                             prompts.endorsable(seats, labels, seat_to_label[c.id], answers) if endorse else None, cap),
                        c.temperature, seed_for("cross", i), MAX_TOKENS["cross"],
                        run_dir / "cross" / f"{c.id}.json", extra={"own_label": seat_to_label[c.id]})
                    for i, c in enumerate(seats)]
            crosses, stats = await run_stage(server, "cross", jobs, progress, marks)
            stats["names_scrubbed"] = scrub_count
            record("cross", stats)
            save()
            crosses = {k: v["content"] for k, v in crosses.items()}
            meta["checks"]["cross"] = {
                c.id: check_cross(crosses[c.id], c, [
                    ("work", seen), *shown, ("answers", block), ("card", c.body + prompts.look_block(prompts.seat_look(work, c))),
                    ("prompt", prompts.COUNCIL_SYSTEM + prompts.CROSS_RULES
                     + prompts.CROSS_TASK.replace("{cap}", prompts.COUNTS[cap]) + prompts.ENDORSE_TASK
                     + prompts.context_line(work))] + unmatched,
                    prompts.POINT_MAX["cross"])
                for c in seats}
            save()
            report_checks(progress, "cross", meta["checks"]["cross"])
        else:
            # The chairman still gets the round-one answers, with no notes, through the same code.
            crosses = {c.id: {"missed": [], "wrong": []} for c in seats}
        if meta.get("no_map"):
            # A screen of what the seats raise: the chairman adds no new points, so the run stops before it.
            save(status="done", finished=datetime.now().astimezone().isoformat(timespec="seconds"),
                 last_session_s=round(time.monotonic() - t_run, 2))
            return meta

        # Angle map: the chairman alone, names restored. Its prompt grows with
        # every seat, so if it doesn't fit, the work is trimmed for this stage only.
        chair_work, work_stats = await fit_chairman(server, work, chair, seats, block, crosses, labels)
        all_ids = prompts.point_ids(seats, crosses, labels, answers)
        job = Job("chairman", chair.name,
                  prompts.chair_messages(chair_work, chair, seats, block, crosses, labels),
                  prompts.chair_schema(sorted(labels), all_ids),
                  chair.temperature, seed_for("chairman", 0), MAX_TOKENS["chairman"],
                  run_dir / "chairman.json")
        if work_stats["work_cut"]:
            progress.say(f"chairman  work trimmed to {work_stats['work_tokens']} of {work.tokens} tokens "
                         f"to fit {server.settings['ctx_per_slot']} per slot")
        chair_out, stats = await run_stage(server, "chairman", [job], progress)
        record("chairman", {**stats, **work_stats})
        new_finds = frozenset(nid for nid, _, kind, _ in prompts.note_ids(crosses, labels) if kind == "missed")
        final, lone, ids = await settle_map(server, run_dir, job, chair_out["chairman"], seats, labels, all_ids,
                                            seed_for("repair", 0), progress, record, new_finds)
        write_json(run_dir / "angle-map.json", final)
        words = {seat_to_label[c.id]: seat_words(answers[c.id], crosses[c.id]) for c in seats}
        meta["checks"]["chairman"] = attribution = check_chairman(final, words)
        attribution["lone"] = lone
        attribution["ids"] = ids
        attribution["rules"] = rules = map_rules(final, {seat_to_label[c.id]: c.name for c in seats},
                                                 f"{work.about}\n{work.text}")
        if broken := {k: v for k, v in rule_counts(rules).items() if v}:
            progress.say("check     chairman: " + "; ".join(f"{RULE_LINES[k]}: {v}" for k, v in broken.items()))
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
