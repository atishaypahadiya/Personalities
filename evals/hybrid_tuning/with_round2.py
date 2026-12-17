"""Runs compute_matched's launch.py, judge.py or audit.py, unchanged, over round two's runs:
with_round2.py [--mac] PASS SCRIPT ARGS, with --mac for the Mac's launches (amendment of 16 December),
where PASS is 1 or 2 for judge.py (its shuffle seed) and "audit" for audit.py, whose
pool and lines come from both passes' labels in the --out folder's parent ("audit-any" draws even while a label is
missing, once every call for it has failed its retries)."""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cells  # noqa: E402
import round2  # noqa: E402

if __name__ == "__main__":
    mac = sys.argv[1] == "--mac"
    which, script, *args = sys.argv[1 + mac:]
    sys.argv = [script, *args]
    cells.common.require_council()
    if script == "launch.py":
        cells.use_longer_slots()
        if mac:
            cells.use_mac()
        cells.launch.main()
        sys.exit()
    round2.setup(Path(args[args.index("--order") + 1]), mac)
    if script == "judge.py" and which in ("1", "2"):
        round2.use_pass(int(which))
        import judge
        asyncio.run(judge.main())
    elif script == "audit.py" and which in ("audit", "audit-any"):
        round2.use_pass(1)
        round2.use_audit(Path(args[args.index("--out") + 1]).parent, allow_unlabelled=which == "audit-any")
        import audit
        asyncio.run(audit.main())
    else:
        sys.exit(f"{which} {script} isn't a step of round two")
