import asyncio
import json
import os
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from council import cli, install, serve
from council.chat import lifecycle
from council.chat.lifecycle import ModelServer, NotLoading

from .test_chat_lifecycle import FAKE, alive, free_port, make, wait_listening  # noqa: F401 - make is a fixture
from .test_like import runs_in
from .test_like import serve as fake_review_server

SERVE_SH = str(Path(__file__).resolve().parents[1] / "scripts" / "serve.sh")


def fake_install(tmp_path, stub="#!/bin/sh\n"):
    """What `council setup` leaves, with a stand-in for llama-server."""
    home = tmp_path / "home"
    (home / "bin").mkdir(parents=True, exist_ok=True)
    (home / "models").mkdir(exist_ok=True)
    binary, model = home / "bin" / "llama-server", home / "models" / install.MODEL_FILE
    binary.write_text(stub)
    binary.chmod(0o755)
    model.write_bytes(b"")
    (home / "install.json").write_text(json.dumps({"server": {"binary": "bin/llama-server"},
                                                   "model": {"path": f"models/{install.MODEL_FILE}"}}))
    return home, binary, model


def nothing_installed(tmp_path) -> dict:
    (tmp_path / "emptybin").mkdir(exist_ok=True)
    return {"PERSONALITIES_HOME": str(tmp_path / "none"), "HOME": str(tmp_path), "PATH": str(tmp_path / "emptybin")}


def launch(args, env):
    return subprocess.run(serve.launcher(*args), capture_output=True, text=True, env={**os.environ, **env},
                          timeout=60)


def test_the_launcher_runs_the_command_serve_sh_runs(tmp_path):
    home, binary, model = fake_install(tmp_path)
    env = {"PERSONALITIES_HOME": str(home), "XDG_STATE_HOME": str(tmp_path / "state")}
    py = launch(["--port", "18090", "--dry-run", "--", "--ctx-checkpoints", "4"], env)
    sh = subprocess.run(["bash", SERVE_SH, "--model", str(model), "--port", "18090", "--dry-run", "--",
                         "--ctx-checkpoints", "4"], capture_output=True, text=True, env={**os.environ, **env})
    assert py.returncode == 0 and sh.returncode == 0, py.stderr + sh.stderr
    ours, theirs = shlex.split(py.stdout), shlex.split(sh.stdout)
    assert ours[0] == str(binary) and theirs[0] == "llama-server"
    assert ours[1:] == theirs[1:]


def test_a_launch_is_private_records_its_own_pid_and_ignores_the_environment(tmp_path):
    stub = (f'#!/bin/sh\necho $$ > {tmp_path}/pid\nprintf "%s\\n" "$@" > {tmp_path}/argv\n'
            f'echo "${{LLAMA_API_KEY:-unset}} ${{LLAMA_ARG_HOST:-unset}} $(umask)" > {tmp_path}/env\n')
    home, _, _ = fake_install(tmp_path, stub)
    state = tmp_path / "state" / "personalities"
    r = launch(["--port", "18431"], {"PERSONALITIES_HOME": str(home), "XDG_STATE_HOME": str(tmp_path / "state"),
                                     "LLAMA_API_KEY": "stray", "LLAMA_ARG_HOST": "0.0.0.0"})
    assert r.returncode == 0, r.stderr
    key = (state / "server-18431.key").read_text().strip()
    record = json.loads((state / "server-18431.json").read_text())
    argv = (tmp_path / "argv").read_text()
    assert len(key) == 64 and (state / "server-18431.key").stat().st_mode & 0o777 == 0o600
    assert key not in argv and key not in json.dumps(record)
    assert record["pid"] == int((tmp_path / "pid").read_text())
    assert record["argv"][0] == str(home / "bin" / "llama-server")
    assert "--host\n127.0.0.1\n" in argv and f"--api-key-file\n{state / 'server-18431.key'}\n" in argv
    assert (tmp_path / "env").read_text().split() == ["unset", "unset", "0077"]
    assert state.stat().st_mode & 0o777 == 0o700 and (state / "slots-18431").stat().st_mode & 0o777 == 0o700


@pytest.mark.parametrize("extra", [["--host", "0.0.0.0"], ["--host=0.0.0.0"], ["--rpc", "10.0.0.2:50052"],
                                   ["--api-key", "k"]])
