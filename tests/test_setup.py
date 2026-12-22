import hashlib
import io
from pathlib import Path
import json
import os
import tarfile

import httpx
import pytest

from council import cli, install, serve
from council.chat import memory

GB = 1 << 30
GOOD = install.Mac("Darwin", True, 24 * GB, 200 * 10**9)
MODEL_BYTES = b"GGUF" + bytes(range(256)) * 64


def archive(entries=None) -> bytes:
    """A stand-in for the llama.cpp release: a top folder holding the server, a library and a link to it."""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as t:
        def add(name, data=b"", mode=0o644, kind=tarfile.REGTYPE, link=""):
            info = tarfile.TarInfo(name)
            info.size, info.mode, info.type, info.linkname = len(data), mode, kind, link
            t.addfile(info, io.BytesIO(data) if kind == tarfile.REGTYPE else None)
        for e in entries or [("llama-b1/llama-server", b"#!/bin/sh\necho version: 1 (abc)\n", 0o755),
                             ("llama-b1/libllama.1.dylib", b"lib", 0o644),
                             ("llama-b1/libllama.dylib", b"", 0o777, tarfile.SYMTYPE, "libllama.1.dylib")]:
            add(*e)
    return buf.getvalue()


def piece(key, url, data):
    return install.Piece(key, key, url, len(data), hashlib.sha256(data).hexdigest())


@pytest.fixture
def pins(monkeypatch):
    """Small pieces in place of the real pins, served by a stand-in for GitHub and Hugging Face."""
    files = {"https://gh.test/server.tar.gz": archive(), "https://hf.test/model.gguf": MODEL_BYTES}
    server = piece("server", "https://gh.test/server.tar.gz", files["https://gh.test/server.tar.gz"])
    model = piece("model", "https://hf.test/model.gguf", MODEL_BYTES)
    monkeypatch.setattr(install, "SERVER", server)
    monkeypatch.setattr(install, "MODEL", model)
    monkeypatch.setattr(install, "PIECES", (server, model))
    asked = []

    def handler(request):
        asked.append(str(request.url))
        return httpx.Response(200, content=files[str(request.url)])
    return files, asked, handler


def client(handler):
    return httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=True)


def nothing_left(home, existed=False):
    if existed:
        return list(home.iterdir()) == []
    return not home.exists()


def run(home, handler=None, **kw):
    kw.setdefault("mac", GOOD)
    kw.setdefault("check_version", lambda binary: "version: 1 (abc)")
    out = io.StringIO()
    code = install.setup(home, client=client(handler or (lambda r: pytest.fail("downloaded"))), out=out, **kw)
    return code, out.getvalue()


@pytest.mark.parametrize("mac, says", [
    (install.Mac("Linux", False, 64 * GB, 500 * 10**9), "Apple Silicon; this is Linux"),
    (install.Mac("Darwin", False, 32 * GB, 500 * 10**9), "this Mac has an Intel processor"),
    (install.Mac("Darwin", True, 16 * GB, 500 * 10**9),
     "needs about 16 GB free when it loads, so it needs a Mac with at least 24 GB of memory; this one has 16 GB"),
    (install.Mac("Darwin", True, 18 * GB, 500 * 10**9), "this one has 18 GB"),
    (install.Mac("Darwin", True, 24 * GB, 9 * 10**9), "needs 16 GB free on the disk holding"),
])
def test_a_mac_that_cant_run_it_is_refused_plainly_and_nothing_is_made(tmp_path, mac, says):
    home = tmp_path / "home"
    code, out = run(home, mac=mac)
    assert code == 1 and out.startswith("Not installing.") and says in out
    assert len(out.strip().splitlines()) == 1 and not home.exists()


def test_a_dry_run_says_what_it_would_fetch_and_writes_nothing(tmp_path):
    home = tmp_path / "home"
    code, out = run(home, dry_run=True)
    assert code == 0 and not home.exists()
    assert install.SERVER.url in out and install.MODEL.url in out and install.MODEL.sha256 in out
    assert "7.5 GB" in out and "16.9 MB" in out and "nothing was downloaded" in out


