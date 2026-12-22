"""council: review work with a council of personas on a local llama-server."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import os
import random
import shutil
import sys
import time
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

from . import forget as forgetting
from . import marks as owner_marks
from . import report, since, viewer
from . import install, paths, picker, profiles, prompts, recruiter
from .embed import EmbedError
from .provenance import code_record
from .cards import ROOT, CardError, bench, council, load_cards, open_seats, plain_seats, seat_set, seat_sets, sweep
from .chat.lifecycle import ModelServer, NotLoading
from .chat.panel import OPEN_POINTS
from .inputs import ASK_KINDS, InputError, load, load_ask
from .llm import STATE_DIR, CallError, Server, ServerError, is_local, loopback
from .paths import RUNS
from .review import Progress, StageError, new_run, read_json, review, write_json
from .runlock import writing

DEFAULT_SERVER = os.environ.get("COUNCIL_SERVER", "http://localhost:8080")


def find_run(ref: str) -> Path:
    p = Path(ref)
    if (p / "run.json").exists():
        return p
    # The id a report prints is exact; a rerun in the same second adds -2, which the pattern below also matches.
    if (RUNS / ref / "run.json").exists():
        return RUNS / ref
    matches = sorted(d for d in RUNS.glob(f"*{ref}*") if (d / "run.json").exists())
    if len(matches) != 1:
        raise SystemExit(f"run '{ref}': {'no match' if not matches else 'ambiguous, ' + str(len(matches)) + ' matches'}")
    return matches[0]


def cmd_forget(args) -> int:
    try:
        runs, held = forgetting.run_folders(args.runs, RUNS)
    except ValueError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    try:
        chats, missing = forgetting.chat_files(RUNS, args.chat, args.chats, [r.name for r in runs])
        for i in missing:
            print(f"error: no chat '{i}' in {RUNS / 'chats'}", file=sys.stderr)
        return _forget(args, runs, chats) or int(bool(missing))
    finally:
        for fd in held:
            os.close(fd)


def _forget(args, runs: list[Path], chats: list[Path]) -> int:
    leftover, kept, unread = forgetting.leftovers(STATE_DIR)
    leftover = leftover + chats
    failed = bool(unread)
    for path, err in unread:
        print(f"could not read {path}: {err.strerror or err}", file=sys.stderr)
    for path, n, err in forgetting.forget(leftover, runs, args.dry_run):
        if err:
            failed = True
            print(f"could not delete {path}: {err.strerror or err}", file=sys.stderr)
            continue
        shown = f"  ({n / 1e6:.1f} MB)" if path in runs or path in chats or path.parent.name.startswith("slots-") else ""
        print(f"{'would delete' if args.dry_run else 'deleted'}  {path}{shown}")
    for port, why in kept.items():
        print(f"kept the files of the server on :{port}, which is {why}")
    if not leftover and not runs:
        print(f"nothing to forget in {STATE_DIR}")
    return 1 if failed else 0


async def cmd_review(args) -> int:
    # Held from the moment the run folder is known until its report is written, so `council forget`
    # can't delete it in between.
    with contextlib.ExitStack() as args.hold:
        return await _review(args)


@contextlib.asynccontextmanager
async def model_up(url: str, say):
    """A model server answering at url for one review: a running one is used and left running; otherwise
    one is started after the memory check and stopped when the review ends, however it ends."""
    if not is_local(urlparse(url).hostname):
        yield
        return
    model = ModelServer(url)
    model.on_start = lambda: say(f"model     loading at {url}, about {model.load_s} s")
    try:
        try:
            await model.ensure()
        except NotLoading as e:
            raise ServerError(str(e)) from None
        yield
    finally:
        await hand_back(model, say)


# The chat may have started using a server this review started; it isn't stopped under it.
HAND_BACK_WAIT_S = 120
HAND_BACK_POLL_S = 2


async def hand_back(model, say) -> None:
    """Stops the server this review started once nothing else is using it, or leaves it running and says so."""
    if not model.started_by_us:
        return
    deadline = time.monotonic() + HAND_BACK_WAIT_S
    # Nothing else stops it later: the chat only idle-stops a server it started itself.
    left = (f"model     left running (pid {model._proc.pid}) because another run is using it; "
            f"stop it with kill {model._proc.pid} when that run is done")
    try:
        while await model.busy():
            if time.monotonic() >= deadline:
                say(left)
                return
            await asyncio.sleep(HAND_BACK_POLL_S)
    except BaseException:
        say(left)
        raise
    await model.close()
    say("model     stopped")


def mapless(run_dir: Path) -> bool:
    meta = read_json(run_dir / "run.json")
    return bool(meta.get("round_one_only") or meta.get("no_map"))


async def _review(args) -> int:
    if args.resume and mapless(find_run(args.resume)):
        raise SystemExit(f"{args.resume} stopped before the chairman, so it has no map to report; "
                         "its answers are in round1/")
    progress = Progress()
    args.server = loopback(args.server)
    async with model_up(args.server, progress.say), Server(args.server) as server:
        settings = await server.connect()
        progress.say(f"server    {report.server_line(settings)}"
                     + ("" if settings["launch_verified"] else f"  (launch flags unknown: {settings['launch_note']})"))

        if args.resume:
            run_dir = find_run(args.resume)
            args.hold.enter_context(writing(run_dir))
            meta = read_json(run_dir / "run.json")
            cards = load_cards()
            if (run_dir / "seats").is_dir():
                cards += load_cards(run_dir / "seats")
            if viewer.panel_mode(meta) == "sweep":
                seats, chair = sweep_as_recorded(cards, meta)
                args.sweep = True
            else:
                standing = [s["id"] for s in meta["seats"] if s.get("kind", "seat") == "seat"]
                audience = [s["id"] for s in meta["seats"] if s.get("kind") == "bench"]
                seats, chair = council(cards, standing)
                seats += bench(cards, audience)
            if not (run_dir.parent / "eval.json").exists():
                seats = with_shapes(seats, meta["seats"])
            if any(c.shape != m.get("shape", c.shape) for c, m in zip(seats, meta["seats"])):
                raise SystemExit(f"{args.resume} belongs to an eval with its own answer shape; resume it with "
                                 "council eval --resume")
            changed = [c.id for c, m in zip(seats, meta["seats"]) if c.revision != m["revision"]]
            if changed:
                progress.say(f"warning   cards changed since this run started: {', '.join(changed)}")
            if meta.get("profile"):
                now = profiles.get(meta["profile"]["name"]).version
                if now != meta["profile"]["version"]:
                    progress.say(f"warning   profile {meta['profile']['name']} changed since this run started "
                                 f"(version {meta['profile']['version']}, now {now})")
            if settings["model_path"] != meta["server"]["model_path"] or settings["slots"] != meta["server"]["slots"]:
                progress.say("warning   server differs from the one this run started on; recording both")
            meta.setdefault("server_on_resume", []).append(settings)
            write_json(run_dir / "run.json", meta)
        else:
            cards = load_cards()
            if args.like and (args.like_dir / "seats").is_dir():
                cards += load_cards(args.like_dir / "seats")
            seats, chair = council(cards, args.seats.split(",") if args.seats else None)
            if args.ask or args.decide:
                work = await load_ask(args.ask or args.decide, "question" if args.ask else "decision",
                                      server.count, title=args.title, about=args.about or "", kind_of_work=args.kind)
            else:
                work = await load(args.input, args.budget, server.count, title=args.title, about=args.about,
                                  kind_of_work=args.kind)
            seed = args.seed if args.seed is not None else random.randrange(1, 10**6)
            ask = picker.ask_type(work.digest["kind"])
            panel = None
            if args.like:
                seats, chair, voices = like_panel(cards, args.like_meta)
                picked_how = picked_by = f"as in {args.like_dir.name}"
            elif args.seats:
                picked_how = "named with --seats"
            elif args.recruit:
                core, _ = council(cards, list(recruiter.CORE))
                try:
                    panel = await recruiter.recruit(recruiter.server_call(server, seed), work, core)
                except recruiter.RecruitError as e:
                    try:
                        saved = f" (proposals and refused cards: {save_failed_panel(e, work, seed)})"
                    except OSError:
                        # Losing the record mustn't hide why the panel failed.
                        saved = ""
                    raise recruiter.RecruitError(f"{e}{saved}", e.detail) from e
                progress.say("facts     listing failed; the auditor sits" if panel.facts is None else
                             f"facts     {panel.facts} found in the work"
                             + ("; the auditor sits" if recruiter.AUDITOR in recruiter.fixed_seats(panel.facts, recruiter.has_file(work)) else ""))
                seats, picked_how = panel.seats, "recruited for this input"
            elif args.sweep:
                seats, chair = sweep(cards)
                picked_how = "Sweep: eleven plain calls of nine points, no facts check"
            else:
                seats, picked_how = await picker.pick(seats, ask, seat_chooser(server, work, seed))
            cut = f" (cut from {work.original_tokens})" if work.cut else ""
            progress.say(f"input     {work.title}, {work.tokens} tokens{cut}")
            progress.say(f"about     {work.about}")
            progress.say(f"kind      {work.profile['name']}")
            if args.sweep:
                progress.say(f"seats     {picked_how}")
            elif ask != "document" or panel or args.like:
                progress.say(f"seats     {', '.join(c.name for c in seats)} ({picked_how})")
            if panel and panel.dropped:
                progress.say("left out  " + "; ".join(f"{k}: {v}" for k, v in panel.dropped.items()))
            if panel and panel.restored:
                progress.say("restored  " + "; ".join(f"{k} (the panel was short)" for k in panel.restored))
            if args.sweep:
                voices, picked_by = [], "none"
            elif not args.like:
                voices, picked_by = await pick_bench(server, cards, work, args.bench, seed)
            if panel:
                taken = {recruiter.name_key(c.name) for c in seats}
                voices = [v for v in voices if recruiter.name_key(v.name) not in taken]
            if voices:
                progress.say(f"bench     {', '.join(c.name for c in voices)} ({picked_by})")
            seats += voices
            cross = {}
            if args.like:
                seats = with_shapes(seats, args.like_meta["seats"])
                cross = like_cross(args.like_meta)
            elif args.sweep:
                cross = {"cross_cap": 0, "leads": False}
            elif not args.four_parts:
                # Listeners keep their own parts: the tuning tested the standing seats only.
                standing = [c for c in seats if c.kind != "bench"]
                seats, cross = open_seats(standing, OPEN_POINTS) + seats[len(standing):], {"cross_cap": 0}
            run_dir = new_run(RUNS, work, seats, chair, settings, seed, args.budget, **cross)
            args.hold.enter_context(writing(run_dir))
            meta = read_json(run_dir / "run.json")
            meta["bench"] = {"ids": [c.id for c in voices], "picked_by": picked_by}
            meta["seats_picked"] = {"ask": ask, "how": picked_how}
            if args.sweep:
                meta["mode"] = "sweep"
            if panel:
                recruiter.save(run_dir, panel)
                meta["panel"] = panel.meta()
            if args.like:
                like_copy(args.like_dir, args.like_meta, run_dir, meta, progress.say)
            # Written even when empty, so a --like run with nothing to compare isn't compared with its run later.
            meta["since"] = args.since_id
            if args.since_id:
                progress.say(f"since     {args.since_id}")
            write_json(run_dir / "run.json", meta)

        args.run_dir = run_dir
        progress.say(f"run       {run_dir}")
        n_bench = sum(c.kind == "bench" for c in seats)
        if args.sweep:
            args.sweep_names = [c.name for c in seats]
            progress = SweepProgress(args.sweep_names)
        progress.say(f"council   {len(seats) - n_bench} {'calls' if args.sweep else 'seats'}"
                     + (f" and {n_bench} audience voices" if n_bench else "") + f", chaired by {chair.name}")
        meta = await review(server, run_dir, seats, chair, progress)

    text = report.render(run_dir)
    (run_dir / "report.md").write_text(text)
    page = write_page(run_dir, progress.say)
    progress.say(f"done      {report._secs(report.total_seconds(meta))}  ->  {run_dir / 'report.md'}"
                 + (f"\n          open {page}" if page else ""))
    return 0


def write_page(run_dir: Path, say) -> Path | None:
    """report.html beside report.md. The run is already saved, so a page that
    fails to build is reported and doesn't fail the review."""
    try:
        return viewer.write(run_dir)
    except Exception as e:  # noqa: BLE001 - any bug here must not lose a finished run's exit status
        say(f"check     report.html not written: {type(e).__name__}: {e}")
        return None


