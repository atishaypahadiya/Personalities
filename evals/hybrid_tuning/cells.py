"""Set 5's judging code (evals/compute_matched, unchanged) pointed at the tuning's cells."""
from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / "compute_matched"))
import common  # noqa: E402
import launch  # noqa: E402

# Lists of up to 12 points a seat with full cross-review don't fit gpt-oss's 24,576-token slots beside the room its
# answers need. Three longer slots hold the same total, so the GPU memory is the same.
SLOTS, CTX = 3, 32768


def arms(order: Path) -> tuple[str, ...]:
    head, *lines = Path(order).read_text().splitlines()
    at = head.split("\t").index("arm")
    return tuple(dict.fromkeys(line.split("\t")[at] for line in lines if line.strip()))


def use_order(order: Path) -> None:
    """The arms are the order file's; a run has no clean twin, so its piece's clean text comes from clean-inputs/."""
    common.ARMS = arms(order)

    def inputs_for(row: dict, rows: list[dict], root: Path) -> tuple[Path, Path] | None:
        clean = Path(order).parent / "clean-inputs" / f"{common.fixture(row, root)}.md"
        flawed = common.run_dir(row, root) / "input.md"
        return (clean, flawed) if clean.exists() and flawed.exists() else None
    common.inputs_for = inputs_for


def use_arms(order: Path) -> None:
    """The arms are the order file's. Round two's runs have their clean twins, so set 5's own inputs_for stays."""
    common.ARMS = arms(order)


def trace_plain16() -> None:
    """Set 5's code names plain points up to 12. Without 13 to 16, a plain-16 map line naming them would never trace
    to its lines, and their IDs ("B-point-13") would stay in the judges' lists, where set 5 takes every ID out."""
    from council.prompts import LABELS
    for k in range(1, 17):
        LABELS.setdefault(f"point_{k}", f"Point {k}")


# Only the T4 needs these: Metal takes every layer by default, and mmap is how the Mac's own pins always loaded.
T4_ONLY = (("-ngl", "99"), ("--load-mode", "none"))


def use_mac() -> None:
    """The pinned launches as the Mac serves them (amendment of 16 December): model and state files under the home
    folder in place of /root, without the T4-only flags and the GPU number. Slots, context and every other flag stay."""
    kaggle = launch.pins
    home = str(Path.home())

    def mac(args: list[str]) -> list[str]:
        out = list(args)
        for flag, value in T4_ONLY:
            at = next(i for i in range(len(out) - 1) if out[i:i + 2] == [flag, value])
            del out[at:at + 2]
        return [home + a[len("/root"):] if a.startswith("/root/") else a for a in out]

    def pins() -> dict[str, dict]:
        return {name: {**{k: v for k, v in p.items() if k != "gpu"}, "serve": mac(p["serve"]), "argv": mac(p["argv"])}
                for name, p in kaggle().items()}
    launch.pins = pins


def _with(args: list[str], **flags: int) -> list[str]:
    out = list(args)
    for flag, value in flags.items():
        out[out.index(flag) + 1] = str(value)
    return out


def use_longer_slots() -> None:
    set5 = launch.pins

    def pins() -> dict[str, dict]:
        got = set5()
        p = got["gpt-oss"]
        got["gpt-oss"] = {**p, "slots": SLOTS, "ctx_per_slot": CTX,
                          "serve": _with(p["serve"], **{"--slots": SLOTS, "--ctx-per-slot": CTX}),
                          "argv": _with(p["argv"], **{"-np": SLOTS, "--kv-unified-per-slot": CTX})}
        return got
    launch.pins = pins
