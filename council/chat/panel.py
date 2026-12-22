"""A panel convened from the chat: an ordinary run folder, streamed as events while it runs."""

from __future__ import annotations

import asyncio
import json
import random
import statistics
import tempfile
import time
import traceback
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path

from .. import leads, prompts, report, viewer
from ..cards import Card, CardError, council, load_cards, open_seats, sweep
from ..injection import visible
from ..inputs import InputError, Work, first_line, load
from ..llm import CallError, Server, ServerError
from ..paths import make_dir
from ..review import Progress, StageError, new_run, read_json, review, write_json
from .view import cut_note, shown_name, view

QUICK_SEATS = ["skeptic", "realist", "outsider", "first-principles", "advocate"]
QUICK_WORDS = 300
OPEN_POINTS = 8
BUDGET = 6000
HISTORY = 5
STAGE_GROUPS = {"leads": ("leads",), "round1": ("round1",), "chairman": ("chairman", "repair", "place")}
# Measured on the Mac's first live panels (15 Dec 2026): quick 113 s, full on the README 356 s. Sweep isn't measured
# on the Mac yet: the Kaggle tuning ran plain-9 in 0.66x the finalist's time, scaled stage by stage onto the full panel.
DEFAULT_S = {"perspectives": {"leads": 124, "round1": 105, "chairman": 127},
             "quick": {"leads": 0, "round1": 53, "chairman": 60},
             "sweep": {"leads": 0, "round1": 108, "chairman": 142}}
MODES = tuple(DEFAULT_S)

Emit = Callable[[dict], Awaitable[None]]


def choose(kind: str, words: int, cut: bool) -> str:
    """Perspectives' size: the quick panel for short typed text, the full one for anything else."""
    return "quick" if kind == "text" and words < QUICK_WORDS and not cut else "perspectives"


def estimate(runs: Path, mode: str) -> int:
    """Seconds a panel in this mode takes: the median of the latest finished ones here, else the defaults."""
    found: list[dict] = []
    for d in sorted(runs.iterdir(), reverse=True) if runs.is_dir() else []:
        try:
            meta = json.loads((d / "run.json").read_text())
        except (OSError, ValueError):
            continue
        if meta.get("status") == "done" and meta.get("chat_panel") and viewer.panel_mode(meta) == mode:
            found.append(meta.get("stages") or {})
            if len(found) == HISTORY:
                break
    walls = [sum((st.get(s) or {}).get("wall_s", 0) for g in STAGE_GROUPS.values() for s in g) for st in found]
    # The measured default stays in the median until three panels exist, so one slow first panel can't set it alone.
    if len(walls) < 3:
        walls.append(sum(DEFAULT_S[mode].values()))
    return round(statistics.median(walls))


def seat_points(run_dir: Path, sid: str, label: str, scrub=None) -> list[dict]:
    """A seat's round-one points; scrub, a Sweep's, takes the call names out of each point, never out of its quote."""
    answer = read_json(run_dir / "round1" / f"{sid}.json")["result"]["content"]
    keep = scrub or (lambda t: t)
    return [{"id": prompts.round1_id(label, f), "text": keep(answer[f].get("point", "")),
             "quote": answer[f].get("quote", "")} for f in viewer.parts_of(answer)]


class ChatProgress(Progress):
    """Turns the review's progress into events, in order, through a queue the panel drains."""

    def __init__(self, run_dir: Path, seats: list[Card], labels: dict[str, str], clock, estimate_s: int,
                 mode: str | None = None):
        super().__init__()
        self.run_dir, self.seats, self.clock, self.estimate_s = run_dir, seats, clock, estimate_s
        # On every seat and progress event, so the page lays a Sweep out as one even when it can't read the run.
        self.mode = mode
        self.label_of = {sid: lab for lab, sid in labels.items()}
        self.scrub = (viewer.scrubber({"seats": [{"id": c.id, "name": c.name} for c in seats], "labels": labels})
                      if mode == "sweep" else None)
        self.sent: set[str] = set()
        self.round1_started = False
        self.queue: asyncio.Queue[dict | None] = asyncio.Queue()

    def put(self, event: dict) -> None:
        self.queue.put_nowait({**event, "elapsed_s": self.clock()})

    def say(self, text: str) -> None:
        # A failed leads stage never reaches done == total, so its "skipped" line is the only sign round one is next.
        if text.split()[:2] == ["leads", "skipped:"]:
            self.start_round1()

    def stage(self, stage: str, done: int, total: int) -> None:
        self.put({"type": "progress", "stage": stage, "done": done, "total": total, "estimate_s": self.estimate_s,
                  "mode": self.mode})

    def start_round1(self) -> None:
        if not self.round1_started:
            self.round1_started = True
            self.stage("round1", 0, len(self.seats))

    def call(self, stage: str, done: int, total: int, name: str, r: dict) -> None:
        self.stage(stage, done, total)
        if stage == "round1":
            try:
                self.landed()
            except Exception:  # noqa: BLE001 - an exception here would fail a saved call; the final sweep retries it
                pass
        if done == total and stage == "leads":
            self.start_round1()
        elif done == total and stage == "round1":
            self.stage("chairman", 0, 1)

    def landed(self) -> None:
        # run_stage saves each answer before calling call(), so a sweep of the folder misses none.
        for c in self.seats:
            if c.id not in self.sent and (self.run_dir / "round1" / f"{c.id}.json").exists():
                self.put({"type": "seat", "seat": c.id, "name": shown_name(c.id, c.name), "mode": self.mode,
                          "points": seat_points(self.run_dir, c.id, self.label_of[c.id], self.scrub)})
                self.sent.add(c.id)