def save_failed_panel(e: recruiter.RecruitError, work, seed: int) -> Path:
    """A failed panel has no run folder, so what it tried goes beside the runs to be read later."""
    d = paths.make_dir(RUNS / "failed-panels")
    path = d / f"{datetime.now().strftime('%Y-%m-%d-%H%M%S')}-s{seed}.json"
    write_json(path, {"error": str(e), "title": work.title, "about": work.about, "seed": seed, **e.detail})
    return path


def like_defaults(p: argparse.ArgumentParser, args) -> None:
    """Fills a --like rerun from the earlier run, and leaves the budget's default for every other review."""
    args.like_dir = args.like_meta = None
    if args.resume and args.four_parts:
        p.error("--four-parts starts a new review; a resumed run keeps the shape it started with")
    if not args.like:
        args.budget = args.budget or 6000
        return
    if args.resume or args.seats or args.recruit or args.bench or args.four_parts:
        p.error("--like takes its seats, bench and answer shape from the earlier run: "
                "no --resume, --seats, --recruit, --bench or --four-parts")
    args.like_dir = find_run(args.like)
    meta = args.like_meta = read_json(args.like_dir / "run.json")
    source = str(meta.get("source") or "")
    if source in ASK_KINDS:
        flag = "ask" if source == "question" else "decide"
        if args.input or not getattr(args, flag):
            p.error(f"{args.like} was a {source}: give it again with --{flag}")
    elif args.ask or args.decide:
        p.error(f"{args.like} reviewed a work, not a question: give the new version as a file, URL or text")
    elif not args.input:
        if source in ("text", "stdin", ""):
            p.error(f"{args.like} reviewed pasted text: give the new version as text, a file, or - for stdin")
        args.input = source
    if not (args.about or "").strip() and meta.get("about") != ASK_KINDS.get(source):
        args.about = meta.get("about")
    if args.kind is None and meta.get("profile"):
        name = meta["profile"]["name"]
        if name in profiles.names():
            args.kind = name
        else:
            print(f"warning   profile {name} of {args.like} no longer exists; the kind is chosen again", file=sys.stderr)
    if args.seed is None:
        args.seed = meta.get("seed")
    # A Sweep's rerun is a Sweep, so its report reads the same way and the two compare like for like.
    args.sweep = args.sweep or viewer.panel_mode(meta) == "sweep"
    args.budget = args.budget or (meta.get("input") or {}).get("budget") or 6000


