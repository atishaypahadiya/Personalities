"""Whether a model fits in the Mac's memory, sized with the pins the Kaggle judges use."""
from __future__ import annotations

import importlib.util
import math
import subprocess
from pathlib import Path

from ..paths import ROOT

HEADROOM = 3072
# llama-server keeps 32 context checkpoints per slot by default, about 6.3 GB on Qwen's four slots;
# the chat launches with this many instead, and counts them as kaggle/memory_check.py does.
CHECKPOINTS = 4
UNREADABLE = "Free memory couldn't be read, so the model isn't loading."


def _load():
    # Loaded by path: kaggle/ is a script folder, not a package, and must stay unedited.
    path = ROOT / "kaggle" / "memory_check.py"
    spec = importlib.util.spec_from_file_location("kaggle_memory_check", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


mc = _load()


class WontLoad(Exception):
    pass


def need_mib(model: Path, slots: int, ctx: int, pins: dict | None = None) -> int:
    """MiB the server needs; memory is unified here, so the GPU share counts as system RAM."""
    pin = (mc.PINS if pins is None else pins).get(model.name)
    if not pin:
        raise WontLoad(f"{model.name} has no memory pin, so its size is unknown and it isn't loading.")
    try:
        size = model.stat().st_size
    except FileNotFoundError:
        raise WontLoad(f"{model.name} isn't there, so it isn't loading.") from None
    if size != pin["bytes"]:
        raise WontLoad(f"{model.name} isn't the file its memory pin was made for, so it isn't loading.")
    if slots > pin["slots"] or ctx > pin["ctx"]:
        raise WontLoad(f"{model.name} was sized for {pin['slots']} slots of {pin['ctx']}, "
                       f"not {slots} of {ctx}, so it isn't loading.")
    return pin["gpu"] + mc.SERVER_RAM + math.ceil(slots * CHECKPOINTS * (pin.get("checkpoint") or 0))


def _sysctl(name: str) -> int:
    # By path: /usr/sbin isn't on every PATH a tool is started from.
    return int(subprocess.run(["/usr/sbin/sysctl", "-n", name], capture_output=True, text=True, check=True,
                              timeout=10).stdout)


def free_mib(level: int | None = None, memsize: int | None = None) -> int:
    """MiB macOS counts as free: its free percent of memory, which includes reclaimable file cache."""
    level = _sysctl("kern.memorystatus_level") if level is None else level
    memsize = _sysctl("hw.memsize") if memsize is None else memsize
    return level * memsize // 100 // (1 << 20)


def room(model: Path, slots: int, ctx: int, level: int | None = None,
         memsize: int | None = None, pins: dict | None = None) -> str | None:
    """None when the model fits, else the sentence to show the owner."""
    try:
        need = need_mib(model, slots, ctx, pins)
    except WontLoad as e:
        return str(e)
    try:
        free = free_mib(level, memsize)
    except (OSError, subprocess.SubprocessError, ValueError):
        return UNREADABLE
    if need + HEADROOM > free:
        return f"The model needs {(need + HEADROOM) / 1024:.1f} GB and {free / 1024:.1f} GB is free, so it isn't loading."
    return None
