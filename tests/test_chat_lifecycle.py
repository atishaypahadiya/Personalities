import asyncio
import os
import socket
import sys
import textwrap

import httpx
import pytest

from council.chat.lifecycle import ModelServer, NotLoading

FAKE = textwrap.dedent('''
    import http.server, os, sys
    a = sys.argv[1:]
    port = int(a[a.index("--port") + 1])
    if "--dry-run" in a:
        print("llama-server -m /m/x.gguf --alias x --host 127.0.0.1 --port %d -np 3 -kvu --kv-unified-per-slot 1000" % port)
        sys.exit(0)
    mode = open(__file__ + ".mode").read().strip()
    with open(__file__ + ".pids", "a") as f:
        f.write("%d\\n" % os.getpid())
    if mode == "die":
        print("loading", file=sys.stderr)
        print("error: model file is corrupt", file=sys.stderr)
        sys.exit(3)
    class H(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            if self.path == "/slots" and os.path.exists(__file__ + ".slots"):
                code, body = 200, open(__file__ + ".slots", "rb").read()
            elif self.path == "/props":
                code = 404 if mode == "foreign200" else 200
                body = b"<html>" if mode == "foreign200" else b'{"model_path": "x"}'
            else:
                code = {"never": 503, "foreign404": 404}.get(mode, 200)
                body = b"{}"
            self.send_response(code)
            self.end_headers()
            self.wfile.write(body)
        def log_message(self, *a):
            pass
    http.server.HTTPServer(("127.0.0.1", port), H).serve_forever()
''')


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except OSError:
        return False
    return True


class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t


@pytest.fixture
def make(tmp_path):
    made = []

    def build(mode="ok", room=lambda *a, **k: None, **kw):
        script = tmp_path / "fake_serve.py"
        script.write_text(FAKE)
        (tmp_path / "fake_serve.py.mode").write_text(mode)
        port = free_port()
        kw.setdefault("poll_s", 0.05)
        srv = ModelServer(f"http://127.0.0.1:{port}", [sys.executable, str(script)], room=room, **kw)
        made.append(srv)
        return srv

    yield build
    for s in made:
        if s._proc and s._proc.returncode is None:
            s._proc.kill()


def test_ensure_starts_once_and_is_idempotent(make):
    async def go():
        srv = make()
        await srv.ensure()
        pid = srv._proc.pid
        await srv.ensure()
        assert srv.started_by_us and srv._proc.pid == pid and alive(pid)
        await srv.close()
        assert not alive(pid)
    asyncio.run(go())


def test_concurrent_ensure_starts_one_server(make, tmp_path):
    async def go():
        srv = make()
        await asyncio.gather(srv.ensure(), srv.ensure(), srv.ensure())
        pid = srv._proc.pid
        await srv.close()
        pids = (tmp_path / "fake_serve.py.pids").read_text().split()
        assert pids == [str(pid)] and not alive(pid)
    asyncio.run(go())


def test_room_sentence_blocks_start(make):
    seen = []

    def room(model, slots, ctx):
        seen.append((str(model), slots, ctx))
        return "needs 12.0 GB, 5.0 GB free"

    async def go():
        srv = make(room=room)
        with pytest.raises(NotLoading, match="needs 12.0 GB, 5.0 GB free"):
            await srv.ensure()
        assert srv._proc is None and not srv.started_by_us
    asyncio.run(go())
    assert seen == [("/m/x.gguf", 3, 1000)]


def test_already_listening_server_is_used_and_never_stopped(make, monkeypatch):
    from council.chat import lifecycle
    monkeypatch.setattr(lifecycle, "llama_listening", lambda port, host: True)

    async def go():
        a = make()
        await a.ensure()
        b = ModelServer(a.url, a.serve_cmd, room=lambda *x, **k: pytest.fail("asked room"))
        await b.ensure()
        assert not b.started_by_us
        b.touch()
        b._clock = lambda: 10**9
        assert await b.stop_if_idle() is False
        await b.close()
        assert alive(a._proc.pid)
        await a.close()
    asyncio.run(go())


def test_idle_stop_after_idle_s(make):
    async def go():
        clock = Clock()
        srv = make(idle_s=600, clock=clock)
        await srv.ensure()
        pid = srv._proc.pid
        clock.t = 599
        assert await srv.stop_if_idle() is False and alive(pid)
        srv.touch()
        clock.t = 1198
        assert await srv.stop_if_idle() is False
        clock.t = 1200
        assert await srv.stop_if_idle() is True
        assert not alive(pid) and not srv.started_by_us
        assert await srv.stop_if_idle() is False
    asyncio.run(go())


def test_restarts_after_idle_stop(make):
    async def go():
        clock = Clock()
        srv = make(clock=clock)
        await srv.ensure()
        clock.t = 601
        assert await srv.stop_if_idle()
        await srv.ensure()
        assert srv.started_by_us
        await srv.close()
    asyncio.run(go())


def test_early_exit_reports_last_stderr_line(make):
    async def go():
        srv = make(mode="die")
        with pytest.raises(NotLoading) as e:
            await srv.ensure()
        assert str(e.value) == "The model server stopped while starting: error: model file is corrupt"
        assert not srv.started_by_us
    asyncio.run(go())


def test_never_healthy_times_out_and_leaves_no_process(make):
    async def go():
        srv = make(mode="never", health_timeout_s=0.5)
        with pytest.raises(NotLoading, match="didn't become ready"):
            await srv.ensure()
        assert srv._proc.returncode is not None
        assert not srv.started_by_us
    asyncio.run(go())


