"""Judges the tuning's cells in a Kaggle GPU T4 x2 session, with set 5's two judges and prompts and no audit.
Nothing is loaded until both judges are known to fit. OUT/RESULT.json says whether every step worked; the session
ends normally either way, since a failed version may come back without its labels.

  python -I kaggle_judge.py --order ORDER_TSV --keys KEYS [--hours H]
"""
from __future__ import annotations

import argparse
import json
import signal
import sys
import threading
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import cells  # noqa: E402

sys.path.insert(0, str(HERE.parents[1] / "kaggle"))
import memory_check  # noqa: E402

JUDGES = ("gemma", "gpt-oss")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--order", type=Path, required=True)
    ap.add_argument("--keys", type=Path, required=True)
    ap.add_argument("--hours", type=float, default=4, help="stop and save after this long")
    args = ap.parse_args()
    cells.use_order(args.order)
    cells.use_longer_slots()
    import kaggle_run as kr
    kr.OUT.mkdir(parents=True, exist_ok=True)
    result: dict = {"ok": False, "step": "setup", "error": "stopped before its first step ended"}

    def write() -> None:
        (kr.OUT / "RESULT.json").write_text(json.dumps(result, indent=1))
    write()
    try:
        judge_all(args, kr, result)
    except BaseException as e:
        result.update(ok=False, error=f"{type(e).__name__}: {e}"[:500])
        raise
    finally:
        write()
        print(json.dumps(result, indent=1))


def judge_all(args: argparse.Namespace, kr, result: dict) -> None:
    import judge
    common, launch = cells.common, kr.launch

    class Session(kr.Session):
        def step(self, name: str, script: str, *rest: str) -> int:
            return super().step(name, str(HERE / "with_cells.py"), script, *rest)

    launch.frozen()
    common.check(None)
    kr.use_llama_server()
    if (gpus := kr.smi("name")) != ["Tesla T4"] * 2:
        raise SystemExit(f"this session's GPUs are {gpus}, not two T4s")
    rows = common.read_order(args.order, unpinned=True)
    items = judge.items(rows, common.MAIN, args.keys)[0]
    before = kr.restore()
    cut = kr.drop_cut_runs(items)
    kr.say(f"{len(items)} items in {len(common.ARMS)} arms; {before - cut} labels carried on")
    session = Session(["--order", str(args.order), "--keys", str(args.keys), "--unpinned-order"])
    signal.signal(signal.SIGTERM, lambda *_: session.end())
    timer = threading.Timer(args.hours * 3600, session.end)
    timer.daemon = True
    timer.start()
    saved, parts = threading.Event(), {}

    def part(name: str, work) -> None:
        try:
            work()
            parts[name] = "done"
        # SystemExit too: a refused pin or model hash in a thread would otherwise vanish.
        except (Exception, SystemExit) as e:  # noqa: BLE001
            parts[name] = "out of time" if session.over.is_set() else f"{type(e).__name__}: {e}"
        kr.say(f"{name}: {parts[name]}")

    def together(what: str, work) -> bool:
        threads = [threading.Thread(target=part, args=(f"{what} {n}", lambda n=n: work(n))) for n in JUDGES]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        return all(parts[f"{what} {n}"] == "done" for n in JUDGES)

    def keep_saving() -> None:
        while not saved.wait(kr.SAVE_EVERY):
            try:
                kr.save()
            except Exception as e:  # noqa: BLE001 - one failed save must not stop the later ones
                kr.say(f"save failed, tried again in {kr.SAVE_EVERY} s: {type(e).__name__}: {e}")

    def room() -> None:
        pins = launch.pins()
        kr.say(memory_check.require_room({pins[n]["gpu"]: launch.would_run(n) for n in JUDGES}))

    saver = threading.Thread(target=keep_saving, daemon=True)
    saver.start()
    watch = memory_check.Watch(session.end)
    result["step"] = "judging"
    try:
        # The sizes are read from the files, so both are here before either judge is loaded.
        if together("fetch", session.fetch):
            part("memory", room)
            if parts["memory"] == "done":
                with watch:
                    together("judge", session.judge)
    finally:
        session.end()
        saved.set()
        saver.join()
        result["step"] = "saving the labels"
        kr.save()
    if watch.low:
        parts["memory"] = f"system RAM fell to {watch.lowest} MiB, so the judges were stopped"
    failed = {k: v for k, v in parts.items() if v not in ("done", "out of time")}
    result.clear()
    result.update({"ok": not failed, "unfinished": [k for k, v in parts.items() if v == "out of time"], "parts": parts,
                   "seconds_judging": session.times, "gpu_memory": session.gpu, "ram_lowest_mib": watch.lowest})
    if failed:
        result["step"], result["error"] = next(iter(failed.items()))


if __name__ == "__main__":
    cells.common.require_council()
    main()