def test_setup_downloads_verifies_and_puts_both_in_place_with_a_manifest(tmp_path, pins):
    files, asked, handler = pins
    home = tmp_path / "home"
    code, out = run(home, handler)
    assert code == 0 and sorted(asked) == sorted(files)
    binary = home / "bin" / "llama-server"
    assert binary.read_bytes().startswith(b"#!/bin/sh") and os.access(binary, os.X_OK)
    assert os.readlink(home / "bin" / "libllama.dylib") == "libllama.1.dylib"
    assert (home / "models" / install.MODEL_FILE).read_bytes() == MODEL_BYTES
    m = json.loads((home / "install.json").read_text())
    assert m["server"]["sha256"] == install.SERVER.sha256 and m["server"]["binary"] == "bin/llama-server"
    assert m["server"]["files"]["bin/llama-server"] == hashlib.sha256(binary.read_bytes()).hexdigest()
    assert m["model"]["sha256"] == install.MODEL.sha256 and m["model"]["revision"] == install.MODEL_REVISION
    assert sorted(p.name for p in home.iterdir()) == ["bin", "install.json", "models"]
    assert f"Installed in {home}" in out and "Next: council chat" in out
    assert install.locate(home) == (binary, home / "models" / install.MODEL_FILE)


def test_a_second_setup_finds_it_installed_and_does_nothing(tmp_path, pins):
    _, _, handler = pins
    home = tmp_path / "home"
    assert run(home, handler)[0] == 0
    before = {p: p.stat().st_mtime_ns for p in home.rglob("*")}
    code, out = run(home)
    assert code == 0 and "Already installed" in out and "Nothing to do" in out
    assert {p: p.stat().st_mtime_ns for p in home.rglob("*")} == before


def test_a_changed_file_is_fetched_again_and_only_that_piece(tmp_path, pins):
    files, asked, handler = pins
    home = tmp_path / "home"
    run(home, handler)
    (home / "models" / install.MODEL_FILE).write_bytes(b"GGUF damaged")
    asked.clear()
    assert run(home, handler)[0] == 0
    assert asked == [install.MODEL.url] and (home / "models" / install.MODEL_FILE).read_bytes() == MODEL_BYTES


def test_a_hash_mismatch_installs_nothing_and_leaves_no_temp_file(tmp_path, pins):
    files, _, handler = pins
    files["https://hf.test/model.gguf"] = MODEL_BYTES[:-1] + b"X"
    home = tmp_path / "home"
    with pytest.raises(install.SetupError, match="doesn't match its pinned sha256"):
        run(home, handler)
    assert nothing_left(home)


def test_a_wrong_size_is_stopped_before_it_fills_the_disk(tmp_path, pins):
    files, _, handler = pins
    files["https://hf.test/model.gguf"] = MODEL_BYTES * 3
    home = tmp_path / "home"
    home.mkdir()
    with pytest.raises(install.SetupError, match="larger than its pinned size"):
        run(home, handler)
    assert nothing_left(home, existed=True)


@pytest.mark.parametrize("stop", [KeyboardInterrupt, httpx.ReadError])
def test_an_interrupted_download_leaves_nothing(tmp_path, pins, stop):
    files, _, handler = pins

    def cut(request):
        if "model" not in str(request.url):
            return handler(request)

        def body():
            yield MODEL_BYTES[:1000]
            raise stop("cut") if stop is KeyboardInterrupt else stop("cut", request=request)
        return httpx.Response(200, content=body())
    home = tmp_path / "home"
    with pytest.raises(KeyboardInterrupt if stop is KeyboardInterrupt else install.SetupError):
        run(home, cut)
    assert nothing_left(home)


def test_a_failed_upgrade_keeps_the_working_install(tmp_path, pins, monkeypatch):
    files, _, handler = pins
    home = tmp_path / "home"
    run(home, handler)
    before = (home / "install.json").read_text()
    newer = archive([("llama-b2/llama-server", b"#!/bin/sh\necho version: 2\n", 0o755)])
    files["https://gh.test/server.tar.gz"] = newer
    server = piece("server", "https://gh.test/server.tar.gz", newer)
    monkeypatch.setattr(install, "SERVER", server)
    monkeypatch.setattr(install, "PIECES", (server, install.MODEL))

    def broken(binary):
        raise install.SetupError("The downloaded llama-server doesn't run on this Mac (killed).")
    with pytest.raises(install.SetupError, match="doesn't run"):
        run(home, handler, check_version=broken)
    assert (home / "install.json").read_text() == before
    assert b"version: 1" in (home / "bin" / "llama-server").read_bytes()
    assert sorted(p.name for p in home.iterdir()) == ["bin", "install.json", "models"]


