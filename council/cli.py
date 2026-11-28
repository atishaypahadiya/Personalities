"""council: review work with a council of personas on a local llama-server."""

from __future__ import annotations

import argparse
import asyncio
import os
import random
import sys
from pathlib import Path

from . import report
from . import prompts
from .cards import ROOT, CardError, bench, council, load_cards
from .inputs import InputError, load
from .llm import CallError, Server, ServerError
from .review import Progress, StageError, new_run, read_json, review, write_json

RUNS = ROOT / "runs"
DEFAULT_SERVER = os.environ.get("COUNCIL_SERVER", "http://localhost:8080")


def find_run(ref: str) -> Path:
    p = Path(ref)
    if (p / "run.json").exists():
        return p
    matches = sorted(d for d in RUNS.glob(f"*{ref}*") if (d / "run.json").exists())
    if len(matches) != 1:
        raise SystemExit(f"run '{ref}': {'no match' if not matches else 'ambiguous, ' + str(len(matches)) + ' matches'}")
    return matches[0]


async def cmd_review(args) -> int:
    progress = Progress()
    async with Server(args.server) as server:
        settings = await server.connect()
        progress.say(f"server    {report.server_line(settings)}"
                     + ("" if settings["launch_verified"] else f"  (launch flags unknown: {settings['launch_note']})"))

        if args.resume:
            run_dir = find_run(args.resume)
            meta = read_json(run_dir / "run.json")
            cards = load_cards()
            standing = [s["id"] for s in meta["seats"] if s.get("kind", "seat") == "seat"]
            audience = [s["id"] for s in meta["seats"] if s.get("kind") == "bench"]
            seats, chair = council(cards, standing)
            seats += bench(cards, audience)
            changed = [c.id for c, m in zip(seats, meta["seats"]) if c.revision != m["revision"]]
            if changed:
                progress.say(f"warning   cards changed since this run started: {', '.join(changed)}")
            if settings["model_path"] != meta["server"]["model_path"] or settings["slots"] != meta["server"]["slots"]:
                progress.say("warning   server differs from the one this run started on; recording both")
            meta.setdefault("server_on_resume", []).append(settings)
            write_json(run_dir / "run.json", meta)
        else:
            cards = load_cards()
            seats, chair = council(cards, args.seats.split(",") if args.seats else None)
            work = await load(args.input, args.budget, server.count, title=args.title, about=args.about)
            seed = args.seed if args.seed is not None else random.randrange(1, 10**6)
            cut = f" (cut from {work.original_tokens})" if work.cut else ""
            progress.say(f"input     {work.title}, {work.tokens} tokens{cut}")
            progress.say(f"about     {work.about}")
            voices, picked_by = await pick_bench(server, cards, work, args.bench, seed)
            if voices:
                progress.say(f"bench     {', '.join(c.name for c in voices)} ({picked_by})")
            seats += voices
            run_dir = new_run(RUNS, work, seats, chair, settings, seed, args.budget)
            meta = read_json(run_dir / "run.json")
            meta["bench"] = {"ids": [c.id for c in voices], "picked_by": picked_by}
            write_json(run_dir / "run.json", meta)

        progress.say(f"run       {run_dir}")
        n_bench = sum(c.kind == "bench" for c in seats)
        progress.say(f"council   {len(seats) - n_bench} seats"
                     + (f" and {n_bench} audience voices" if n_bench else "") + f", chaired by {chair.name}")
        meta = await review(server, run_dir, seats, chair, progress)

    text = report.render(run_dir)
    (run_dir / "report.md").write_text(text)
    progress.say(f"done      {report._secs(report.total_seconds(meta))}  ->  {run_dir / 'report.md'}")
    return 0


async def pick_bench(server: Server, cards, work, flag: str | None, seed: int):
    """--bench ids picks; --bench none skips; no flag asks the model for 2-3."""
    if flag is not None:
        if flag.strip().lower() == "none":
            return [], "none"
        return bench(cards, [i.strip() for i in flag.split(",") if i.strip()]), "picked with --bench"
    voices = [c for c in cards if c.kind == "bench"]
    if not voices:
        return [], "none"
    r = await server.chat(prompts.bench_messages(work, voices), schema=prompts.bench_schema([c.id for c in voices]),
                          temperature=0.3, seed=seed, max_tokens=80)
    return bench(cards, r["content"]["voices"]), "suggested from the input; pick your own with --bench"


def cmd_cards(args) -> int:
    cards = load_cards()
    seats, chair = council(cards)
    voices = bench(cards, [c.id for c in cards if c.kind == "bench"])
    for c in seats + voices + [chair]:
        shape = f"  {c.shape}" if c.shape != "critic" else ""
        print(f"{c.kind:<9} {c.id:<17} {c.name:<34} ~{c.tokens} tokens  t={c.temperature}  rev {c.revision}{shape}")
    return 0


def cmd_timings(args) -> int:
    dirs = [find_run(r) for r in args.runs] if args.runs else sorted(
        d for d in RUNS.glob("*") if (d / "run.json").exists())
    if not dirs:
        print("no runs yet")
        return 0
    print(report.timings_table(dirs))
    return 0


def cmd_report(args) -> int:
    run_dir = find_run(args.run)
    text = report.render(run_dir)
    (run_dir / "report.md").write_text(text)
    print(run_dir / "report.md")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="council", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("review", help="run a full review")
    r.add_argument("input", nargs="?", help="a file, '-' for stdin, or the text itself")
    r.add_argument("--resume", metavar="RUN", help="finish an interrupted run")
    r.add_argument("--about", help='what the work is and who it\'s for, e.g. "a build plan for a local tool, for me"')
    r.add_argument("--title", help="title for the report (default: file name or first line)")
    r.add_argument("--seats", help="comma-separated seat ids, for quick test runs")
    r.add_argument("--bench", help="audience voices, comma-separated ids, or 'none' (default: suggested)")
    r.add_argument("--budget", type=int, default=6000, help="max tokens of the work to include (6000)")
    r.add_argument("--seed", type=int)
    r.add_argument("--server", default=DEFAULT_SERVER)
    r.set_defaults(fn=cmd_review, run_async=True)

    c = sub.add_parser("cards", help="validate and list persona cards")
    c.set_defaults(fn=cmd_cards)

    t = sub.add_parser("timings", help="compare runs: server settings and stage times")
    t.add_argument("runs", nargs="*")
    t.set_defaults(fn=cmd_timings)

    rp = sub.add_parser("report", help="re-render a run's report.md")
    rp.add_argument("run")
    rp.set_defaults(fn=cmd_report)

    args = p.parse_args(argv)
    if args.cmd == "review" and not args.input and not args.resume:
        p.error("review needs an input or --resume")
    if args.cmd == "review" and not args.resume and not (args.about or "").strip():
        p.error('review needs --about "what this is, and who it\'s for", so seats judge it as what it is')
    try:
        if getattr(args, "run_async", False):
            return asyncio.run(args.fn(args))
        return args.fn(args)
    except (CardError, InputError, ServerError, CallError, StageError) as e:
        print(f"error: {e}", file=sys.stderr)
        if isinstance(e, (StageError, CallError, ServerError)) and args.cmd == "review":
            print("finished calls are saved; continue with: council review --resume <run>", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\ninterrupted; continue with: council review --resume <run>", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