def since_default(p: argparse.ArgumentParser, args) -> None:
    """The run to compare with: --since, else the --like run."""
    args.since_id = None
    if args.since:
        if args.resume:
            p.error("--since starts a new review; a resumed run keeps what it was compared with")
        d = find_run(args.since)
        # The report finds the earlier run beside this one, by its folder name.
        if d.resolve().parent != RUNS.resolve():
            p.error(f"--since takes a run in {RUNS}")
        if not (d / "angle-map.json").exists():
            p.error(f"{args.since} has no map to compare with (it stopped early or is from before maps were kept)")
        args.since_id = d.name
    elif args.like_dir:
        if args.like_dir.resolve().parent != RUNS.resolve():
            print(f"since     the earlier run isn't in {RUNS}, so this review isn't compared with it", file=sys.stderr)
        elif not (args.like_dir / "angle-map.json").exists():
            print(f"since     {since.NO_MAP}", file=sys.stderr)
        else:
            args.since_id = args.like_dir.name


def sweep_as_recorded(cards, meta: dict):
    """A Sweep's calls as its run recorded them: plain calls have no cards, so a rerun or a resume stays a Sweep."""
    points = int(meta["seats"][0]["shape"].removeprefix("plain"))
    return plain_seats(points, [s["temperature"] for s in meta["seats"]]), council(cards)[1]


def like_panel(cards, meta: dict):
    """The earlier run's seats, chairman and audience, in its order."""
    if viewer.panel_mode(meta) == "sweep":
        return *sweep_as_recorded(cards, meta), []
    order = [s["id"] for s in meta["seats"]]
    seats, chair = council(cards, [s["id"] for s in meta["seats"] if s.get("kind", "seat") == "seat"])
    voices = bench(cards, [s["id"] for s in meta["seats"] if s.get("kind") == "bench"])
    # new_run shuffles the seat list by the seed, so the same list order gives the same seating.
    return sorted(seats, key=lambda c: order.index(c.id)), chair, sorted(voices, key=lambda c: order.index(c.id))


def with_shapes(seats, recorded: list[dict]):
    """Seats answering as a run recorded; a shape the cards don't make (an eval's own) is left for the caller to refuse."""
    shapes = {m["id"]: m.get("shape") for m in recorded}
    return [replace(c, shape=shapes[c.id]) if (shapes.get(c.id) or "").startswith("open") else c for c in seats]