@pytest.mark.parametrize("entry", [
    ("../evil", b"x", 0o644),
    ("/tmp/evil-abs", b"x", 0o644),
    ("llama-b1/escape", b"", 0o777, tarfile.SYMTYPE, "../../outside"),
    ("llama-b1/abs-link", b"", 0o777, tarfile.SYMTYPE, "/etc/passwd"),
    ("llama-b1/dev", b"", 0o644, tarfile.CHRTYPE),
])
def test_an_archive_with_an_unsafe_entry_is_refused_whole(tmp_path, pins, monkeypatch, entry):
    files, _, handler = pins
    bad = archive([("llama-b1/llama-server", b"#!/bin/sh\n", 0o755), entry])
    files["https://gh.test/server.tar.gz"] = bad
    server = piece("server", "https://gh.test/server.tar.gz", bad)
    monkeypatch.setattr(install, "SERVER", server)
    monkeypatch.setattr(install, "PIECES", (server, install.MODEL))
    home = tmp_path / "home"
    with pytest.raises(install.SetupError, match="unsafe entry"):
        run(home, handler)
    assert nothing_left(home) and not (tmp_path / "evil").exists()


def test_a_running_setup_holds_off_another(tmp_path, pins):
    import fcntl
    _, _, handler = pins
    home = tmp_path / "home"
    home.mkdir()
    held = os.open(home, os.O_RDONLY)
    try:
        fcntl.flock(held, fcntl.LOCK_EX)
        with pytest.raises(install.SetupError, match="Another council setup"):
            run(home, handler)
        assert list(home.iterdir()) == []
    finally:
        os.close(held)


