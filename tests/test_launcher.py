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
    (home / "install.json").write_text(json.dumps({"installer": "council setup",
                                                   "server": {"binary": "bin/llama-server"},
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
    monkeypatch.setattr(lifecycle, "llama_listening", lambda port, host: True)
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


def listener(family, host):
    import socket
    s = socket.socket(family, socket.SOCK_STREAM)
    s.bind((host, 0))
    s.listen()
    return s


@pytest.mark.parametrize("host", ["127.0.0.1", "::1", "0.0.0.0"])
def test_the_launcher_refuses_a_port_another_program_holds_before_making_a_key(tmp_path, host):
    import socket
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    try:
        squatter = listener(family, host)
    except OSError:
        pytest.skip(f"no {host} here")
    with squatter:
        port = squatter.getsockname()[1]
        home, _, _ = fake_install(tmp_path, f"#!/bin/sh\ntouch {tmp_path}/ran\n")
        r = launch(["--port", str(port)], {"PERSONALITIES_HOME": str(home), "XDG_STATE_HOME": str(tmp_path / "state")})
    assert r.returncode == 1 and f"port {port} is in use" in r.stderr
    assert not (tmp_path / "ran").exists() and not (tmp_path / "state").exists()


SQUAT = '''
import http.server, socket, sys
port, log, host = int(sys.argv[1]), sys.argv[2], sys.argv[3]
class S(http.server.HTTPServer):
    address_family = socket.AF_INET6 if ":" in host else socket.AF_INET
statuses = [int(x) for x in sys.argv[4].split(",")]
class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        with open(log, "a") as f:
            f.write("%s %s\\n" % (self.path, self.headers.get("Authorization")))
        status = statuses.pop(0) if len(statuses) > 1 else statuses[0]
        self.send_response(status)
        self.end_headers()
        self.wfile.write(b'{"model_path": "x"}')
    def log_message(self, *a):
        pass
S((host, port), H).serve_forever()
'''


def squat(tmp_path, port, host="127.0.0.1", status=200):
    """A program on the port that answers like a llama-server and logs what each request carried."""
    (tmp_path / "squat.py").write_text(SQUAT)
    log = tmp_path / f"asked-{host}"
    p = subprocess.Popen([sys.executable, str(tmp_path / "squat.py"), str(port), str(log), host, str(status)])
    for _ in range(100):
        if llm_pids(port, p.pid):
            break
        import time
        time.sleep(0.05)
    return p, log


def llm_pids(port, pid):
    from council import llm
    return pid in llm.listening_pids(port)


def test_a_started_server_gets_the_key_only_once_its_own_child_is_listening(tmp_path, monkeypatch):
    import tempfile
    from council import llm
    monkeypatch.setattr(llm, "STATE_DIR", tmp_path)
    port = free_port()
    llm.api_key_file(port).write_text("secret-key\n")
    squatter, log = squat(tmp_path, port)
    try:
        async def go():
            srv = ModelServer(f"http://127.0.0.1:{port}", ["unused"], health_timeout_s=0.6, poll_s=0.05)
            srv._proc = await asyncio.create_subprocess_exec(sys.executable, "-c", "import time; time.sleep(30)")
            srv._err = tempfile.TemporaryFile()
            srv.started_by_us = True
            assert await srv.ready() is False
            with pytest.raises(NotLoading, match="didn't become ready"):
                await srv.ensure()
            assert srv._proc.returncode is not None
        asyncio.run(go())
        assert not log.exists()
    finally:
        squatter.kill()
        squatter.wait()


def test_a_port_that_accepts_but_never_answers_is_taken_not_free(tmp_path):
    import socket
    with listener(socket.AF_INET, "127.0.0.1") as s:
        async def go():
            srv = ModelServer(f"http://127.0.0.1:{s.getsockname()[1]}", ["/nonexistent"],
                              room=lambda *a: pytest.fail("asked room"))
            with pytest.raises(NotLoading, match="in use by another program"):
                await srv.ensure()
            assert srv._proc is None
        asyncio.run(go())


def test_localhost_means_127_0_0_1_so_a_program_on_ipv6_loopback_gets_nothing(tmp_path, make):
    import socket
    srv = make()
    port = srv._port
    try:
        socket.socket(socket.AF_INET6).close()
    except OSError:
        pytest.skip("no IPv6 here")
    squatter, log = squat(tmp_path, port, "::1")
    try:
        local = ModelServer(f"http://localhost:{port}", srv.serve_cmd, poll_s=0.05, room=lambda *a: None)
        assert local.url == f"http://127.0.0.1:{port}"

        async def go():
            await local.ensure()
            assert local.started_by_us and await local.ready()
            await local.close()
        asyncio.run(go())
        assert not log.exists()
    finally:
        squatter.kill()
        squatter.wait()


def test_health_is_asked_without_the_key(tmp_path, monkeypatch):
    from council import llm
    monkeypatch.setattr(llm, "STATE_DIR", tmp_path)
    port = free_port()
    llm.api_key_file(port).write_text("secret-key\n")
    squatter, log = squat(tmp_path, port)
    try:
        assert asyncio.run(ModelServer(f"http://127.0.0.1:{port}").ready()) is True
        assert log.read_text() == "/health None\n"
    finally:
        squatter.kill()
        squatter.wait()


def test_a_review_on_localhost_talks_to_127_0_0_1(tmp_path, monkeypatch):
    from council.llm import Server

    from .conftest import AnsweringModel
    from .fake_server import FakeServer
    seen, fake = [], FakeServer(slots=4)
    (tmp_path / "runs").mkdir()
    monkeypatch.setattr(cli, "RUNS", tmp_path / "runs")
    monkeypatch.setattr(cli, "Server", lambda url: seen.append(url) or Server(url, transport=fake.transport()))
    monkeypatch.setattr(cli, "ModelServer", lambda url: seen.append(url) or AnsweringModel(url))
    assert review(tmp_path, "http://localhost:8080") == 0
    assert seen == ["http://127.0.0.1:8080", "http://127.0.0.1:8080"]


def test_only_a_listener_that_is_llama_server_counts_as_one(monkeypatch):
    from types import SimpleNamespace
    from council import llm
    names = {11: "/Users/x/.personalities/bin/llama-server", 12: "/opt/homebrew/bin/llama-server",
             13: "/usr/bin/python3", 14: "/usr/bin/python3"}
    monkeypatch.setattr(lifecycle.subprocess, "run", lambda cmd, **k: SimpleNamespace(
        stdout="".join(names[int(p)] + "\n" for p in cmd[-1].split(","))))
    monkeypatch.setattr(lifecycle, "exact_taken", lambda port, host: False)

    def heard(*socks):
        monkeypatch.setattr(llm, "listeners", lambda port: set(socks))
        return lifecycle.llama_listening(8080, "127.0.0.1")
    assert heard((11, "IPv4", "127.0.0.1"))
    assert heard((11, "IPv4", "127.0.0.1"), (12, "IPv4", "*"))
    assert heard((12, "IPv4", "*"))
    # IPv6 listeners can't be shown to take a connection to 127.0.0.1, so they neither count nor vouch.
    assert heard((11, "IPv4", "127.0.0.1"), (13, "IPv6", "::1"), (14, "IPv6", "*"))
    assert not heard((12, "IPv6", "*"))
    assert not heard((11, "IPv4", "127.0.0.1"), (13, "IPv4", "*"))
    assert not heard((13, "IPv4", "127.0.0.1"))
    assert not heard((13, "IPv6", "::1"))
    assert not heard()


def test_a_wildcard_server_isnt_vouched_for_when_something_unseen_holds_the_exact_address(monkeypatch):
    import socket
    from types import SimpleNamespace
    from council import llm
    monkeypatch.setattr(lifecycle.subprocess, "run",
                        lambda cmd, **k: SimpleNamespace(stdout="/opt/homebrew/bin/llama-server\n"))
    with listener(socket.AF_INET, "127.0.0.1") as unseen:
        port = unseen.getsockname()[1]
        monkeypatch.setattr(llm, "listeners", lambda p: {(12, "IPv4", "*")})
        assert not lifecycle.llama_listening(port, "127.0.0.1")
    assert lifecycle.llama_listening(port, "127.0.0.1")


def test_listeners_reads_each_socket_with_its_family_and_a_wildcard_as_star():
    import socket
    from council import llm
    with listener(socket.AF_INET, "0.0.0.0") as s:
        assert llm.listeners(s.getsockname()[1]) == {(os.getpid(), "IPv4", "*")}
    with listener(socket.AF_INET, "127.0.0.1") as s:
        assert llm.listeners(s.getsockname()[1]) == {(os.getpid(), "IPv4", "127.0.0.1")}
    try:
        six = listener(socket.AF_INET6, "::")
    except OSError:
        return
    with six:
        assert llm.listeners(six.getsockname()[1]) == {(os.getpid(), "IPv6", "*")}


@pytest.mark.parametrize("status", [200, 401])
def test_a_listener_that_isnt_llama_server_never_gets_the_key(tmp_path, monkeypatch, status):
    from council import llm
    monkeypatch.setattr(llm, "STATE_DIR", tmp_path)
    port = free_port()
    llm.api_key_file(port).write_text("secret-key\n")
    squatter, log = squat(tmp_path, port, status=status)
    try:
        async def go():
            srv = ModelServer(f"http://127.0.0.1:{port}", ["/nonexistent"], room=lambda *a: pytest.fail("asked room"))
            assert await srv.ready() is (status == 200)
            with pytest.raises(NotLoading, match="in use by another program"):
                await srv.ensure()
        asyncio.run(go())
        assert "secret-key" not in log.read_text() and "/props" not in log.read_text()
    finally:
        squatter.kill()
        squatter.wait()


@pytest.mark.parametrize("frees_up", [False, True])
def test_a_review_leaves_a_server_it_started_running_while_another_run_uses_it(tmp_path, monkeypatch, make,
                                                                             frees_up):
    import threading
    srv = make()
    monkeypatch.setattr(cli, "ModelServer", lambda url: srv)
    monkeypatch.setattr(cli, "HAND_BACK_WAIT_S", 1.0)
    monkeypatch.setattr(cli, "HAND_BACK_POLL_S", 0.05)
    fake_review_server(tmp_path, monkeypatch)
    lines = []
    monkeypatch.setattr(cli.Progress, "say", lambda self, text: lines.append(text))
    slots = tmp_path / "fake_serve.py.slots"
    slots.write_text('[{"id": 0, "is_processing": true}]')
    if frees_up:
        timer = threading.Timer(0.3, lambda: slots.write_text('[{"id": 0, "is_processing": false}]'))
        timer.start()
    assert review(tmp_path, srv.url) == 0
    [pid] = started(tmp_path)
    if frees_up:
        assert not alive(pid) and "model     stopped" in lines
    else:
        assert alive(pid) and f"model     left running (pid {pid}) because another run is using it; " \
            f"stop it with kill {pid} when that run is done" in lines
        os.kill(pid, 9)


@pytest.mark.parametrize("is_llama", [False, True])
def test_a_server_another_program_was_loading_is_used_only_once_it_is_a_llama_server(tmp_path, monkeypatch,
                                                                                    is_llama):
    from council import llm
    monkeypatch.setattr(llm, "STATE_DIR", tmp_path)
    monkeypatch.setattr(lifecycle, "llama_listening", lambda port, host: is_llama)
    port = free_port()
    llm.api_key_file(port).write_text("secret-key\n")
    squatter, log = squat(tmp_path, port, status="503,503,200")
    try:
        async def go():
            srv = ModelServer(f"http://127.0.0.1:{port}", ["/nonexistent"], poll_s=0.05,
                              room=lambda *a: pytest.fail("asked room"))
            if is_llama:
                await srv.ensure()
            else:
                with pytest.raises(NotLoading, match="in use by another program"):
                    await srv.ensure()
            assert srv._proc is None and not srv.started_by_us
        asyncio.run(go())
        asked = log.read_text()
        assert ("secret-key" in asked) is is_llama and ("/props" in asked) is is_llama
    finally:
        squatter.kill()
        squatter.wait()


@pytest.mark.parametrize("case", ["child exited", "not llama-server"])
def test_busy_sends_nothing_to_a_listener_it_cant_vouch_for(tmp_path, monkeypatch, case):
    from council import llm
    monkeypatch.setattr(llm, "STATE_DIR", tmp_path)
    monkeypatch.setattr(lifecycle, "llama_listening", lambda port, host: False)
    port = free_port()
    llm.api_key_file(port).write_text("secret-key\n")
    squatter, log = squat(tmp_path, port)
    try:
        async def go():
            srv = ModelServer(f"http://127.0.0.1:{port}", ["/nonexistent"])
            if case == "child exited":
                srv._proc = await asyncio.create_subprocess_exec(sys.executable, "-c", "pass")
                await srv._proc.wait()
                srv.started_by_us = True
            assert await srv.busy() is False
            if case == "child exited":
                await cli.hand_back(srv, lambda line: None)
                assert not srv.started_by_us
        asyncio.run(go())
        assert not log.exists()
    finally:
        squatter.kill()
        squatter.wait()
