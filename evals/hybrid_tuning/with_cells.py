"""Runs compute_matched's judge.py or launch.py, unchanged, over the tuning's cells: with_cells.py SCRIPT ARGS"""
import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import cells  # noqa: E402

if __name__ == "__main__":
    script, *args = sys.argv[1:]
    sys.argv = [script, *args]
    cells.common.require_council()
    cells.use_longer_slots()
    if script == "launch.py":
        cells.launch.main()
    elif script == "judge.py":
        cells.use_order(Path(args[args.index("--order") + 1]))
        import judge
        asyncio.run(judge.main())
    else:
        sys.exit(f"{script} isn't run over the cells")
