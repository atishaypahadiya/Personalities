"""Runs compute_matched's launch.py, judge.py or audit.py, unchanged, over round two's runs:
with_round2.py PASS SCRIPT ARGS, where PASS is 1 or 2 for judge.py (its shuffle seed) and "audit" for audit.py, whose
pool and lines come from both passes' labels in the --out folder's parent."""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cells  # noqa: E402
import round2  # noqa: E402

if __name__ == "__main__":
    which, script, *args = sys.argv[1:]
    sys.argv = [script, *args]
    cells.common.require_council()
    cells.use_longer_slots()
    if script == "launch.py":
        cells.launch.main()
        sys.exit()
    cells.use_arms(Path(args[args.index("--order") + 1]))
    cells.trace_plain16()
    if script == "judge.py" and which in ("1", "2"):
        round2.use_pass(int(which))
        import judge
        asyncio.run(judge.main())
    elif script == "audit.py" and which == "audit":
        round2.use_pass(1)
        round2.use_audit(Path(args[args.index("--out") + 1]).parent)
        import audit
        asyncio.run(audit.main())
    else:
        sys.exit(f"{which} {script} isn't a step of round two")
