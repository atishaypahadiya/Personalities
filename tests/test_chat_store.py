import json
from datetime import datetime

from council.chat.store import Chats


def test_append_and_load_round_trip(tmp_path):
    chats = Chats(tmp_path / "runs")
    cid = chats.new()
    chats.append(cid, {"role": "owner", "text": "hi"})
    chats.append(cid, {"type": "panel", "run": "r1"})
    assert chats.load(cid) == [{"role": "owner", "text": "hi"}, {"type": "panel", "run": "r1"}]
    data = json.loads((tmp_path / "runs" / "chats" / f"{cid}.json").read_text())
    assert data["id"] == cid and datetime.fromisoformat(data["created"]).tzinfo
    assert not list((tmp_path / "runs" / "chats").glob("*.tmp"))


def test_latest_is_the_newest_or_none(tmp_path):
    chats = Chats(tmp_path)
    assert chats.latest() is None
    a = chats.new()
    (tmp_path / "chats" / "2099-01-01-000000-ffff.json").write_text("{}")
    assert chats.latest() == "2099-01-01-000000-ffff" and a != chats.latest()


def test_new_ids_differ_within_a_second(tmp_path):
    chats = Chats(tmp_path)
    assert len({chats.new() for _ in range(20)}) == 20


def test_referencing_finds_chats_with_a_panel_for_the_run(tmp_path):
    chats = Chats(tmp_path)
    a, b, c = chats.new(), chats.new(), chats.new()
    chats.append(a, {"type": "panel", "run": "r1"})
    chats.append(b, {"role": "owner", "text": "r1"})
    chats.append(c, {"type": "panel", "run": "r2"})
    assert chats.referencing("r1") == [tmp_path / "chats" / f"{a}.json"]


def test_append_after_forget_raises_and_leaves_nothing(tmp_path):
    import pytest
    from council import forget
    from council.chat.store import ChatGone
    chats = Chats(tmp_path)
    cid = chats.new()
    chats.append(cid, {"a": 1})
    files, _ = forget.chat_files(tmp_path, [cid], False, [])
    assert all(err is None for _, _, err in forget.forget(files, [], False))
    with pytest.raises(ChatGone):
        chats.append(cid, {"a": 2})
    assert list((tmp_path / "chats").iterdir()) == []


def test_concurrent_appends_both_land(tmp_path):
    from concurrent.futures import ThreadPoolExecutor
    chats = Chats(tmp_path)
    cid = chats.new()
    with ThreadPoolExecutor(8) as ex:
        list(ex.map(lambda i: chats.append(cid, {"i": i}), range(40)))
    assert sorted(e["i"] for e in chats.load(cid)) == list(range(40))


def test_a_failed_write_leaves_no_temp_file(tmp_path, monkeypatch):
    import pytest
    chats = Chats(tmp_path)
    cid = chats.new()

    def boom(*a):
        raise OSError("disk full")
    monkeypatch.setattr("os.replace", boom)
    with pytest.raises(OSError):
        chats.append(cid, {"a": 1})
    assert not list((tmp_path / "chats").glob("*.tmp"))


def test_bad_ids_are_rejected(tmp_path):
    import pytest
    chats = Chats(tmp_path)
    for bad in ("../x", "", "a/b"):
        with pytest.raises(ValueError):
            chats.load(bad)
        with pytest.raises(ValueError):
            chats.append(bad, {})


def test_forget_chats_cannot_delete_a_chat_mid_append(tmp_path):
    import threading
    import time

    import pytest
    from council import forget
    from council.chat.store import ChatGone, locked
    chats = Chats(tmp_path)
    cid = chats.new()
    path = tmp_path / "chats" / f"{cid}.json"
    past_check = threading.Event()

    def appender():
        with locked(path):
            assert path.exists()
            data = chats._read(cid)
            past_check.set()
            time.sleep(0.3)
            data["entries"].append({"a": 1})
            chats._write(cid, data)

    t = threading.Thread(target=appender)
    t.start()
    past_check.wait(5)
    files, _ = forget.chat_files(tmp_path, [], True, [])
    assert all(err is None for _, _, err in forget.forget(files, [], False))
    t.join(5)
    assert not path.exists()
    with pytest.raises(ChatGone):
        chats.append(cid, {"a": 2})
    assert list((tmp_path / "chats").iterdir()) == []


def test_append_returns_the_new_entry_index(tmp_path):
    chats = Chats(tmp_path)
    cid = chats.new()
    assert chats.append(cid, {"role": "owner", "text": "a"}) == 0
    assert chats.append(cid, {"role": "model", "text": "b"}) == 1


def test_summaries_list_chats_with_a_message_most_recently_active_first(tmp_path):
    chats = Chats(tmp_path)
    old, empty, asks, new = chats.new(), chats.new(), chats.new(), chats.new()
    chats.append(old, {"role": "owner", "text": "First idea\nmore lines", "at": "2026-12-15T09:00:00+00:00"})
    chats.append(old, {"type": "panel", "run": "r1", "at": "2026-12-15T09:01:00+00:00"})
    chats.append(old, {"role": "model", "text": "ok", "at": "2026-12-15T11:00:00+00:00"})
    chats.append(asks, {"role": "owner", "text": "@skeptic why", "at": "2026-12-15T12:00:00+00:00"})
    chats.append(new, {"role": "owner", "text": "x" * 80, "at": "2026-12-15T10:00:00+00:00"})
    (chats.dir / ".tmp.json").write_text("{")
    got = chats.summaries()
    assert [c["id"] for c in got] == [old, new] and empty not in str(got)
    assert got[0] == {"id": old, "title": "First idea", "at": "2026-12-15T11:00:00+00:00", "panels": 1}
    assert len(got[1]["title"]) == 60 and got[1]["title"].endswith("…")