def test_the_cli_says_nothing_was_installed_when_setup_fails(tmp_path, pins, monkeypatch, capsys):
    files, _, handler = pins
    files["https://hf.test/model.gguf"] = b"GGUF wrong"
    monkeypatch.setenv("PERSONALITIES_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(install, "read_mac", lambda home: GOOD)
    monkeypatch.setattr(install, "open_client", lambda: client(handler))
    monkeypatch.setattr(install, "version", lambda binary: "version: 1")
    assert cli.main(["setup"]) == 1
    err = capsys.readouterr().err
    assert "Downloading model stopped" in err or "doesn't match" in err
    assert "Nothing was installed; run council setup to try again." in err
    assert not (tmp_path / "home").exists()


def test_without_an_install_the_launch_says_to_run_setup(tmp_path, monkeypatch):
    monkeypatch.setattr(install.Path, "home", lambda: tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(install.NotInstalled, match="run council setup"):
        install.locate(tmp_path / "nothing")


def test_an_older_setup_keeps_working_without_council_setup(tmp_path, monkeypatch):
    (tmp_path / "models").mkdir()
    (tmp_path / "models" / install.MODEL_FILE).write_bytes(b"")
    (tmp_path / "llama-server").write_text("#!/bin/sh\n")
    (tmp_path / "llama-server").chmod(0o755)
    monkeypatch.setattr(install.Path, "home", lambda: tmp_path)
    monkeypatch.setenv("PATH", str(tmp_path))
    assert install.locate(tmp_path / "nothing") == (tmp_path / "llama-server", tmp_path / "models" / install.MODEL_FILE)


def test_an_install_with_files_gone_says_to_run_setup_again(tmp_path, pins):
    _, _, handler = pins
    home = tmp_path / "home"
    run(home, handler)
    (home / "bin" / "llama-server").unlink()
    with pytest.raises(install.NotInstalled, match="missing files. Run council setup again"):
        install.locate(home)


def test_the_pinned_model_is_the_one_the_memory_check_was_sized_for():
    pin = memory.mc.PINS[install.MODEL_FILE]
    assert pin["bytes"] == install.MODEL.size
    assert (pin["slots"], pin["ctx"]) == (serve.SLOTS, serve.CTX_PER_SLOT)
    assert install.MODEL_REVISION in install.MODEL.url and len(install.MODEL_REVISION) == 40
    assert install.LLAMA_TAG in install.SERVER.url and install.SERVER.url.endswith("macos-arm64.tar.gz")


def test_the_memory_floor_leaves_room_for_what_the_model_needs_when_it_loads():
    import math
    pin = memory.mc.PINS[install.MODEL_FILE]
    need = (pin["gpu"] + memory.mc.SERVER_RAM + math.ceil(serve.SLOTS * memory.CHECKPOINTS * pin["checkpoint"])
            + memory.HEADROOM) << 20
    assert 15 * GB < need <= 16 * GB < install.MIN_RAM


def test_a_24_gb_mac_passes_without_a_warning(tmp_path):
    code, out = run(tmp_path / "home", dry_run=True)
    assert code == 0 and "24 GB of memory (needs 24 GB)" in out and "close other apps" not in out


@pytest.fixture
def umask022():
    old = os.umask(0o022)
    yield
    os.umask(old)


def test_folders_made_under_the_install_home_are_the_owners_alone(tmp_path, monkeypatch, umask022):
    from council import paths
    home = tmp_path / "chosen"
    home.mkdir(mode=0o755)
    monkeypatch.setenv("PERSONALITIES_HOME", str(home))
    chats = paths.make_dir(home / "runs" / "chats")
    assert home.stat().st_mode & 0o777 == 0o755
    assert (home / "runs").stat().st_mode & 0o777 == 0o700 and chats.stat().st_mode & 0o777 == 0o700
    other = paths.make_dir(tmp_path / "checkout" / "runs")
    assert other.stat().st_mode & 0o777 == 0o755


def test_the_default_home_is_tightened_even_if_it_was_made_looser(tmp_path, monkeypatch, umask022):
    from council import paths
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("PERSONALITIES_HOME", raising=False)
    (tmp_path / ".personalities" / "runs").mkdir(parents=True, mode=0o755)
    (tmp_path / ".personalities").chmod(0o755)
    paths.make_dir(tmp_path / ".personalities" / "runs" / "chats")
    for d in (".personalities", ".personalities/runs", ".personalities/runs/chats"):
        assert (tmp_path / d).stat().st_mode & 0o777 == 0o700


def test_a_review_and_a_chat_keep_the_installed_runs_private(tmp_path, monkeypatch, umask022):
    from council.chat.store import Chats

    from .test_like import serve as fake_review_server
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("PERSONALITIES_HOME", raising=False)
    fake_review_server(tmp_path, monkeypatch)
    runs = tmp_path / ".personalities" / "runs"
    monkeypatch.setattr(cli, "RUNS", runs)
    work = tmp_path / "plan.md"
    work.write_text("# Plan\n\nShip the tool on Friday.\n")
    assert cli.main(["review", str(work), "--about", "a build plan, for me", "--budget", "3000"]) == 0
    Chats(runs).new()
    for d in (tmp_path / ".personalities", runs, runs / "chats"):
        assert d.stat().st_mode & 0o777 == 0o700


def test_setup_makes_the_install_home_private(tmp_path, pins, umask022):
    _, _, handler = pins
    run(tmp_path / "home", handler)
    assert (tmp_path / "home").stat().st_mode & 0o777 == 0o700
    assert (tmp_path / "home" / "models").stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize("dry_run", [False, True])
def test_a_folder_with_someone_elses_files_is_refused_and_left_untouched(tmp_path, pins, umask022, dry_run):
    _, _, handler = pins
    home = tmp_path / "chosen"
    (home / "bin").mkdir(parents=True)
    precious = home / "bin" / "my-precious-script"
    precious.write_text("#!/bin/sh\n")
    home.chmod(0o755)
    code, out = run(home, handler, dry_run=dry_run)
    assert code == 1 and "already has files council setup didn't make" in out
    assert precious.read_text() == "#!/bin/sh\n" and home.stat().st_mode & 0o777 == 0o755
    assert sorted(p.name for p in home.rglob("*")) == ["bin", "my-precious-script"]


@pytest.mark.parametrize("manifest", ['{"installer": "council setup", "placing": true}',
                                      '{"installer": "council setup"}',
                                      '{"model": {"repo": "unsloth/Qwen3.5-9B-GGUF"}}'])
def test_a_folder_with_setups_manifest_is_repaired_by_hash(tmp_path, pins, manifest):
    _, asked, handler = pins
    home = tmp_path / "home"
    (home / "bin").mkdir(parents=True)
    (home / "bin" / "llama-server").write_text("half-placed")
    (home / "install.json").write_text(manifest)
    with pytest.raises(install.NotInstalled, match="Run council setup again"):
        install.locate(home)
    assert run(home, handler)[0] == 0 and sorted(asked) == sorted([install.SERVER.url, install.MODEL.url])
    assert install.locate(home) == (home / "bin" / "llama-server", home / "models" / install.MODEL_FILE)


def test_a_setup_killed_while_placing_leaves_a_folder_a_rerun_repairs_fetching_only_whats_off(tmp_path, pins):
    _, asked, handler = pins
    home = tmp_path / "home"
    run(home, handler)
    model_entry = json.loads((home / "install.json").read_text())["model"]
    # What a setup killed outright while replacing the server leaves: its marker, a half-placed bin, its stage.
    (home / "install.json").write_text(json.dumps({"model": model_entry, "placing": True}))
    (home / "bin" / "llama-server").write_text("half-placed")
    (home / ".setup-dead").mkdir()
    with pytest.raises(install.NotInstalled, match="didn't finish"):
        install.locate(home)
    asked.clear()
    assert run(home, handler)[0] == 0 and asked == [install.SERVER.url]
    assert not (home / ".setup-dead").exists() and "placing" not in (home / "install.json").read_text()



def test_a_home_with_only_the_chats_runs_can_be_installed_into(tmp_path, pins, umask022):
    _, _, handler = pins
    home = tmp_path / "home"
    (home / "runs" / "chats").mkdir(parents=True)
    assert run(home, handler)[0] == 0 and (home / "runs" / "chats").is_dir()


@pytest.mark.parametrize("earlier", [False, True])
def test_a_failure_after_pieces_are_placed_puts_everything_back(tmp_path, pins, monkeypatch, earlier):
    files, _, handler = pins
    home = tmp_path / "home"
    if earlier:
        run(home, handler)
        before = {p.relative_to(home): p.read_bytes() for p in home.rglob("*") if p.is_file()}
        newer = archive([("llama-b2/llama-server", b"#!/bin/sh\necho version: 2\n", 0o755)])
        files["https://gh.test/server.tar.gz"] = newer
        server = piece("server", "https://gh.test/server.tar.gz", newer)
        monkeypatch.setattr(install, "SERVER", server)
        monkeypatch.setattr(install, "PIECES", (server, install.MODEL))
        (home / "models" / install.MODEL_FILE).write_bytes(b"GGUF damaged")
        before[Path("models") / install.MODEL_FILE] = b"GGUF damaged"

    write = install._write_json

    def no_room(path, data):
        if "placing" in data:
            return write(path, data)
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(install, "_write_json", no_room)
    with pytest.raises(OSError):
        run(home, handler)
    if earlier:
        assert {p.relative_to(home): p.read_bytes() for p in home.rglob("*") if p.is_file()} == before
    else:
        assert not home.exists()


def test_an_installed_tool_records_no_commit_from_a_repository_around_it(monkeypatch, tmp_path):
    from council import provenance
    monkeypatch.setattr(provenance, "CHECKOUT", False)
    monkeypatch.setattr(provenance, "STAMP", tmp_path / "COMMIT")
    monkeypatch.setattr(provenance.subprocess, "run", lambda *a, **k: pytest.fail("asked git"))
    assert provenance.code_record() == {"commit": None, "dirty": None}


def test_a_folder_made_by_another_process_in_between_is_fine(tmp_path, monkeypatch):
    from council import paths
    home = tmp_path / "home"
    (home / "runs").mkdir(parents=True)
    real = Path.exists
    monkeypatch.setattr(Path, "exists", lambda self, **k: False if self == home / "runs" else real(self, **k))
    assert paths.make_dir(home / "runs", top=home) == home / "runs"


@pytest.mark.parametrize("manifest", ['{"tool": "something-else"}', "not json", "{}", "[1]"])
def test_an_install_json_setup_didnt_write_leaves_the_folder_someone_elses(tmp_path, pins, manifest):
    _, asked, handler = pins
    home = tmp_path / "chosen"
    (home / "bin").mkdir(parents=True)
    (home / "bin" / "precious").write_text("mine")
    (home / "install.json").write_text(manifest)
    code, out = run(home, handler)
    assert code == 1 and "already has files council setup didn't make" in out and asked == []
    assert (home / "bin" / "precious").read_text() == "mine" and (home / "install.json").read_text() == manifest
    with pytest.raises(install.NotInstalled, match="install.json council setup didn't write"):
        install.locate(home)


def test_every_manifest_setup_writes_names_it(tmp_path, pins, monkeypatch):
    _, _, handler = pins
    written = []
    write = install._write_json
    monkeypatch.setattr(install, "_write_json", lambda path, data: written.append(data) or write(path, data))
    run(tmp_path / "home", handler)
    assert [d.get("placing", False) for d in written] == [True, False]
    assert all(d["installer"] == "council setup" for d in written)
