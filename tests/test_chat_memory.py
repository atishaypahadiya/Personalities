import pytest

from council.chat import memory

PIN = {"bytes": 1000, "slots": 4, "ctx": 24576, "gpu": 10000, "checkpoint": None}
PINS = {"m.gguf": PIN}
NEED = 10000 + memory.mc.SERVER_RAM


def mem(mib: int) -> dict:
    return {"level": 50, "memsize": 2 * mib * (1 << 20)}


@pytest.fixture
def model(tmp_path):
    f = tmp_path / "m.gguf"
    f.write_bytes(b"x" * 1000)
    return f


def test_need_is_gpu_plus_server_ram(model):
    assert memory.need_mib(model, 4, 24576, PINS) == NEED


def test_free_is_percent_of_memsize():
    assert memory.free_mib(72, 24 * 1024 * (1 << 20)) == 17694


def test_fits_when_free_is_need_plus_headroom(model):
    assert memory.room(model, 4, 24576, **mem(NEED + 3072), pins=PINS) is None


def test_short_names_both_figures(model):
    free = NEED + 3072 - 1024
    msg = memory.room(model, 4, 24576, **mem(free), pins=PINS)
    assert msg == f"The model needs {(NEED + 3072) / 1024:.1f} GB and {free / 1024:.1f} GB is free, so it isn't loading."


def test_no_pin_names_the_file(model):
    assert "m.gguf" in memory.room(model, 4, 24576, **mem(99999), pins={})


def test_size_mismatch_names_the_file(model):
    model.write_bytes(b"x" * 5)
    assert "m.gguf" in memory.room(model, 4, 24576, **mem(99999), pins=PINS)


def test_slots_or_ctx_beyond_pin_refused(model):
    assert "m.gguf" in memory.room(model, 5, 24576, **mem(99999), pins=PINS)
    assert "m.gguf" in memory.room(model, 4, 30000, **mem(99999), pins=PINS)


def test_one_mib_short_of_headroom_refuses(model):
    assert memory.room(model, 4, 24576, **mem(NEED + 3071), pins=PINS) is not None


def test_missing_file_names_it(tmp_path):
    msg = memory.room(tmp_path / "gone.gguf", 4, 24576, **mem(99999), pins={"gone.gguf": PIN})
    assert msg == "gone.gguf isn't there, so it isn't loading."


def test_unreadable_sysctl_refuses(model, monkeypatch):
    def boom(*a, **k):
        raise FileNotFoundError("sysctl")
    monkeypatch.setattr(memory.subprocess, "run", boom)
    assert memory.room(model, 4, 24576, pins=PINS) == memory.UNREADABLE


def test_non_numeric_sysctl_refuses(model, monkeypatch):
    class Out:
        stdout = "n/a\n"
    monkeypatch.setattr(memory.subprocess, "run", lambda *a, **k: Out())
    assert memory.room(model, 4, 24576, pins=PINS) == memory.UNREADABLE


def test_need_counts_context_checkpoints_per_slot(model):
    pins = {"m.gguf": {**PIN, "checkpoint": 50.25}}
    assert memory.CHECKPOINTS == 4
    assert memory.need_mib(model, 4, 24576, pins) == NEED + 804
    assert memory.need_mib(model, 2, 24576, pins) == NEED + 402


def test_qwens_pin_has_its_checkpoint_size():
    assert memory.mc.PINS["Qwen3.5-9B-Q6_K.gguf"]["checkpoint"] == 50.25