def like_cross(meta: dict) -> dict:
    """The earlier run's cross-review setting, so a rerun is compared like for like."""
    if viewer.panel_mode(meta) == "sweep":
        return {"cross_cap": 0, "leads": False}
    if not meta.get("cross_review", True):
        return {"cross_cap": 0}
    return {"cross_cap": meta["cross_cap"]} if "cross_cap" in meta else {}


def like_copy(like_dir: Path, like: dict, run_dir: Path, meta: dict, say) -> None:
    """Records the earlier run, and carries a recruited panel's cards so this run resumes and reads like that one."""
    meta["like"] = like["id"]
    if (like_dir / "seats").is_dir():
        shutil.copytree(like_dir / "seats", run_dir / "seats")
    if like.get("panel"):
        meta["panel"] = like["panel"]
    by_id = {s["id"]: s for s in like["seats"]}
    changed = [s["id"] for s in meta["seats"] if s["id"] in by_id and s["revision"] != by_id[s["id"]]["revision"]]
    if changed:
        say(f"warning   cards changed since {like['id']}: {', '.join(changed)}")


def seat_chooser(server: Server, work, seed: int) -> picker.Chooser:
    async def choose(open_seats, lo: int, hi: int) -> list[str]:
        r = await server.chat(prompts.pick_messages(work, open_seats, lo, hi),
                              schema=prompts.pick_schema([c.id for c in open_seats], lo, hi),
                              temperature=0.3, seed=seed, max_tokens=80)
        return r["content"]["seats"]
    return choose


async def pick_bench(server: Server, cards, work, flag: str | None, seed: int):
    """--bench ids picks; --bench none skips; no flag asks the model for 2-3."""
    if flag is not None:
        if flag.strip().lower() == "none":
            return [], "none"
        return bench(cards, [i.strip() for i in flag.split(",") if i.strip()]), "picked with --bench"
    prof = profiles.get(work.profile["name"]) if work.profile else profiles.Profile("default", 0)
    voices = [c for c in cards if c.kind == "bench" and (prof.bench_pool is None or c.id in prof.bench_pool)]
    if not voices:
        return [], "none"
    r = await server.chat(prompts.bench_messages(work, voices),
                          schema=prompts.bench_schema([c.id for c in voices], prof.bench_min),
                          temperature=0.3, seed=seed, max_tokens=80)
    return bench(cards, r["content"]["voices"]), "suggested from the input; pick your own with --bench"


async def cmd_eval(args) -> int:
    with contextlib.ExitStack() as args.hold:
        return await _eval(args)


