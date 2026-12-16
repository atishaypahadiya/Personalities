import json
import os
import socket
import time

import pytest

import asyncio

from council import cli, forget, runlock

OLD = time.time() - 3600


def age(*paths):
    for p in paths:
        os.utime(p, (OLD, OLD), follow_symlinks=False)


def state_with_leftovers(tmp_path):
    state = tmp_path / "state"
    (state / "slots-8080").mkdir(parents=True)
    (state / "slots-8080" / "council-prefix.bin").write_bytes(b"the work")
    (state / "slots-8080" / "probe.bin").write_bytes(b"the work again")
    (state / "slots-8081").mkdir()
    (state / "slots-8082").mkdir()
    (state / ".key.a1b2c3").write_text("")
    for port in (8080, 8081):
        (state / f"server-{port}.key").write_text("k")
        (state / f"server-{port}.json").write_text("{}")
    (state / "recruiter.log").write_text("not ours to delete")
    age(*state.rglob("*"))
    return state


def names(state, paths):
    return {p.relative_to(state).as_posix() for p in paths}


def test_saved_slots_and_dead_servers_files_go_but_a_live_servers_stay(tmp_path):
    state = state_with_leftovers(tmp_path)
    found, kept, _ = forget.leftovers(state, is_live=lambda port: port in (8080, 8082))
    assert names(state, found) == {"slots-8080/council-prefix.bin", "slots-8080/probe.bin", ".key.a1b2c3",
                                   "server-8081.key", "server-8081.json", "slots-8081"}
    assert kept == {8080: "still running", 8082: "still running"}


