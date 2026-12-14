"""Whether every model a Kaggle session is about to serve fits in GPU memory and system RAM, checked before
any is loaded, and a watch that stops the session cleanly if memory runs low later.

Standard library only: it runs under Kaggle's system Python, before any model is loaded.
"""
from __future__ import annotations

import subprocess
import threading
from pathlib import Path

MIB = 1 << 20
GPU_MARGIN = 1024
RAM_MARGIN = 3072
# A server's own use of system RAM: the CUDA context, the token embeddings and its buffers.
SERVER_RAM = 2048
# llama-server's default; serve.sh doesn't set the flag for the council.
DEFAULT_CHECKPOINTS = 32
# GPU MiB for one launch of a model file. The judges' are what nvidia-smi showed on a Kaggle T4 on
# 12 and 13 December 2026. Qwen's is llama-fit-params' estimate, which for the judges came out between 38 MiB under
# and 762 MiB over the measured figure, so the margin covers it until a session measures it.
PINS = {
    "Qwen3.5-9B-Q6_K.gguf": {"bytes": 7458301152, "slots": 4, "ctx": 24576, "gpu": 10192, "checkpoint": 50.25},
    "gemma-4-12B-it-Q4_K_M.gguf": {"bytes": 7662533088, "slots": 4, "ctx": 24576, "gpu": 10625, "checkpoint": None},
    "gpt-oss-20b-Q8_0.gguf": {"bytes": 12109567168, "slots": 4, "ctx": 24576, "gpu": 13591, "checkpoint": None},
    "phi-4-Q4_K.gguf": {"bytes": 9053114560, "slots": 1, "ctx": 7168, "gpu": 10035, "checkpoint": None},
}


class WontFit(SystemExit):
    pass


def need(argv: list[str]) -> tuple[int, int]:
    """(GPU MiB, system RAM MiB) a llama-server command needs; refused if nobody has sized that launch."""
    opts = dict(zip(argv, argv[1:]))
    model = Path(opts["-m"])
    pin = PINS.get(model.name)
    if not pin:
        raise WontFit(f"{model.name} has no memory pin; size it before loading it")
    if model.stat().st_size != pin["bytes"]:
        raise WontFit(f"{model.name} isn't the file its memory pin was made for")
    if opts.get("-ngl") != "99" or opts.get("--load-mode") != "none":
        raise WontFit(f"{model.name}: the pin holds only for -ngl 99 --load-mode none")
    slots, ctx = int(opts["-np"]), int(opts["--kv-unified-per-slot"])
    # The slots share one cache, so what it takes goes by their total; fewer, longer slots take no more.
    if slots > pin["slots"] or slots * ctx > pin["slots"] * pin["ctx"]:
        raise WontFit(f"{model.name}: {slots} slots of {ctx} is more than the {pin['slots']} of {pin['ctx']} it was sized for")
    checkpoints = slots * int(opts.get("--ctx-checkpoints", DEFAULT_CHECKPOINTS))
    if checkpoints and pin["checkpoint"] is None:
        raise WontFit(f"{model.name}: its checkpoints were never sized; pass --ctx-checkpoints 0")
    # The file passes through system RAM only while loading, and checkpoints build up only afterwards.
    ram = max(pin["bytes"] / MIB, checkpoints * (pin["checkpoint"] or 0))
    return pin["gpu"], round(ram) + SERVER_RAM


def free_gpu() -> dict[int, int]:
    r = subprocess.run(["nvidia-smi", "--query-gpu=index,memory.free", "--format=csv,noheader,nounits"],
                       capture_output=True, text=True, check=True, timeout=60)
    return {int(i): int(m) for i, m in (line.split(",") for line in r.stdout.strip().splitlines())}


# cgroup v2, then v1: the limit, the use, and the file-cache fields of its stat file.
CGROUPS = (("memory.max", "memory.current", "memory.stat", ("inactive_file", "active_file")),
           ("memory/memory.limit_in_bytes", "memory/memory.usage_in_bytes", "memory/memory.stat",
            ("total_inactive_file", "total_active_file")))


def free_ram(meminfo: Path = Path("/proc/meminfo"), cgroup: Path = Path("/sys/fs/cgroup")) -> int:
    """MiB this session can still use: the machine's, or the container's limit if that is lower."""
    fields = dict(line.split(":", 1) for line in meminfo.read_text().splitlines() if ":" in line)
    free = int(fields["MemAvailable"].split()[0]) // 1024
    for limit, use, stat, cached in CGROUPS:
        try:
            most = (cgroup / limit).read_text().strip()
            if most == "max":
                continue
            stats = dict(line.split() for line in (cgroup / stat).read_text().splitlines())
            # File cache counts as used there, though the kernel gives it back.
            used = int((cgroup / use).read_text()) - sum(int(stats.get(k, 0)) for k in cached)
            free = min(free, (int(most) - used) // MIB)
        except OSError:
            continue
    return free


def require_room(servers: dict[int, list[str]]) -> str:
    """Stop unless every server (GPU index -> its command) fits at the same time; returns what was checked."""
    gpus, ram_free, ram_need, parts = free_gpu(), free_ram(), RAM_MARGIN, []
    for g, argv in servers.items():
        vram, ram = need(argv)
        ram_need += ram
        name = Path(dict(zip(argv, argv[1:]))["-m"]).name
        parts.append(f"GPU {g} {name} {vram + GPU_MARGIN} of {gpus.get(g, 0)} MiB")
        if vram + GPU_MARGIN > gpus.get(g, 0):
            raise WontFit(f"{name} won't fit on GPU {g}: it needs {vram} MiB and a margin of {GPU_MARGIN}, and "
                          f"{gpus.get(g, 0)} MiB is free. Nothing was loaded")
    if ram_need > ram_free:
        raise WontFit(f"the models won't fit in system RAM together: they need {ram_need} MiB with the margin, and "
                      f"{ram_free} MiB is free. Nothing was loaded")
    return f"memory fits: {'; '.join(parts)}; RAM {ram_need} of {ram_free} MiB"


class Watch:
    """Calls on_low once if free system RAM falls under the floor; lowest is the least seen, for the record."""
    # GPU memory is taken in full when a server loads, so only RAM can run out later.
    def __init__(self, on_low, floor: int = 1536, every: float = 5, read=free_ram):
        self.on_low, self.floor, self.every, self.read = on_low, floor, every, read
        self.lowest: int | None = None
        self.low = False
        self.over = threading.Event()
        self.thread = threading.Thread(target=self.loop, daemon=True)

    def loop(self) -> None:
        while not self.over.wait(self.every):
            try:
                free = self.read()
            except (OSError, KeyError, ValueError):
                continue
            self.lowest = free if self.lowest is None else min(self.lowest, free)
            if free < self.floor:
                self.low = True
                self.on_low()
                return

    def __enter__(self) -> Watch:
        self.thread.start()
        return self

    def __exit__(self, *_) -> None:
        self.over.set()