async def _eval(args) -> int:
    from . import eval as ev

    if args.recruit and (args.resume or args.replay or args.score or args.check_keys):
        raise SystemExit("--recruit starts a new eval; a resumed, replayed or rescored one keeps its own panels")
    if args.max_retries is not None and args.max_retries < 0:
        raise SystemExit("--max-retries can't be negative")
    if ((args.plain or args.unscored or args.max_retries is not None or args.paging_log)
            and (args.resume or args.replay or args.score or args.check_keys)):
        raise SystemExit("--plain, --unscored, --max-retries and --paging-log start a new eval; "
                         "a resumed one keeps its own setting")
    if args.plain and (args.seats or args.recruit or args.leads or args.checklist or args.round_one):
        raise SystemExit("--plain sets its own seats and has no facts check, checklist or cross-review")
    tuned = args.findings or args.cross_cap is not None or args.no_map or args.reuse
    if tuned and (args.resume or args.replay or args.score or args.check_keys):
        raise SystemExit("--findings, --cross-cap, --no-map and --reuse start a new eval; a resumed one keeps its own")
    if tuned and not args.unscored:
        raise SystemExit("--findings, --cross-cap, --no-map and --reuse need --unscored: the text scorer reads the "
                         "default council's answers and map")
    if args.plain and (args.findings or args.cross_cap is not None or args.reuse):
        raise SystemExit("--plain sets its own answers and has no cross-review or facts check to reuse")
    if (args.recruit or args.round_one) and tuned:
        raise SystemExit("--findings, --cross-cap, --no-map and --reuse don't go with --recruit or --round-one")
    reuse = None
    if args.reuse:
        ref, _, stage = args.reuse.rpartition(":")
        if stage not in ev.REUSE or not ref:
            raise SystemExit(f"--reuse takes EVAL:STAGE, with STAGE one of {', '.join(ev.REUSE)}")
        src = find_eval(ref)
        if src.resolve().parent != RUNS.resolve():
            raise SystemExit(f"--reuse takes an eval in {RUNS}, not {src}")
        reuse = {"from": src.name, "stage": stage}
        if not args.leads:
            raise SystemExit("--reuse starts from a facts check, so it needs --leads")
        if args.checklist:
            raise SystemExit("--reuse doesn't copy the checklist; leave out --checklist")
    if args.round_one and (args.resume or args.replay or args.score or args.check_keys):
        raise SystemExit("--round-one starts a new eval; a resumed, replayed or rescored one keeps its own setting")
    if args.recruit and args.seats is not None:
        raise SystemExit("--recruit chooses the seats for each run itself; leave out --seats")
    args.seats = args.seats or seat_sets()["default"]
    if args.check_keys:
        lines, ok = await ev.check_keys(args.check_keys, budget=args.budget)
        print("\n".join(lines))
        return 0 if ok else 1
    if args.score:
        eval_dir = find_eval(args.score)
        if {"findings", "no_map"} & {k for k, v in read_json(eval_dir / "eval.json").items() if v}:
            raise SystemExit("the text scorer reads the default council's answers and map; this eval has neither")
        args.hold.enter_context(writing(eval_dir))
        print(ev.write_summary(eval_dir))
        return 1 if map_check(ev, eval_dir, Progress()) else 0
    progress = Progress()
    if args.replay and (args.leads or args.checklist):
        raise SystemExit("--replay keeps the eval's own leads and checklist settings; leave out --leads and --checklist")
    if args.replay:
        stage, ref = args.replay
        if stage not in ev.REPLAY_STAGES:
            raise SystemExit(f"--replay can rerun: {', '.join(ev.REPLAY_STAGES)}")
        src = find_eval(ref)
        if read_json(src / "eval.json").get("recruit"):
            raise SystemExit("--replay reruns with one seat set; a recruited eval has a panel per run")
        if read_json(src / "eval.json").get("round_one"):
            raise SystemExit("--replay reruns the chairman; a round-one eval never ran one")
        if {"findings", "no_map"} & {k for k, v in read_json(src / "eval.json").items() if v}:
            raise SystemExit("--replay reruns the default seats' chairman; this eval changed the answers or has no map")
        if read_json(src / "eval.json").get("plain"):
            raise SystemExit("--replay reruns with a seat set from council.toml; a plain eval has its own seats")
        async with Server(args.server) as server:
            settings = await server.connect()
            progress.say(f"server    {report.server_line(settings)}")
            seats, chair = seat_set(read_json(src / "eval.json").get("seat_set", "personas"), load_cards())
            dst, failed = await ev.replay_chairman(server, src, seats, chair, progress)
        args.eval_dir = str(dst)
        progress.say(f"done      {dst / 'summary.md'}")
        if failed:
            progress.say(f"failed    {', '.join(failed)}; run again with: council eval --resume {dst}")
        return 1 if map_check(ev, dst, progress) or failed else 0
    if args.resume and (args.heldout or args.tuning):
        raise SystemExit("--resume reads the fixture set from the eval's plan; leave out --heldout and --tuning")
    if args.resume and (args.leads or args.checklist):
        raise SystemExit("--resume keeps the eval's own leads and checklist settings; leave out --leads and --checklist")
    async with Server(args.server) as server:
        settings = await server.connect()
        progress.say(f"server    {report.server_line(settings)}")
        versions = ev.discover()
        if args.resume:
            eval_dir = find_eval(args.resume)
            args.hold.enter_context(writing(eval_dir))
            plan = read_json(eval_dir / "eval.json")
            if args.seed is not None and args.seed not in plan["seeds"]:
                raise SystemExit(f"--seed {args.seed} isn't one of this eval's seeds "
                                 f"({', '.join(map(str, plan['seeds']))})")
            if ev.fixture_set(plan):
                versions = ev.discover(ev.FIXTURES / ev.fixture_set(plan))
            seats, chair = (council(load_cards(), list(recruiter.CORE)) if plan.get("recruit")
                            else plain_arm(plan["plain"]) if plan.get("plain")
                            else seat_set(plan.get("seat_set", "personas"), load_cards()))
            if plan.get("findings"):
                seats = open_seats(seats, plan["findings"])
            cards_now = {c.id: c.revision for c in seats + [chair]}
            if cards_now != plan["cards"]:
                progress.say("warning   cards changed since this eval started; scores will mix revisions")
            if settings["model_path"] != plan["server"]["model_path"]:
                progress.say("warning   a different model is loaded than when this eval started")
            if plan.get("recruit") and recruiter.hashes(recruiter.read_texts(), seats) != plan.get("recruiter_hashes"):
                progress.say("warning   the recruiter's prompts changed since this eval started; panels will mix versions")
            # A plan names the commit it was made on; each resume adds the one its runs now run on.
            plan.setdefault("code_on_resume", []).append(code_record())
            write_json(eval_dir / "eval.json", plan)
        else:
            seats, chair = (council(load_cards(), list(recruiter.CORE)) if args.recruit
                            else plain_arm(args.plain) if args.plain
                            else seat_set(args.seats, load_cards()))
            if args.findings:
                seats = open_seats(seats, args.findings)
            if args.heldout and args.tuning:
                raise SystemExit("--heldout and --tuning name different fixture sets; pick one")
            if args.tuning:
                try:
                    versions = ev.discover(ev.tuning_set(args.tuning))
                except ValueError as e:
                    raise SystemExit(str(e))
            if args.heldout:
                if (not args.heldout.startswith("heldout") or "/" in args.heldout
                        or not (ev.FIXTURES / args.heldout).is_dir()):
                    raise SystemExit(f"no held-out set '{args.heldout}' in {ev.FIXTURES}")
                versions = ev.discover(ev.FIXTURES / args.heldout)
            only = [o.strip() for o in (args.only or "").split(",") if o.strip()]
            if only:
                available = sorted({v.fixture for v in versions})
                versions = [v for v in versions if v.fixture in only or v.name in only]
                if not versions:
                    # A held-out set's piece names stay off the screen.
                    raise SystemExit("--only matched nothing" if args.heldout
                                     else f"--only matched nothing; fixtures are: {', '.join(available)}")
            seeds = [int(x) for x in args.seeds.split(",")] if args.seeds else list(ev.SEEDS)
            if args.seed is not None and args.seed not in seeds:
                raise SystemExit(f"--seed {args.seed} isn't one of this eval's seeds ({', '.join(map(str, seeds))})")
            jobs = ev.plan_jobs(versions, seeds, ev.KEYS / (args.heldout or args.tuning)
                                if args.heldout or args.tuning else None)
            if reuse and (problem := ev.reuse_problem(RUNS / reuse["from"], stage, jobs, args)):
                raise SystemExit(f"can't reuse {reuse['from']}: {problem}")
            eval_dir = ev.new_eval_dir(RUNS)
            eval_dir.mkdir(parents=True)
            args.hold.enter_context(writing(eval_dir))
            plan = {"created": datetime.now().astimezone().isoformat(timespec="seconds"),
                    "dir": str(eval_dir.relative_to(ROOT)), "seeds": seeds,
                    "jobs": jobs,
                    "budget": args.budget,
                    "seat_set": "recruited" if args.recruit else f"plain{args.plain}" if args.plain else args.seats,
                    "plain": args.plain, "unscored": args.unscored,
                    **({"findings": args.findings} if args.findings else {}),
                    **({"cross_cap": args.cross_cap} if args.cross_cap is not None else {}),
                    **({"no_map": True} if args.no_map else {}),
                    **({"reuse": reuse} if reuse else {}),
                    **({"retry_tries": args.max_retries + 1} if args.max_retries is not None else {}),
                    **({"paging_log": str(args.paging_log.resolve())} if args.paging_log else {}),
                    "recruit": args.recruit,
                    "heldout": args.heldout, "tuning": args.tuning, "leads": args.leads,
                    "checklist": args.checklist, "round_one": args.round_one, "code": code_record(),
                    "round1_seeds": "card",
                    "cards": {c.id: c.revision for c in seats + [chair]},
                    "server": settings, "server_line": report.server_line(settings)}
            if args.recruit:
                # Frozen with the plan, so a later change to the recruiter's prompts shows up as a mismatch.
                plan["recruiter_hashes"] = recruiter.hashes(recruiter.read_texts(), seats)
            write_json(eval_dir / "eval.json", plan)
            if args.plan_only:
                progress.say(f"planned   {len(plan['jobs'])} runs in {eval_dir}; run them with --resume")
                return 0
        now = "" if args.seed is None else f", seed {args.seed} now"
        progress.say(f"eval      {len(plan['jobs'])} runs in {eval_dir}{now}")
        args.eval_dir = plan["dir"]  # for the interrupt message in main()
        if plan.get("replay"):  # a replay resumes as a replay: only the chairman, in parallel
            failed = await ev.finish_replay(server, eval_dir, seats, chair, progress)
        else:
            server.retry_tries = plan.get("retry_tries", server.retry_tries)
            if plan.get("paging_log"):
                server.paging_log = Path(plan["paging_log"])
            # On a resume, --only runs just the named jobs: a driver can interleave two evals' jobs.
            only = {o.strip() for o in args.only.split(",") if o.strip()} if args.resume and args.only else None
            if only and (unknown := only - {j["name"] for j in plan["jobs"]}):
                raise SystemExit(f"--only names {len(unknown)} job(s) that aren't in this eval's plan")
            failed = await ev.run_suite(server, eval_dir, plan, versions, seats, chair, plan["budget"], progress,
                                        seed=args.seed, only=only)
    progress.say(f"done      {eval_dir / 'summary.md'}")
    if failed:
        progress.say(f"failed    {', '.join(failed)}; run again with: council eval --resume {plan['dir']}")
    return 1 if map_check(ev, eval_dir, progress) or failed else 0