def test_nothing_outside_what_serve_sh_makes_is_touched(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    elsewhere = tmp_path / "elsewhere"
    (elsewhere / "sub").mkdir(parents=True)
    (elsewhere / "precious.txt").write_text("keep")
    (state / "slots-9999").symlink_to(elsewhere)
    (state / "slots-backup").mkdir()
    (state / "slots-backup" / "notes.txt").write_text("keep")
    (state / ".key.dir").mkdir()
    (state / "slots-8085" / "sub").mkdir(parents=True)
    (state / "slots-8085" / "sub" / "deep.bin").write_text("keep")
    (state / "slots-8086").mkdir()
    (state / "slots-8086" / "linked.bin").symlink_to(elsewhere / "precious.txt")
    age(*state.rglob("*"))
    found, _, _ = forget.leftovers(state, is_live=lambda port: False)
    assert names(state, found) == {"slots-8086/linked.bin", "slots-8086"}
    list(forget.forget(found, [], dry_run=False))
    assert (elsewhere / "precious.txt").read_text() == "keep" and (state / "slots-8085" / "sub" / "deep.bin").exists()


def test_a_key_just_written_is_kept_while_its_server_starts(tmp_path):
    state = tmp_path / "state"
    state.mkdir()
    (state / "server-8090.key").write_text("k")
    found, kept, _ = forget.leftovers(state, is_live=lambda port: False)
    assert found == [] and "under a minute ago" in kept[8090]


def test_the_real_check_sees_a_listening_server_and_a_live_pid(tmp_path):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        assert forget.server_live(tmp_path, s.getsockname()[1])
    (tmp_path / "server-1.json").write_text(f'{{"pid": {os.getpid()}}}')
    assert forget.server_live(tmp_path, 1)


def test_a_dry_run_deletes_nothing(tmp_path):
    state = state_with_leftovers(tmp_path)
    found, _, _ = forget.leftovers(state, is_live=lambda port: False)
    assert all(err is None for _, _, err in forget.forget(found, [], dry_run=True))
    assert all(p.exists() for p in found)
    list(forget.forget(found, [], dry_run=False))
    assert not any(p.exists() for p in found) and (state / "recruiter.log").exists()


def make_runs(tmp_path):
    runs = tmp_path / "runs"
    for name in ("2026-12-06-a", "eval-x/2026-12-06-b", "2026-12-06-c"):
        (runs / name).mkdir(parents=True)
        (runs / name / "run.json").write_text("{}")
    (tmp_path / "elsewhere").mkdir()
    (runs / "latest").symlink_to(runs / "2026-12-06-a")
    (runs / "outside").symlink_to(tmp_path / "elsewhere")
    age(*runs.rglob("*"), *[runs / n for n in ("2026-12-06-a", "eval-x", "2026-12-06-c")])
    return runs


@pytest.mark.parametrize("ref", ["runs", "elsewhere", "runs/../elsewhere", "runs/missing", "runs/latest",
                                 "runs/outside"])
def test_only_a_real_folder_inside_runs_can_be_named(tmp_path, ref):
    runs = make_runs(tmp_path)
    with pytest.raises(ValueError):
        forget.run_folders([str(tmp_path / ref)], runs)


def test_runs_by_exact_name_with_repeats_and_nesting_collapsed(tmp_path):
    runs = make_runs(tmp_path)
    got, _ = forget.run_folders(["eval-x", str(runs / "eval-x" / "2026-12-06-b"), "2026-12-06-a", "2026-12-06-a"], runs)
    assert got == [(runs / "2026-12-06-a").resolve(), (runs / "eval-x").resolve()]
    with pytest.raises(ValueError):
        forget.run_folders(["2026-12-06"], runs)


def test_a_run_still_being_written_is_refused(tmp_path):
    runs = make_runs(tmp_path)
    (runs / "2026-12-06-c" / "seat-1.json").write_text("{}")
    with pytest.raises(ValueError, match="may still be running"):
        forget.run_folders(["2026-12-06-c"], runs)


def test_a_failure_partway_is_reported_and_the_rest_carries_on(tmp_path, monkeypatch):
    state = state_with_leftovers(tmp_path)
    found, _, _ = forget.leftovers(state, is_live=lambda port: False)
    real = type(found[0]).unlink

    def unlink(self, missing_ok=False):
        if self.name == "probe.bin":
            raise PermissionError(13, "Permission denied")
        return real(self, missing_ok=missing_ok)
    monkeypatch.setattr(type(found[0]), "unlink", unlink)
    out = list(forget.forget(found, [], dry_run=False))
    # The folder stays too: rmdir refuses a folder that still holds the file.
    assert [p.name for p, _, err in out if err] == ["probe.bin", "slots-8080"]
    assert not (state / "server-8081.key").exists()


def test_the_command(tmp_path, monkeypatch, capsys):
    state = state_with_leftovers(tmp_path)
    runs = make_runs(tmp_path)
    monkeypatch.setattr(cli, "STATE_DIR", state)
    monkeypatch.setattr(cli, "RUNS", runs)
    monkeypatch.setattr(forget, "server_live", lambda state, port: port == 8080)
    assert cli.main(["forget", "2026-12-06-a"]) == 0
    out = capsys.readouterr().out
    assert not (runs / "2026-12-06-a").exists() and (runs / "2026-12-06-c").exists()
    assert not (state / "slots-8080" / "probe.bin").exists() and (state / "server-8080.key").exists()
    assert "(0.0 MB)" in out and "server-8081.key\n" in out and "server on :8080, which is still running" in out
    assert cli.main(["forget", str(tmp_path)]) == 1


def test_nothing_left_says_so(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "STATE_DIR", tmp_path)
    assert cli.main(["forget"]) == 0 and "nothing to forget" in capsys.readouterr().out


def test_a_run_holding_its_lock_is_refused_however_quiet_and_free_once_it_stops(tmp_path):
    runs = make_runs(tmp_path)
    run = runs / "2026-12-06-c"
    seen = []

    @runlock.writes("run_dir")
    async def review(run_dir):
        with pytest.raises(ValueError, match="still running"):
            forget.run_folders(["2026-12-06-c"], runs)
        with pytest.raises(ValueError, match="still running"):
            forget.run_folders([str(runs)], tmp_path)
        seen.append(True)
        seen.append(True)
    asyncio.run(review(run))
    age(*run.rglob("*"))
    assert seen and forget.run_folders(["2026-12-06-c"], runs)[0] == [run.resolve()]


def test_a_lock_the_command_cant_take_from_a_dead_process_doesnt_block(tmp_path):
    runs = make_runs(tmp_path)
    (runs / "2026-12-06-c" / ".lock").write_text("")
    assert forget.run_folders(["2026-12-06-c"], runs)[0]


def test_an_unreadable_slot_folder_is_reported_not_raised(tmp_path, monkeypatch, capsys):
    state = state_with_leftovers(tmp_path)
    (state / "slots-8083").mkdir()
    (state / "slots-8083").chmod(0)
    try:
        monkeypatch.setattr(cli, "STATE_DIR", state)
        monkeypatch.setattr(forget, "server_live", lambda state, port: False)
        assert cli.main(["forget", "--dry-run"]) == 1
        assert "could not read" in capsys.readouterr().err
    finally:
        (state / "slots-8083").chmod(0o700)


def test_a_nonsense_pid_falls_through_to_the_port_checks(tmp_path):
    (tmp_path / "server-1.json").write_text('{"pid": 99999999999999999999}')
    assert forget.server_live(tmp_path, 1) is False


def test_a_finished_run_inside_a_running_eval_is_refused(tmp_path):
    runs = make_runs(tmp_path)

    @runlock.writes("eval_dir")
    async def suite(eval_dir):
        with pytest.raises(ValueError, match="still running"):
            forget.run_folders(["eval-x/2026-12-06-b"], runs)
    asyncio.run(suite(runs / "eval-x"))


def test_the_check_holds_the_folder_until_the_caller_lets_go(tmp_path):
    runs = make_runs(tmp_path)
    (runs / "2026-12-06-c" / ".lock").write_text("")
    _, held = forget.run_folders(["2026-12-06-c"], runs)
    with pytest.raises(BlockingIOError):
        fd = os.open(runs / "2026-12-06-c" / ".lock", os.O_RDONLY)
        try:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        finally:
            os.close(fd)
    for fd in held:
        os.close(fd)


def test_a_replay_copy_leaves_the_source_locks_behind(tmp_path):
    from council import eval as ev
    src = tmp_path / "src"
    src.mkdir()
    (src / "run.json").write_text('{"cards": {}, "stages": {}, "seats": []}')
    (src / ".lock").write_text("")
    ev.copy_for_replay(src, tmp_path / "dst", {"id": "chair", "revision": "x"})
    assert not (tmp_path / "dst" / ".lock").exists()


def test_folders_that_share_a_lock_can_be_named_together(tmp_path):
    runs = make_runs(tmp_path)
    (runs / "eval-x" / "2026-12-06-d").mkdir()
    for d in ("eval-x", "eval-x/2026-12-06-b", "eval-x/2026-12-06-d", "2026-12-06-a"):
        (runs / d / ".lock").write_text("")
    got, held = forget.run_folders(["eval-x/2026-12-06-b", "eval-x/2026-12-06-d", "2026-12-06-a",
                                    "2026-12-06-a"], runs)
    assert len(got) == 3 and len(held) == 4
    for fd in held:
        os.close(fd)
    got, held = forget.run_folders(["eval-x", "eval-x/2026-12-06-b"], runs)
    assert got == [(runs / "eval-x").resolve()]
    for fd in held:
        os.close(fd)


def chat_with_panel(runs, cid, run):
    d = runs / "chats"
    d.mkdir(exist_ok=True)
    (d / f"{cid}.json").write_text(json.dumps({"id": cid, "created": "x", "entries": [{"type": "panel", "run": run}]}))
    return d / f"{cid}.json"


def test_forgetting_a_run_deletes_the_chats_that_reference_it(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "STATE_DIR", tmp_path / "state")
    runs = make_runs(tmp_path)
    monkeypatch.setattr(cli, "RUNS", runs)
    mine = chat_with_panel(runs, "c1", "2026-12-06-a")
    other = chat_with_panel(runs, "c2", "2026-12-06-c")
    assert cli.main(["forget", "--dry-run", "2026-12-06-a"]) == 0
    out = capsys.readouterr().out
    assert f"would delete  {mine}  (" in out and mine.exists()
    assert cli.main(["forget", "2026-12-06-a"]) == 0
    assert not mine.exists() and other.exists()


def test_chat_and_chats_flags(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "STATE_DIR", tmp_path / "state")
    runs = make_runs(tmp_path)
    monkeypatch.setattr(cli, "RUNS", runs)
    a, b = chat_with_panel(runs, "c1", "x"), chat_with_panel(runs, "c2", "x")
    assert cli.main(["forget", "--chat", "nope"]) == 1
    assert "nope" in capsys.readouterr().err and a.exists()
    assert cli.main(["forget", "--chat", "c1"]) == 0
    assert not a.exists() and b.exists()
    assert cli.main(["forget", "--chats"]) == 0
    assert not b.exists() and (runs / "2026-12-06-a").exists()


def test_the_chats_folder_is_not_a_run(tmp_path):
    runs = make_runs(tmp_path)
    chat_with_panel(runs, "c1", "x")
    with pytest.raises(ValueError):
        forget.run_folders(["chats"], runs)


def test_bad_chat_ids_are_unknown_and_strays_go(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "STATE_DIR", tmp_path / "state")
    runs = make_runs(tmp_path)
    monkeypatch.setattr(cli, "RUNS", runs)
    chat_with_panel(runs, "c1", "x")
    (runs / "chats" / ".c1.json.abc.tmp").write_text("")
    (runs / "chats" / ".gone.lock").write_text("")
    (tmp_path / "secret.json").write_text("{}")
    assert cli.main(["forget", "--chat", "../../secret"]) == 1
    assert (tmp_path / "secret.json").exists()
    assert cli.main(["forget", "--chats"]) == 0
    assert list((runs / "chats").iterdir()) == []


def test_forgetting_a_chat_deletes_its_dropped_files(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cli, "STATE_DIR", tmp_path / "state")
    runs = make_runs(tmp_path)
    monkeypatch.setattr(cli, "RUNS", runs)
    a, b = chat_with_panel(runs, "c1", "x"), chat_with_panel(runs, "c2", "x")
    for cid in ("c1", "c2"):
        (runs / "chats" / f"{cid}.files").mkdir()
        (runs / "chats" / f"{cid}.files" / "draft.md").write_text("my draft")
    assert cli.main(["forget", "--chat", "c1"]) == 0
    assert not a.exists() and not (runs / "chats" / "c1.files").exists()
    assert (runs / "chats" / "c2.files" / "draft.md").exists()
    # A files folder whose chat is already gone goes with the next sweep.
    b.unlink()
    assert cli.main(["forget", "--chats"]) == 0
    assert list((runs / "chats").iterdir()) == []