def map_event(run_dir: Path) -> dict:
    event = {"type": "map", "view": view(run_dir)}
    (run_dir / "report.md").write_text(report.render(run_dir))
    try:
        event["report"] = str(viewer.write(run_dir))
    except Exception as e:  # noqa: BLE001 - the run is saved; a page bug mustn't hide its map
        event["report"], event["report_error"] = str(run_dir), short(e)
    return event


async def read_work(server: Server, arg: str, typed: bool) -> Work:
    """Typed text as text, whatever it looks like; anything else as the URL or path it is."""
    if not typed:
        return await load(arg, BUDGET, server.count)
    # Through a file, so text like "24/7" is never taken for a path; it keeps the title and source literal text gets.
    with tempfile.TemporaryDirectory() as d:
        path = Path(d) / "typed.txt"
        path.write_text(arg, encoding="utf-8")
        try:
            work = await load(str(path), BUDGET, server.count)
        except InputError as e:
            raise InputError(str(e).replace(str(path), "the typed text").replace(path.name, "the typed text")) from None
    return replace(work, title=first_line(visible(arg).strip()), source="text")


def short(e: BaseException) -> str:
    lines = str(e).strip().splitlines()
    return (lines[0][:200] if lines else "") or type(e).__name__


def sentence(prefix: str, reason: str) -> str:
    text = " ".join(f"{prefix}: {reason}".split())
    return text if text.endswith((".", "?", "!")) else text + "."


def seats_for(mode: str) -> tuple[list[Card], Card]:
    if mode == "sweep":
        return sweep(load_cards())
    seats, chair = council(load_cards(), QUICK_SEATS if mode == "quick" else None)
    return open_seats(seats, OPEN_POINTS), chair


async def run_panel(server: Server, text_or_path: str, mode: str, emit: Emit, runs: Path, *,
                    typed: bool, started: Callable[[Path], None] | None = None,
                    since: str | None = None, pinned: dict | None = None) -> Path | None:
    """Runs a panel, emitting its events; None only when no run folder could be made."""
    if mode not in MODES:
        raise ValueError(f"a panel's mode is one of {', '.join(MODES)}, not {mode!r}")
    t0 = time.monotonic()

    def clock() -> float:
        return round(time.monotonic() - t0, 1)

    try:
        seats, chair = seats_for(mode)
        settings = await server.connect()
        work = await read_work(server, text_or_path, typed)
        if pinned and pinned.get("line"):
            work = replace(work, about=pinned["line"], pinned=True)
        make_dir(runs)
        run_dir = new_run(runs, work, seats, chair, settings, random.randrange(1, 10**6), BUDGET,
                          leads=mode == "perspectives", cross_cap=0)
    except (CardError, InputError, ServerError, CallError, OSError) as e:
        await emit({"type": "error", "message": sentence("Couldn't start the panel", str(e)), "elapsed_s": clock()})
        return None
    # The caller learns the run before any event, so it can hand the page the run's id at once.
    if started:
        started(run_dir)
    if note := cut_note(work.cut, work.cut_pct):
        await emit(note)

    progress = ChatProgress(run_dir, seats, read_json(run_dir / "run.json")["labels"], clock, estimate(runs, mode),
                            mode)
    pumping = None

    async def pump() -> None:
        while (ev := await progress.queue.get()) is not None:
            await emit(ev)

    try:
        meta = read_json(run_dir / "run.json")
        meta["chat_panel"] = mode
        # Written even when empty, as the CLI does, so a run is never compared with a guess later.
        meta["since"] = since
        if pinned:
            meta["context"] = {"want": pinned.get("want", ""), "title": pinned.get("title", ""),
                               "parts": pinned.get("parts", [])}
        write_json(run_dir / "run.json", meta)
        if meta["leads"]["on"] and not work.image:
            progress.stage("leads", 0, len(leads.chunks(work.text)))
        else:
            progress.start_round1()
        pumping = asyncio.create_task(pump())
        await review(server, run_dir, seats, chair, progress)
        progress.landed()
        progress.put(map_event(run_dir))
        progress.put({"type": "done", "run": str(run_dir)})
    except Exception as e:  # noqa: BLE001 - once the run exists, every failure is reported as an event
        trace = run_dir / "errors" / "chat-panel.txt"
        try:
            trace.parent.mkdir(exist_ok=True)
            trace.write_text("".join(traceback.format_exception(e)))
            where = f"the details are in {trace}"
        except OSError:
            where = "its details couldn't be saved"
        try:
            progress.landed()
        except Exception:  # noqa: BLE001 - the error event matters more than a seat that can't be read
            pass
        known = isinstance(e, (StageError, CallError, ServerError, OSError))
        why = str(e) if known else f"an unexpected {type(e).__name__} ({short(e)}); {where}"
        if mode == "sweep":
            # A file's path names its call (round1/plain-3.json), so a Sweep says only what went wrong with it.
            if isinstance(e, OSError):
                why = f"{e.strerror or 'a file error'}; {where}"
            why = viewer.unnamed(why, viewer.call_names([{"id": c.id, "name": c.name} for c in seats]))
        progress.put({"type": "error", "message": sentence("The panel stopped", why)})
    finally:
        progress.queue.put_nowait(None)
        await (pumping or pump())
    return run_dir