class SweepProgress(Progress):
    """Progress lines for a Sweep, whose calls are one reviewer asked many times, so none is named."""
    def __init__(self, names: list[str]):
        super().__init__()
        self.names = set(names)

    def call(self, stage: str, done: int, total: int, name: str, r: dict) -> None:
        super().call(stage, done, total, "call" if name in self.names else name, r)


def plain_arm(points: int):
    """Plain call k takes persona seat k's temperature; the chairman is the personas' own."""
    personas, chair = seat_set("personas", load_cards())
    return plain_seats(points, [c.temperature for c in sorted(personas, key=lambda c: c.order)]), chair


def map_check(ev, eval_dir: Path, progress: Progress) -> bool:
    """Say which runs failed the map check or ran against the plan; True if any did."""
    against = ev.mismatched_runs(eval_dir)
    if against:
        progress.say(f"failed    ran against the plan (settings or seed scheme): {', '.join(against)}; delete those "
                     f"folders and run council eval --resume {eval_dir}")
    bad = ev.failed_map_check(eval_dir)
    if bad:
        progress.say(f"failed    map check: more than {100 * ev.MAX_UNPLACED_SEAT:.0f}% of seat points unplaced in "
                     + ", ".join(f"{f['run']} ({f['unplaced_seat']} of {f['seat_points']})" for f in bad))
    return bool(bad) or bool(against)


def find_eval(ref: str) -> Path:
    p = Path(ref)
    for cand in (p, ROOT / p, RUNS / p):
        if (cand / "eval.json").exists():
            return cand
    raise SystemExit(f"no eval at '{ref}' (expected a folder with eval.json)")


def cmd_cards(args) -> int:
    cards = load_cards()
    seats, chair = council(cards)
    picker.check(seats)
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
    if mapless(run_dir):
        raise SystemExit(f"{run_dir} stopped before the chairman, so it has no map to report; "
                         "its answers are in round1/")
    text = report.render(run_dir)
    (run_dir / "report.md").write_text(text)
    print(run_dir / "report.md")
    page = write_page(run_dir, print)
    if page:
        print(page)
    return 0


def cmd_chat(args) -> int:
    from .chat import app as chat_app

    return chat_app.main(args.port, not args.no_open, args.server, args.fake, args.runs)