def test_the_launcher_refuses_settings_that_widen_the_server(tmp_path, extra):
    home, _, _ = fake_install(tmp_path)
    r = launch(["--port", "18091", "--dry-run", "--", *extra], {"PERSONALITIES_HOME": str(home)})
    assert r.returncode == 2 and "isn't allowed" in r.stderr


def test_without_an_install_the_launcher_and_the_chat_say_to_run_setup(tmp_path, monkeypatch):
    r = launch(["--port", "18092", "--dry-run"], nothing_installed(tmp_path))
    assert r.returncode == serve.NOT_INSTALLED and "run council setup" in r.stderr
    for k, v in nothing_installed(tmp_path).items():
        monkeypatch.setenv(k, v)

    async def go():
        srv = ModelServer(f"http://127.0.0.1:{free_port()}", room=lambda *a: pytest.fail("asked room"))
        with pytest.raises(NotLoading) as e:
            await srv.ensure()
        assert str(e.value) == "The model isn't installed yet: run council setup, then try again."
        assert srv._proc is None
    asyncio.run(go())


WORK = "# Plan\n\nShip the tool on Friday.\n"


def review(tmp_path, url):
    work = tmp_path / "plan.md"
    work.write_text(WORK)
    return cli.main(["review", str(work), "--about", "a build plan, for me", "--budget", "3000", "--server", url])


def started(tmp_path) -> list[int]:
    f = tmp_path / "fake_serve.py.pids"
    return [int(x) for x in f.read_text().split()] if f.exists() else []


def test_a_review_starts_the_model_when_none_answers_and_stops_it_after(tmp_path, monkeypatch, make):
    srv = make()
    monkeypatch.setattr(cli, "ModelServer", lambda url: srv)
    _, runs = fake_review_server(tmp_path, monkeypatch)
    lines = []
    monkeypatch.setattr(cli.Progress, "say", lambda self, text: lines.append(text))
    assert review(tmp_path, srv.url) == 0
    [pid] = started(tmp_path)
    assert not alive(pid) and not srv.started_by_us and runs_in(runs)
    assert lines[0].startswith("model     loading") and lines[-1].startswith("done")
    assert lines.index("model     stopped") == len(lines) - 2


def test_a_review_uses_a_running_model_and_leaves_it_running(tmp_path, monkeypatch, make):
    srv = make()
    (tmp_path / "running.py").write_text(FAKE)
    (tmp_path / "running.py.mode").write_text("ok")
    port = free_port()
    p = subprocess.Popen([sys.executable, str(tmp_path / "running.py"), "--port", str(port)])
    try:
        wait_listening(port)
        used = ModelServer(f"http://127.0.0.1:{port}", srv.serve_cmd, room=lambda *a: pytest.fail("asked room"))
        monkeypatch.setattr(cli, "ModelServer", lambda url: used)
        fake_review_server(tmp_path, monkeypatch)
        assert review(tmp_path, used.url) == 0
        assert p.poll() is None and started(tmp_path) == []
    finally:
        p.kill()
        p.wait()


@pytest.mark.parametrize("stop, code", [(cli.ServerError("lost the llama-server"), 1), (KeyboardInterrupt(), 130)])
def test_a_review_that_fails_or_is_interrupted_still_stops_the_model_it_started(tmp_path, monkeypatch, make,
                                                                                stop, code):
    srv = make()
    monkeypatch.setattr(cli, "ModelServer", lambda url: srv)

    class Broken:
        def __init__(self, url):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            pass

        async def connect(self):
            raise stop
    monkeypatch.setattr(cli, "Server", Broken)
    assert review(tmp_path, srv.url) == code
    [pid] = started(tmp_path)
    assert not alive(pid) and not srv.started_by_us


def test_a_review_without_an_install_says_to_run_setup(tmp_path, monkeypatch, capsys):
    for k, v in nothing_installed(tmp_path).items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(cli, "ModelServer", lifecycle.ModelServer)
    fake_review_server(tmp_path, monkeypatch)
    assert review(tmp_path, f"http://127.0.0.1:{free_port()}") == 1
    out, err = capsys.readouterr()
    assert "error: The model isn't installed yet: run council setup, then try again." in err
    assert "--resume" not in err and "loading" not in out + err


def test_a_review_on_another_machine_leaves_its_server_alone(tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "ModelServer", lambda url: pytest.fail("managed a remote server"))
    fake_review_server(tmp_path, monkeypatch)
    assert review(tmp_path, "http://gpu-box.example:8080") == 0