def spawn_foreign(tmp_path, mode):
    import subprocess
    script = tmp_path / "foreign.py"
    script.write_text(FAKE)
    (tmp_path / "foreign.py.mode").write_text(mode)
    port = free_port()
    p = subprocess.Popen([sys.executable, str(script), "--port", str(port)])
    return p, port


def wait_listening(port):
    import time
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", port), 0.2).close()
            return
        except OSError:
            time.sleep(0.05)


@pytest.mark.parametrize("mode", ["foreign404", "foreign200"])
def test_other_program_on_the_port_is_not_used(make, tmp_path, mode):
    p, port = spawn_foreign(tmp_path, mode)
    try:
        wait_listening(port)

        async def go():
            srv = make()
            srv.url = f"http://127.0.0.1:{port}"
            srv._port = port
            with pytest.raises(NotLoading) as e:
                await srv.ensure()
            assert str(e.value) == f"Port {port} is in use by another program, so the model isn't loading."
            assert srv._proc is None and not srv.started_by_us
        asyncio.run(go())
    finally:
        p.kill()
        p.wait()


def test_another_server_still_loading_is_waited_for_not_replaced(make, tmp_path):
    p, port = spawn_foreign(tmp_path, "never")
    try:
        wait_listening(port)

        async def go():
            srv = make(health_timeout_s=0.4)
            srv.url = f"http://127.0.0.1:{port}"
            srv._port = port
            with pytest.raises(NotLoading, match="didn't become ready"):
                await srv.ensure()
            assert srv._proc is None and not srv.started_by_us
        asyncio.run(go())
        assert p.poll() is None
    finally:
        p.kill()
        p.wait()


def test_default_serve_command_is_the_python_launcher():
    srv = ModelServer("http://127.0.0.1:1")
    assert srv.serve_cmd[:3] == [sys.executable, "-I", "-c"] and "council.serve" in srv.serve_cmd[3]


def test_unlaunchable_command_says_so():
    async def go():
        srv = ModelServer("http://127.0.0.1:%d" % free_port(), ["/nonexistent/serve.sh"], room=lambda *a: None)
        with pytest.raises(NotLoading, match=r"The model server couldn't be started: .+\."):
            await srv.ensure()
    asyncio.run(go())


def test_port_goes_before_double_dash():
    srv = ModelServer("http://127.0.0.1:9", ["serve", "--slots", "2", "--", "--temp", "1"])
    assert srv._with("--port", "9") == ["serve", "--slots", "2", "--port", "9", "--", "--temp", "1"]


def test_a_cancelled_stop_does_not_forget_the_child(make):
    async def go():
        srv = make()
        await srv.ensure()
        t = asyncio.create_task(srv._terminate())
        await asyncio.sleep(0)
        t.cancel()
        with pytest.raises(asyncio.CancelledError):
            await t
        assert srv.started_by_us
        await srv.close()
        assert not srv.started_by_us
    asyncio.run(go())


def test_idle_stop_waits_for_users(make):
    async def go():
        clock = Clock()
        srv = make(idle_s=600, clock=clock)
        await srv.ensure()
        pid = srv._proc.pid
        async with srv.using():
            clock.t = 5000
            assert await srv.stop_if_idle() is False and alive(pid)
        assert await srv.stop_if_idle() is False
        clock.t = 5600
        assert await srv.stop_if_idle() is True and not alive(pid)
    asyncio.run(go())


def test_idle_stop_skips_a_server_another_process_is_using(make, tmp_path):
    async def go():
        clock = Clock()
        srv = make(idle_s=600, clock=clock)
        await srv.ensure()
        pid = srv._proc.pid
        slots = tmp_path / "fake_serve.py.slots"
        slots.write_text('[{"id": 0, "is_processing": false}, {"id": 1, "is_processing": true}]')
        clock.t = 5000
        assert await srv.stop_if_idle() is False and alive(pid)
        slots.write_text('[{"id": 0, "is_processing": false}, {"id": 1, "is_processing": false}]')
        assert await srv.stop_if_idle() is True and not alive(pid)
    asyncio.run(go())


def test_idle_stop_goes_ahead_when_slots_cant_be_read(make, tmp_path):
    async def go():
        clock = Clock()
        srv = make(idle_s=600, clock=clock)
        await srv.ensure()
        pid = srv._proc.pid
        (tmp_path / "fake_serve.py.slots").write_text("not json")
        clock.t = 5000
        assert await srv.stop_if_idle() is True and not alive(pid)
    asyncio.run(go())


def test_the_chat_bounds_checkpoints_through_the_launcher(tmp_path, monkeypatch):
    from council.chat import memory

    from .test_launcher import fake_install
    monkeypatch.setenv("PERSONALITIES_HOME", str(fake_install(tmp_path)[0]))
    srv = ModelServer("http://127.0.0.1:18089")
    assert srv.serve_cmd[4:] == ["--", "--ctx-checkpoints", str(memory.CHECKPOINTS)]
    cmd = srv._with("--port", "18089")
    assert cmd.index("--port") < cmd.index("--") < cmd.index("--ctx-checkpoints")

    async def go():
        return await srv._plan()
    model, slots, ctx = asyncio.run(go())
    assert model.name.endswith(".gguf") and slots >= 1 and ctx >= 1


def test_serve_sh_passes_the_checkpoint_bound_to_llama_server():
    import shlex
    import subprocess

    from .test_launcher import SERVE_SH
    out = subprocess.run([SERVE_SH, "--port", "18089", "--dry-run", "--", "--ctx-checkpoints", "4"],
                         capture_output=True, text=True, check=True).stdout
    words = shlex.split(out)
    assert words[0] == "llama-server" and words[words.index("--ctx-checkpoints") + 1] == "4"
