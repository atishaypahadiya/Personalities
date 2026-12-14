import sys
import threading
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "kaggle"))
import memory_check as mc  # noqa: E402


def command(folder: Path, name: str, *extra: str, slots: int = 4, ctx: int = 24576, size: int | None = None) -> list[str]:
    f = folder / name
    with open(f, "wb") as fh:
        fh.truncate(mc.PINS[name]["bytes"] if size is None else size)
    return ["llama-server", "-m", str(f), "-np", str(slots), "-kvu", "--kv-unified-per-slot", str(ctx),
            *extra, "-ngl", "99", "--load-mode", "none"]


NO_CHECKPOINTS = ("--ctx-checkpoints", "0")
QWEN, GEMMA, OSS, PHI = mc.PINS


@pytest.fixture
def t4(monkeypatch):
    free = {"gpu": {0: 14900, 1: 14900}, "ram": 29000}
    monkeypatch.setattr(mc, "free_gpu", lambda: free["gpu"])
    monkeypatch.setattr(mc, "free_ram", lambda: free["ram"])
    return free


def test_every_model_has_a_gpu_figure():
    assert all(p["gpu"] > p["bytes"] / mc.MIB for p in mc.PINS.values())


def test_the_sessions_we_run_fit_a_t4_pair(tmp_path, t4):
    qwen = command(tmp_path, QWEN)
    assert "memory fits" in mc.require_room({0: qwen, 1: qwen})
    assert "memory fits" in mc.require_room({0: command(tmp_path, GEMMA, *NO_CHECKPOINTS),
                                             1: command(tmp_path, OSS, *NO_CHECKPOINTS)})
    assert "memory fits" in mc.require_room({0: command(tmp_path, PHI, *NO_CHECKPOINTS, slots=1, ctx=7168)})


def test_fewer_longer_slots_fit_up_to_the_sized_total(tmp_path, t4):
    assert "memory fits" in mc.require_room({1: command(tmp_path, OSS, *NO_CHECKPOINTS, slots=3, ctx=32768)})
    with pytest.raises(mc.WontFit, match="3 slots of 32769"):
        mc.require_room({1: command(tmp_path, OSS, *NO_CHECKPOINTS, slots=3, ctx=32769)})


def test_a_model_is_refused_when_its_gpu_or_the_ram_is_short(tmp_path, t4):
    qwen = command(tmp_path, QWEN)
    t4["gpu"] = {0: 14900, 1: 6000}
    with pytest.raises(mc.WontFit, match="won't fit on GPU 1.*Nothing was loaded"):
        mc.require_room({0: qwen, 1: qwen})
    t4["gpu"] = {0: 14900}
    with pytest.raises(mc.WontFit, match="GPU 1"):
        mc.require_room({0: qwen, 1: qwen})
    t4.update(gpu={0: 14900, 1: 14900}, ram=14000)
    with pytest.raises(mc.WontFit, match="system RAM together"):
        mc.require_room({0: qwen, 1: qwen})


@pytest.mark.parametrize("make, why", [
    (lambda d: command(d, QWEN, size=5), "isn't the file"),
    (lambda d: command(d, QWEN, slots=8), "more than the 4"),
    (lambda d: command(d, QWEN, ctx=32768), "more than the 4"),
    (lambda d: command(d, GEMMA), "checkpoints were never sized"),
    (lambda d: command(d, QWEN)[:-4], "holds only for"),
    (lambda d: ["llama-server", "-m", str(d / "other.gguf")], "no memory pin"),
])
def test_a_launch_nobody_sized_is_refused(tmp_path, t4, make, why):
    with pytest.raises(mc.WontFit, match=why):
        mc.require_room({0: make(tmp_path)})


def test_free_ram_is_the_lower_of_the_machines_and_the_containers(tmp_path):
    (tmp_path / "meminfo").write_text("MemTotal: 32000000 kB\nMemAvailable: 30720000 kB\n")
    assert mc.free_ram(tmp_path / "meminfo", tmp_path / "none") == 30000
    (tmp_path / "memory.max").write_text(f"{16000 * mc.MIB}\n")
    (tmp_path / "memory.current").write_text(f"{6000 * mc.MIB}\n")
    (tmp_path / "memory.stat").write_text(f"anon 1\ninactive_file {1000 * mc.MIB}\nactive_file {3000 * mc.MIB}\n")
    assert mc.free_ram(tmp_path / "meminfo", tmp_path) == 14000
    (tmp_path / "memory.max").write_text("max\n")
    assert mc.free_ram(tmp_path / "meminfo", tmp_path) == 30000


def test_free_ram_reads_the_older_containers_limit_too(tmp_path):
    (tmp_path / "meminfo").write_text("MemAvailable: 30720000 kB\n")
    (tmp_path / "memory").mkdir()
    (tmp_path / "memory" / "memory.limit_in_bytes").write_text(f"{16000 * mc.MIB}\n")
    (tmp_path / "memory" / "memory.usage_in_bytes").write_text(f"{6000 * mc.MIB}\n")
    (tmp_path / "memory" / "memory.stat").write_text(f"total_inactive_file {500 * mc.MIB}\ntotal_active_file 0\n")
    assert mc.free_ram(tmp_path / "meminfo", tmp_path) == 10500


def test_the_watch_stops_the_session_once_when_memory_runs_low():
    reads, called, done = iter([9000, 4000, 1000, 900]), [], threading.Event()

    def on_low():
        called.append(1)
        done.set()
    with mc.Watch(on_low, every=0.001, read=lambda: next(reads)) as w:
        assert done.wait(5)
        w.thread.join(5)
    assert called == [1] and w.low and w.lowest == 1000
