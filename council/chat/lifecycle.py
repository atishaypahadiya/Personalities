"""Starts llama-server when the chat or a review needs it and stops it when done or idle, if it started it."""
from __future__ import annotations

import asyncio
import contextlib
import shlex
import socket
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from urllib.parse import urlparse

import httpx

from council import llm, serve
from council.chat import memory

HEALTH_TIMEOUT_S = 180
STOP_GRACE_S = 5
# A cautious guess for the page's "loading" line until this session has timed a load of its own.
LOAD_S = 60
# Something accepted the connection but gave no answer in time: the port is taken, not free.
NO_ANSWER = -1


class NotLoading(Exception):
    pass


def llama_listening(port: int, host: str) -> bool:
    """Whether everything that could take a connection to host:port is a llama-server program, so it may be
    sent the key."""
    # A server started with --allow-network listens on the wildcard of host's family, which reaches host too.
    # A listener of the other family is left out: an IPv6 wildcard takes IPv4 connections only when dual-stack,
    # which lsof doesn't show, so it never vouches for a server on its own.
    family = "IPv6" if ":" in host else "IPv4"
    wild = ("*", "::") if family == "IPv6" else ("*", "0.0.0.0")
    socks = {(pid, addr) for pid, fam, addr in llm.listeners(port) if fam == family and (addr == host or addr in wild)}
    pids = {pid for pid, _ in socks}
    if not pids:
        return False
    # lsof can't see other users' sockets: with only a wildcard in view, something unseen may hold host:port
    # itself and would take the connection, which a bind on that exact address reveals.
    if all(addr in wild for _, addr in socks) and exact_taken(port, host):
        return False
    try:
        out = subprocess.run(["/bin/ps", "-o", "comm=", "-p", ",".join(map(str, pids))], capture_output=True,
                             text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    names = [Path(x.strip()).name for x in out.splitlines() if x.strip()]
    return len(names) == len(pids) and all(n == "llama-server" for n in names)


def exact_taken(port: int, host: str) -> bool:
    """Whether some socket holds host:port exactly; SO_REUSEADDR lets the bind pass over a wildcard only."""
    try:
        s = socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM)
    except OSError:
        return True
    with s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
        except OSError:
            return True
    return False