def cmd_setup(args) -> int:
    try:
        return install.setup(paths.home(), dry_run=args.dry_run)
    except (install.SetupError, OSError) as e:
        why = f"Setup stopped: {e.strerror} ({e.filename})." if isinstance(e, OSError) and e.strerror else str(e)
        print(f"{why} Nothing was installed; run council setup to try again.", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\ninterrupted; nothing was installed. Run council setup to start again.", file=sys.stderr)
        return 130


def cmd_marks(args) -> int:
    if not args.run:
        runs = sorted(f.parent for f in RUNS.glob("*/" + owner_marks.FILE))
        print("\n".join(owner_marks.lines(owner_marks.tally(runs))))
        return 0
    run_dir = find_run(args.run)
    if mapless(run_dir):
        raise SystemExit(f"{run_dir} stopped before the chairman, so its points have no report to mark")
    if args.file:
        try:
            saved = read_json(Path(args.file).expanduser())
        except (OSError, ValueError) as e:
            raise SystemExit(f"{args.file}: not a marks file ({e})") from None
        ids = {pt["id"] for pt in viewer.load(run_dir)["points"]}
        try:
            changed, unknown = owner_marks.merge(run_dir, saved, ids)
        except owner_marks.MarksError as e:
            raise SystemExit(f"{args.file}: {e}") from None
        print(f"{changed} {'mark' if changed == 1 else 'marks'} kept in {run_dir / owner_marks.FILE}")
        if unknown:
            print(f"skipped {len(unknown)} for points this run doesn't have: {', '.join(sorted(unknown)[:5])}")
        page = write_page(run_dir, print)
        if page:
            print(page)
    runs = since.chain(run_dir) if args.chain else [run_dir]
    if len(runs) > 1:
        print(f"across {len(runs)} versions: {', '.join(d.name for d in runs)}")
    print("\n".join(owner_marks.lines(owner_marks.tally(runs))))
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="council", description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("review", help="run a full review")
    r.add_argument("input", nargs="?", help="a file (text, Markdown, HTML, .docx, .pptx or .pdf), a folder, "
                   "a URL, '-' for stdin, or the text itself")
    ask = r.add_mutually_exclusive_group()
    ask.add_argument("--ask", metavar="QUESTION", help="a question on its own, with no work attached")
    ask.add_argument("--decide", metavar="DECISION", help="a decision you're weighing, with its options")
    r.add_argument("--resume", metavar="RUN", help="finish an interrupted run")
    r.add_argument("--kind", choices=profiles.names(),
                   help="the kind of work, a profile in profiles/ (default: the one made for this input)")
    r.add_argument("--about", help='what the work is and who it\'s for, e.g. "a build plan for a local tool, for me"')
    r.add_argument("--title", help="title for the report (default: file name, a README's repo, or first line)")
    r.add_argument("--seats", help="comma-separated seat ids, for quick test runs")
    r.add_argument("--recruit", action="store_true",
                   help="a panel chosen for this input, core seats plus people with a stake in it, instead "
                        "of the 11 cards. Experimental: takes about twice as long")
    r.add_argument("--bench", help="audience voices, comma-separated ids, or 'none' (default: suggested)")
    r.add_argument("--sweep", action="store_true",
                   help="Sweep: eleven plain calls of nine points merged by the chairman, for finding problems in "
                        "documents (it found more planted flaws in tuning); no facts check, bench or cross-review")
    r.add_argument("--four-parts", action="store_true",
                   help="the older council: each seat answers in four fixed parts, then cross-reviews")
    r.add_argument("--like", metavar="RUN",
                   help="review again with that run's seats, bench, seed and budget, so the change to the work is "
                        "what differs (input, --about and --kind default to that run's)")
    r.add_argument("--since", metavar="RUN",
                   help="compare with that earlier run: which of its points are gone, still there or new, with your "
                        "marks (a --like rerun compares with its run without this)")
    r.add_argument("--budget", type=int, help="max tokens of the work to include (6000)")
    r.add_argument("--seed", type=int)
    r.add_argument("--server", default=DEFAULT_SERVER)
    r.set_defaults(fn=cmd_review, run_async=True)

    e = sub.add_parser("eval", help="run the planted-flaw suite and score it")
    e.add_argument("--resume", metavar="DIR", help="finish an interrupted eval")
    e.add_argument("--score", metavar="DIR", help="rescore an eval without running anything")
    e.add_argument("--check-keys", metavar="SET",
                   help="check a held-out set's fixtures and keys will run and score, without showing them")
    e.add_argument("--replay", nargs=2, metavar=("STAGE", "DIR"),
                   help="rerun one stage (chairman) on an eval's saved runs, into a new eval dir")
    e.add_argument("--heldout", nargs="?", const="heldout", default=None, metavar="SET",
                   help="run a held-out set instead (default: heldout; never tuned on; "
                        "keys in private/eval/keys/SET)")
    e.add_argument("--tuning", metavar="SET",
                   help="run a named tuning set instead of the main suite (e.g. tuning-v2; "
                        "fixtures in tests/fixtures/eval/SET, keys in private/eval/keys/SET)")
    e.add_argument("--leads", action="store_true",
                   help="run the facts check before round one in every run (council/leads.py)")
    e.add_argument("--checklist", action="store_true",
                   help="run the checklist pass before round one in every run (council/checklist.py)")
    e.add_argument("--only", help="fixtures or versions, comma-separated (e.g. readme,plan-flawed)")
    e.add_argument("--seeds", help="comma-separated seeds (default 101,202,303)")
    e.add_argument("--seed", type=int, help="run only this seed's jobs now (new or --resume); "
                                            "the others wait for a later --resume")
    e.add_argument("--seats", default=None, choices=list(seat_sets()["sets"]),
                   help="a seat set from council.toml: personas, the generic control, or mixed")
    e.add_argument("--recruit", action="store_true",
                   help="each run recruits its own panel (the core seats plus recruits for that input)")
    e.add_argument("--round-one", action="store_true",
                   help="stop every run after round one: no cross-review, no chairman (a screen of what seats find alone)")
    e.add_argument("--plain", type=int, choices=prompts.PLAIN_POINTS, metavar="N",
                   help="the compute-matched test's plain arm: eleven control calls asking for N points, at the "
                        "persona seats' temperatures, no facts check or cross-review, the same chairman")
    e.add_argument("--findings", type=int, choices=prompts.OPEN_POINTS, metavar="N",
                   help="each seat answers round one with an open list of up to N points instead of its four parts")
    e.add_argument("--cross-cap", type=int, choices=(0, 2, prompts.CROSS_CAP), metavar="N",
                   help="up to N misses and N errors a seat in cross-review (default 4; 0 skips cross-review)")
    e.add_argument("--no-map", action="store_true", help="stop every run before the chairman")
    e.add_argument("--reuse", metavar="EVAL:STAGE",
                   help="start each run from another eval's finished run of the same job: 'facts' reuses its facts "
                        "check, 'round1' its round one too")
    e.add_argument("--unscored", action="store_true",
                   help="run without scoring, even where the keys are (choosing N reads token counts only)")
    e.add_argument("--max-retries", type=int, metavar="N",
                   help="retry a call that failed at the server at most N times (default: as many as fit a minute)")
    e.add_argument("--paging-log", type=Path, metavar="LOG",
                   help="a memory log written every 10 s (private/eval/speed/memlog.sh); each call waits while "
                        "swap activity over the last 30 s averaged above 10 MB/s")
    e.add_argument("--budget", type=int, default=6000)
    e.add_argument("--server", default=DEFAULT_SERVER)
    e.add_argument("--plan-only", action="store_true",
                   help="write the eval's plan and stop; its runs start with --resume (here or on another machine)")
    e.set_defaults(fn=cmd_eval, run_async=True)

    c = sub.add_parser("cards", help="validate and list persona cards")
    c.set_defaults(fn=cmd_cards)

    t = sub.add_parser("timings", help="compare runs: server settings and stage times")
    t.add_argument("runs", nargs="*")
    t.set_defaults(fn=cmd_timings)

    f = sub.add_parser("forget", help="delete saved copies of reviewed work outside runs/, and any runs named")
    f.add_argument("runs", nargs="*", help="run or eval folders inside runs/ to delete too")
    f.add_argument("--chat", action="append", default=[], metavar="ID", help="a saved chat to delete (repeatable)")
    f.add_argument("--chats", action="store_true", help="delete every saved chat")
    f.add_argument("--dry-run", action="store_true", help="list what would be deleted")
    f.set_defaults(fn=cmd_forget)

    rp = sub.add_parser("report", help="re-render a run's report.md and report.html")
    rp.add_argument("run")
    rp.set_defaults(fn=cmd_report)

    mk = sub.add_parser("marks", help="keep the marks saved from a report, and count them by seat")
    mk.add_argument("run", nargs="?", help="the run the marks are for; none counts every run's marks")
    mk.add_argument("file", nargs="?", help="the file Save marks downloaded")
    mk.add_argument("--chain", action="store_true",
                    help="count the marks of this run and the earlier versions it was compared with")
    mk.set_defaults(fn=cmd_marks)

    su = sub.add_parser("setup", help="check this Mac, then download llama-server and the model, verified")
    su.add_argument("--dry-run", action="store_true", help="show the checks and what would be downloaded, and stop")
    su.set_defaults(fn=cmd_setup)

    ch = sub.add_parser("chat", help="open the local chat page for the council")
    ch.add_argument("--port", type=int, default=8765)
    ch.add_argument("--no-open", action="store_true", help="don't open the page in a browser")
    ch.add_argument("--server", default=DEFAULT_SERVER)
    ch.add_argument("--runs", type=Path, default=RUNS, metavar="DIR",
                    help=f"where panels and chats are kept (default: {RUNS})")
    ch.add_argument("--fake", action="store_true", help=argparse.SUPPRESS)
    ch.set_defaults(fn=cmd_chat)

    args = p.parse_args(argv)
    if args.cmd == "review" and args.sweep and (args.like or args.four_parts or args.recruit or args.seats
                                                or args.bench or args.resume):
        p.error("--sweep sets its own calls: no --like, --four-parts, --recruit, --seats or --bench, "
                "and a resumed run keeps the mode it started in")
    if args.cmd == "review":
        like_defaults(p, args)
        since_default(p, args)
    asked = args.cmd == "review" and bool(args.ask or args.decide)
    if asked and (args.input or args.resume):
        p.error("--ask and --decide take no input file and can't resume")
    if args.cmd == "review" and args.recruit and (args.seats or args.resume):
        p.error("--recruit chooses the seats itself: it takes no --seats, and a resumed run keeps its panel")
    if args.cmd == "review" and not args.input and not args.resume and not asked:
        p.error("review needs an input, --ask, --decide or --resume")
    if args.cmd == "review" and not args.resume and not asked and not (args.about or "").strip():
        p.error('review needs --about "what this is, and who it\'s for", so seats judge it as what it is')
    try:
        if getattr(args, "run_async", False):
            return asyncio.run(args.fn(args))
        return args.fn(args)
    except (CardError, InputError, ServerError, CallError, StageError, FileNotFoundError,
            recruiter.RecruitError, EmbedError) as e:
        print(f"error: {viewer.unnamed(str(e), getattr(args, 'sweep_names', []))}", file=sys.stderr)
        run_dir = getattr(args, "run_dir", None)
        if isinstance(e, (StageError, CallError, ServerError)) and args.cmd == "review" and run_dir:
            print(f"finished calls are saved; continue with: council review --resume {run_dir}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        if args.cmd == "forget":
            print("\ninterrupted; the lines above were deleted. Run council forget again for the rest.",
                  file=sys.stderr)
        elif getattr(args, "eval_dir", None):
            print(f"\ninterrupted; finished runs are kept. Continue with: council eval --resume {args.eval_dir}",
                  file=sys.stderr)
        else:
            print("\ninterrupted; continue with: council review --resume <run>", file=sys.stderr)
        return 130


if __name__ == "__main__":
    sys.exit(main())