class ModelServer:
    def __init__(self, url: str, serve_cmd: list[str] | None = None, idle_s: int = 600, *,
                 room: Callable[[Path, int, int], str | None] = memory.room,
                 clock: Callable[[], float] = time.monotonic,
                 health_timeout_s: float = HEALTH_TIMEOUT_S, poll_s: float = 0.5):
        self.url = llm.loopback(url.rstrip("/"))
        self.serve_cmd = serve_cmd or serve.launcher("--", "--ctx-checkpoints", str(memory.CHECKPOINTS))
        self.idle_s = idle_s
        self.started_by_us = False
        self._room = room
        self._clock = clock
        self._health_timeout_s = health_timeout_s
        self._poll_s = poll_s
        self._port = urlparse(self.url).port or 80
        self._proc: asyncio.subprocess.Process | None = None
        self._err = None
        self._last_use = clock()
        self._lock = asyncio.Lock()
        self._users = 0
        self.load_s = LOAD_S
        # Called once the memory check has passed and the server is about to start.
        self.on_start: Callable[[], None] | None = None

    def touch(self) -> None:
        self._last_use = self._clock()

    @contextlib.asynccontextmanager
    async def using(self):
        """Holds off the idle stop while a run is using the server."""
        self._users += 1
        self.touch()
        try:
            yield
        finally:
            self._users -= 1
            self.touch()

    def _with(self, *extra: str) -> list[str]:
        # The launcher passes everything after -- to llama-server, so --port must come before it.
        cmd = list(self.serve_cmd)
        at = cmd.index("--") if "--" in cmd else len(cmd)
        return [*cmd[:at], *extra, *cmd[at:]]

    async def _is_llama(self) -> bool:
        # The key goes to /props only once the listener is known to be a llama-server, not any program.
        if not await asyncio.to_thread(llama_listening, self._port, urlparse(self.url).hostname):
            return False
        try:
            async with httpx.AsyncClient(timeout=2) as c:
                r = await c.get(f"{self.url}/props", headers=llm.auth_headers(self.url))
            return "model_path" in r.json()
        except (httpx.HTTPError, ValueError, TypeError):
            return False

    def _in_use(self) -> NotLoading:
        return NotLoading(f"Port {self._port} is in use by another program, so the model isn't loading.")

    async def _health(self) -> int | None:
        """The /health status; None only when nothing accepts a connection on the port."""
        try:
            # Without the key: llama-server answers /health to anyone, and the key isn't for whoever listens.
            async with httpx.AsyncClient(timeout=2) as c:
                return (await c.get(f"{self.url}/health")).status_code
        except httpx.ConnectError:
            return None
        except httpx.HTTPError:
            return NO_ANSWER

    async def ready(self) -> bool:
        """Whether a model is answering now, so a call needs no load first."""
        if self._running_ours and not await self._ours_listening():
            return False
        return self._up(await self._health(), self._running_ours)

    @staticmethod
    def _up(status: int | None, ours: bool) -> bool:
        # A build that guards /health with the key answers 401 when up; that counts only for the server this
        # started, which is known to be the listener.
        return status == 200 or (ours and status == 401)

    @property
    def _running_ours(self) -> bool:
        """Whether this started a server that is still running, so only it may hold the port."""
        return self._proc is not None and self._proc.returncode is None and self.started_by_us

    async def _ours_listening(self) -> bool:
        """Whether the server this started, and nothing else, listens on the address the url names."""
        host = urlparse(self.url).hostname
        return await asyncio.to_thread(llm.listening_pids, self._port, host) == {self._proc.pid}

    async def _plan(self) -> tuple[Path, int, int]:
        cmd = self._with("--port", str(self._port), "--dry-run")
        try:
            p = await asyncio.create_subprocess_exec(*cmd, stdout=asyncio.subprocess.PIPE,
                                                     stderr=asyncio.subprocess.PIPE)
        except OSError as e:
            raise self._unlaunchable(e) from None
        out, err = await p.communicate()
        if p.returncode == serve.NOT_INSTALLED and err.strip():
            raise NotLoading(err.decode().strip().splitlines()[-1])
        words = shlex.split(out.decode())
        try:
            return (Path(words[words.index("-m") + 1]), int(words[words.index("-np") + 1]),
                    int(words[words.index("--kv-unified-per-slot") + 1]))
        except (ValueError, IndexError):
            tail = (err.decode().strip().splitlines() or ["no command printed"])[-1]
            raise NotLoading(f"The model server's settings couldn't be read: {tail}") from None

    @staticmethod
    def _unlaunchable(e: OSError) -> NotLoading:
        return NotLoading(f"The model server couldn't be started: {e.strerror or e}.")

    def _last_error(self) -> str:
        self._err.seek(0)
        lines = self._err.read().decode(errors="replace").strip().splitlines()
        return lines[-1] if lines else "no message"

    async def ensure(self) -> None:
        async with self._lock:
            self.touch()
            if self._running_ours and not await self._ours_listening():
                await self._wait_ready()
                return
            status = await self._health()
            if self._running_ours and self._up(status, True):
                return
            if status == 200:
                if await self._is_llama():
                    return
                raise self._in_use()
            own = self._proc is not None and self._proc.returncode is None
            if status is not None and status != 503 and not (own and status == NO_ANSWER):
                raise self._in_use()
            t0 = self._clock_wall()
            started = status is None and (self._proc is None or self._proc.returncode is not None)
            if started:
                await self._start()
            await self._wait_ready()
            if started:
                self.load_s = round(self._clock_wall() - t0)

    async def _start(self) -> None:
        msg = self._room(*await self._plan())
        if msg:
            raise NotLoading(msg)
        if self.on_start:
            self.on_start()
        self._close_err()
        self._err = tempfile.TemporaryFile()
        try:
            self._proc = await asyncio.create_subprocess_exec(
                *self._with("--port", str(self._port)),
                stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL, stderr=self._err)
        except OSError as e:
            self._close_err()
            raise self._unlaunchable(e) from None
        self.started_by_us = True

    def _close_err(self) -> None:
        if self._err is not None:
            self._err.close()
            self._err = None

    async def _wait_ready(self) -> None:
        deadline = self._clock_wall() + self._health_timeout_s
        ours = self._proc is not None and self.started_by_us
        while self._clock_wall() < deadline:
            if ours and self._proc.returncode is not None:
                self.started_by_us = False
                msg = self._last_error()
                self._close_err()
                raise NotLoading(f"The model server stopped while starting: {msg}")
            # Only the server this started counts as ready: another program may have taken the port first.
            if ours and not await self._ours_listening():
                await asyncio.sleep(self._poll_s)
                continue
            if self._up(await self._health(), ours):
                # A server another program was loading is used, and sent the key, only once it is a llama-server.
                if not ours and not await self._is_llama():
                    raise self._in_use()
                self.touch()
                return
            await asyncio.sleep(self._poll_s)
        await self._terminate()
        raise NotLoading(f"The model server didn't become ready in {int(self._health_timeout_s)} seconds, "
                         "so it was stopped.")

    @staticmethod
    def _clock_wall() -> float:
        # The idle clock is injectable and may stand still; the start-up deadline must follow real time.
        return time.monotonic()

    async def _terminate(self) -> None:
        proc = self._proc
        if proc is not None and proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), STOP_GRACE_S)
            except asyncio.TimeoutError:
                proc.kill()
                await proc.wait()
        self.started_by_us = False
        self._close_err()

    async def busy(self) -> bool:
        """Whether a slot is working on a request this chat didn't send, as another council run's. Anything
        that can't be checked counts as idle, and the key goes only to a listener known to be the server."""
        if self.started_by_us and (self._proc is None or self._proc.returncode is not None):
            return False
        if self._running_ours:
            if not await self._ours_listening():
                return False
        elif not await asyncio.to_thread(llama_listening, self._port, urlparse(self.url).hostname):
            return False
        try:
            async with httpx.AsyncClient(timeout=5) as c:
                slots = (await c.get(f"{self.url}/slots", headers=llm.auth_headers(self.url))).json()
            return any(s.get("is_processing") for s in slots if isinstance(s, dict))
        # Unreadable slots fall back to the plain idle rule rather than keeping the model loaded forever.
        except (httpx.HTTPError, ValueError, TypeError, AttributeError):
            return False

    async def stop_if_idle(self) -> bool:
        async with self._lock:
            if not self.started_by_us or self._users or self._clock() - self._last_use < self.idle_s:
                return False
            if await self.busy():
                return False
            await self._terminate()
            return True

    async def close(self) -> None:
        async with self._lock:
            if self.started_by_us:
                await self._terminate()
