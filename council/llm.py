"""Client for one llama-server: settings, slots, prompt rendering, chat calls."""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import json
import os
import random
import subprocess
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

import httpx

STATE_DIR = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")) / "personalities"
# One fixed name, so a run killed before the delete leaves at most one file per port.
SLOT_FILE = "council-prefix.bin"


class ServerError(RuntimeError):
    pass


READ_TIMEOUT_S = 900
# A laptop waking up or a busy machine can take longer than a few seconds to accept a connection.
CONNECT_TIMEOUT_S = 15
# An outside hiccup (a dropped connection, a server restarting) retries instead of failing a whole
# run, for up to a minute from the first try: enough for llama-server to reload its model.
RETRY_BUDGET_S = 60
RETRY_TRIES = 10
RETRY_BASE_S, RETRY_CAP_S = 1.0, 20.0
# Write and pool waits are short too, so retrying them can't hang a run the way a read timeout would.
WRITE_TIMEOUT_S = POOL_TIMEOUT_S = 60
# A read timeout isn't here: after 15 minutes without an answer the server is usually swapping, and
# asking again would hide that for another 15.
# 501 (slot saving off) and the 4xx answers say the same thing however often they're asked.
RETRY_STATUS = {500, 502, 503, 504}
# The compute-matched rules: before each call, wait while swap activity over the last 30 s averaged above this.
PAGING_LIMIT_MB_S = 10.0
PAGING_WINDOW_S = 30
PAGE_KB = 16


def paging_rate(log: Path) -> tuple[float, float]:
    """(swap MB/s over the last 30 s, seconds since the memory log's last line), from scripts like memlog.sh."""
    size = log.stat().st_size
    start = max(0, size - 4096)
    with log.open("rb") as f:
        f.seek(start)
        lines = f.read().decode(errors="ignore").splitlines()
    # A tail read from mid-file starts mid-line.
    lines = lines[1:] if start > 0 else lines
    rows = []
    for line in lines:
        parts = line.split()
        kv = dict(p.split("=", 1) for p in parts[2:] if "=" in p)
        if len(parts) >= 2 and "swapins" in kv and "swapouts" in kv:
            try:
                t = datetime.strptime(f"{parts[0]} {parts[1]}", "%Y-%m-%d %H:%M:%S").timestamp()
                rows.append((t, int(kv["swapins"]) + int(kv["swapouts"])))
            except ValueError:
                continue
    if not rows:
        return float("inf"), float("inf")
    last = rows[-1]
    # Lines come a little over 10 s apart, so the baseline is the newest line at least 30 s back.
    older = [k for k, r in enumerate(rows) if r[0] <= last[0] - PAGING_WINDOW_S]
    window = rows[older[-1]:] if older else rows
    if len(window) < 2 or last[0] <= window[0][0]:
        # Too little log to tell (the logger has just started): the call waits for the next line.
        return float("inf"), time.time() - last[0]
    # A reboot resets the counters; a drop counts as nothing, not as negative paging.
    pages = sum(max(0, b[1] - a[1]) for a, b in zip(window, window[1:]))
    return pages * PAGE_KB / 1024 / (last[0] - window[0][0]), time.time() - last[0]
RETRYABLE = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, httpx.WriteError, httpx.WriteTimeout,
             httpx.ReadError, httpx.RemoteProtocolError,
             # Only raised by the same-server check, for a server still loading (503).
             httpx.HTTPStatusError)


def retry_delay(attempt: int) -> float:
    """Exponential backoff with equal jitter: parallel calls that failed together spread out, and each
    still waits at least half its step, so the tries reach across the whole budget."""
    step = min(RETRY_CAP_S, RETRY_BASE_S * 2 ** attempt)
    return step / 2 + random.uniform(0, step / 2)


class CallError(RuntimeError):
    """A call that didn't produce an answer. Always carries something readable:
    the HTTP status and server text, or the exception type and detail."""

    def __init__(self, message: str, *, status: int | None = None, kind: str | None = None,
                 attempts: list | None = None):
        super().__init__(message)
        self.status = status
        self.kind = kind
        # Failed attempts still generated tokens; the compute-matched test counts them.
        self.attempts = attempts

    def record(self) -> dict:
        return {"kind": self.kind or "CallError", "status": self.status, "message": str(self),
                **({"attempts": self.attempts} if self.attempts else {})}


def describe(e: BaseException) -> str:
    """Never an empty string: some httpx errors (ReadTimeout) have no message."""
    text = str(e).strip()
    return f"{type(e).__name__}: {text}" if text else f"{type(e).__name__} ({e!r})"


def launch_record_path(port: int) -> Path:
    return STATE_DIR / f"server-{port}.json"


def slot_file(port: int) -> Path:
    """Where serve.sh's --slot-save-path puts the saved prefix for a server on this port."""
    return STATE_DIR / f"slots-{port}" / SLOT_FILE


def api_key_file(port: int) -> Path:
    """Where serve.sh writes the key it gave the server on this port."""
    return STATE_DIR / f"server-{port}.key"


def auth_headers(url: str) -> dict[str, str]:
    """COUNCIL_API_KEY, else the key serve.sh made for a server on this machine."""
    key = os.environ.get("COUNCIL_API_KEY", "")
    u = urlparse(url)
    if not key and is_local(u.hostname):
        # Only a missing file means no key; any other read error should fail loudly, not as a 401.
        with contextlib.suppress(FileNotFoundError):
            key = api_key_file(u.port or 80).read_text().strip()
    return {"Authorization": f"Bearer {key}"} if key else {}


def is_local(host: str | None) -> bool:
    if host == "localhost":
        return True
    try:
        a = ipaddress.ip_address(host or "")
    except ValueError:
        return False
    return a.is_loopback or a.is_unspecified or bool(getattr(a, "ipv4_mapped", None) and a.ipv4_mapped.is_loopback)


def loopback(url: str) -> str:
    """The url with localhost spelled 127.0.0.1, the address the council's own servers listen on: localhost
    may resolve to ::1 first, where another program could be listening on the same port."""
    u = urlparse(url)
    if u.hostname != "localhost":
        return url
    return u._replace(netloc=f"127.0.0.1:{u.port}" if u.port else "127.0.0.1").geturl()


# By path when it's there: /usr/sbin isn't on every PATH a tool is started from.
LSOF = "/usr/sbin/lsof" if os.path.exists("/usr/sbin/lsof") else "lsof"


def listening_pids(port: int, host: str | None = None) -> set[int]:
    """Pids listening on the port, on any address or only on host."""
    try:
        out = subprocess.run(
            [LSOF, "-nP", f"-iTCP@{host}:{port}" if host else f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
            capture_output=True, text=True, timeout=5,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return set()
    return {int(x) for x in out.split()}


def listeners(port: int) -> set[tuple[int, str, str]]:
    """(pid, "IPv4" or "IPv6", address) for every socket listening on the port; a wildcard address is "*"."""
    try:
        out = subprocess.run([LSOF, "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-F", "pnt"],
                             capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.TimeoutExpired):
        return set()
    found, pid, family = set(), None, ""
    for line in out.splitlines():
        if line.startswith("p"):
            pid = int(line[1:])
        elif line.startswith("f"):
            family = ""
        elif line.startswith("t"):
            family = line[1:]
        elif line.startswith("n") and pid is not None:
            found.add((pid, family, line[1:].rsplit(":", 1)[0].strip("[]")))
    return found


def check_launch(record: dict | None, model_path: str | None, pids: set[int]) -> tuple[bool, str]:
    """Does the launch record describe the server that is actually running?"""
    if record is None:
        return False, "no launch record (server not started with scripts/serve.sh)"
    if record.get("pid") not in pids:
        return False, f"launch record pid {record.get('pid')} is not the process on the port"
    argv = record.get("argv", [])
    recorded_model = next((argv[i + 1] for i, a in enumerate(argv[:-1]) if a in ("-m", "--model")), None)
    if model_path and recorded_model and Path(recorded_model).expanduser() != Path(model_path):
        return False, f"launch record model {recorded_model} differs from served {model_path}"
    return True, "verified"


class Server:
    def __init__(self, url: str, transport: httpx.AsyncBaseTransport | None = None):
        self.url = url.rstrip("/")
        self.http = httpx.AsyncClient(
            base_url=self.url, transport=transport, auth=self._auth,
            timeout=httpx.Timeout(READ_TIMEOUT_S, connect=CONNECT_TIMEOUT_S, write=WRITE_TIMEOUT_S,
                                  pool=POOL_TIMEOUT_S),
        )
        self.settings: dict = {}
        self.retried = 0  # retries made by this client, all calls together
        self.retry_tries = RETRY_TRIES
        self.paging_log: Path | None = None
        self._free: asyncio.Queue[int] = asyncio.Queue()

    def _auth(self, request: httpx.Request) -> httpx.Request:
        # Read per request: serve.sh makes a new key at each launch, and a run may outlive a restart.
        request.headers.update(auth_headers(self.url))
        return request

    async def __aenter__(self) -> "Server":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.http.aclose()

    async def _get(self, path: str):
        try:
            r = await self.http.get(path)
        except httpx.ConnectError as e:
            raise ServerError(f"no llama-server at {self.url} (start it with scripts/serve.sh)") from e
        self._key_refused(r)
        r.raise_for_status()
        return r.json()

    async def _post(self, path: str, body: dict, retries: list | None = None):
        """retries, when given, gets one entry per retry made, for the caller to record."""
        began, tries = time.monotonic(), []
        for attempt in range(self.retry_tries):
            out_of_time = attempt == self.retry_tries - 1 or time.monotonic() - began >= RETRY_BUDGET_S
            t0 = time.monotonic()
            try:
                if tries:
                    await self._same_server()
                r = await self.http.post(path, json=body)
            except httpx.HTTPError as e:
                if out_of_time or not isinstance(e, RETRYABLE):
                    raise self._error(path, e, time.monotonic() - t0, tries) from e
                why = type(e).__name__
            else:
                if r.status_code not in RETRY_STATUS or out_of_time:
                    return self._answer(path, r, tries)
                why = f"HTTP {r.status_code}"
            tries.append(why)
            self.retried += 1
            if retries is not None:
                retries.append(why)
            await asyncio.sleep(min(retry_delay(attempt), max(0.0, RETRY_BUDGET_S - (time.monotonic() - began))))
        raise AssertionError("unreachable: the last try always returns or raises")

    async def _paging_gate(self) -> float:
        """Seconds waited for swap activity to fall to the limit; a stale memory log stops the call."""
        if self.paging_log is None:
            return 0.0
        waited = 0.0
        while True:
            rate, age = paging_rate(self.paging_log)
            if age > 60:
                raise ServerError(f"the memory log {self.paging_log} hasn't been written for {age:.0f} s; "
                                  "start the memory logger again")
            if rate <= PAGING_LIMIT_MB_S:
                return waited
            await asyncio.sleep(10)
            waited += 10

    async def _same_server(self) -> None:
        """Before resending after a failure: the server that answers must be the one the run started on,
        or a run would quietly finish on another model or slot layout. A server still loading answers
        503, which raises as a retryable status."""
        r = await self.http.get("/props")
        self._key_refused(r)
        if r.status_code in RETRY_STATUS:
            raise httpx.HTTPStatusError(f"HTTP {r.status_code}", request=r.request, response=r)
        props = r.json()
        if (self.settings and (props.get("model_path") != self.settings.get("model_path")
                               or int(props.get("total_slots", 0)) != self.settings.get("slots"))):
            raise ServerError(f"the llama-server at {self.url} changed while the run was going "
                              f"({props.get('model_path')}, {props.get('total_slots')} slots); start the run again")

    def _error(self, path: str, e: httpx.HTTPError, waited: float, tries: list) -> Exception:
        after = f" (after {len(tries) + 1} tries)" if tries else ""
        if isinstance(e, httpx.ConnectError):
            return ServerError(f"lost the llama-server at {self.url}{after}")
        if isinstance(e, httpx.TimeoutException):
            return CallError(
                f"{path}: no response after {waited:.0f}s ({type(e).__name__}){after}. "
                "The server may be out of memory and swapping; check its log for tokens/s near zero.",
                kind=type(e).__name__)
        if isinstance(e, httpx.HTTPStatusError):
            return CallError(f"{path} returned HTTP {e.response.status_code}{after}",
                             status=e.response.status_code, kind="HTTPStatus")
        return CallError(f"{path}: {describe(e)}{after}", kind=type(e).__name__)

    def _key_refused(self, r: httpx.Response) -> None:
        if r.status_code == 401:
            raise ServerError(f"{self.url} wants an API key: set COUNCIL_API_KEY, or start the server with "
                              "scripts/serve.sh on this machine")

    def _answer(self, path: str, r: httpx.Response, tries: list = ()):
        self._key_refused(r)
        if r.status_code >= 400:
            after = f" (after {len(tries) + 1} tries)" if tries else ""
            raise CallError(f"{path} returned HTTP {r.status_code}: {r.text[:300] or '(empty body)'}{after}",
                            status=r.status_code, kind="HTTPStatus")
        try:
            return r.json()
        except json.JSONDecodeError as e:
            raise CallError(f"{path} returned HTTP {r.status_code} with a body that isn't JSON: "
                            f"{r.text[:200]!r}", status=r.status_code, kind="BadBody") from e

    async def connect(self) -> dict:
        """Read what the server reports about itself, plus the launch record."""
        props = await self._get("/props")
        slots = await self._get("/slots")
        models = await self._get("/v1/models")
        meta = (models.get("data") or [{}])[0].get("meta", {})
        port = urlparse(self.url).port or 80
        host = urlparse(self.url).hostname

        record = None
        path = launch_record_path(port)
        if path.exists():
            try:
                record = json.loads(path.read_text())
            except json.JSONDecodeError:
                record = None
        if is_local(host):
            verified, note = check_launch(record, props.get("model_path"), listening_pids(port))
        else:
            verified, note = False, "remote server, launch flags can't be checked"

        n_slots = int(props["total_slots"])
        self.settings = {
            "url": self.url,
            "model": props.get("model_alias") or (models.get("data") or [{}])[0].get("id"),
            "model_path": props.get("model_path"),
            "quant": meta.get("ftype"),
            "params": meta.get("n_params"),
            "build": props.get("build_info"),
            "slots": n_slots,
            "ctx_per_slot": min(s["n_ctx"] for s in slots) if slots else None,
            "sampling_defaults": {
                k: props.get("default_generation_settings", {}).get("params", {}).get(k)
                for k in ("temperature", "top_k", "top_p", "min_p", "repeat_penalty")
            },
            "launch": record if verified else None,
            "launch_verified": verified,
            "launch_note": note,
        }
        self._free = asyncio.Queue()
        for i in range(n_slots):
            self._free.put_nowait(i)
        return self.settings

    async def render(self, messages: list[dict]) -> str:
        return (await self._post("/apply-template", {"messages": messages}))["prompt"]

    async def count(self, text: str) -> int:
        return len((await self._post("/tokenize", {"content": text}))["tokens"])

    async def _process(self, prefix: str, slot: int) -> dict:
        r = await self._post("/completion", {"prompt": prefix, "n_predict": 0,
                                             "cache_prompt": True, "id_slot": slot})
        return r.get("timings", {})

    async def _process_steps(self, steps: list[str], slot: int) -> dict:
        """Read a prefix in steps. Each step ends a request, which leaves a
        checkpoint there, so a later prompt that diverges at any step boundary
        reuses everything before it exactly (hybrid models can only roll back
        to a checkpoint)."""
        t: dict = {}
        for s in steps:
            t = await self._process(s, slot)
        return t

    async def warm(self, prefix: str, n: int, steps: list[str] | None = None) -> dict:
        """Get a shared prefix into n slots, so every later call in a slot only
        reads its own tail. Reads it once (in steps, see _process_steps), saves
        that slot and restores it into the others (needs --slot-save-path). If
        saving or restoring isn't available or comes back short, the remaining
        slots read it themselves."""
        steps = [s for s in (steps or []) if prefix.startswith(s) and len(s) < len(prefix)] + [prefix]
        ids = [await self._free.get() for _ in range(min(n, self.settings["slots"]))]
        t0 = time.monotonic()
        info: dict = {"slots": ids, "method": "restore" if len(ids) > 1 else "process"}
        try:
            first, rest = ids[0], ids[1:]
            t = await self._process_steps(steps, first)
            info["steps"] = len(steps)
            info["first_s"] = round(time.monotonic() - t0, 2)
            info["prefix_tokens"] = t.get("prompt_n")
            if rest:
                pending = list(rest)
                try:
                    t1 = time.monotonic()
                    saved = await self._post(f"/slots/{first}?action=save", {"filename": SLOT_FILE})
                    if not saved.get("n_saved"):
                        # A server restarted mid warm-up saves an empty slot, and restoring it fills none.
                        raise CallError("slot save came back empty")
                    info["save_s"] = round(time.monotonic() - t1, 2)
                    info["state_bytes"] = saved.get("n_written")
                    info["restore_s"] = []
                    for i in rest:
                        t2 = time.monotonic()
                        r = await self._post(f"/slots/{i}?action=restore", {"filename": SLOT_FILE})
                        if r.get("n_restored") != saved.get("n_saved"):
                            raise CallError(f"slot {i} restored {r.get('n_restored')} of "
                                            f"{saved.get('n_saved')} tokens")
                        info["restore_s"].append(round(time.monotonic() - t2, 2))
                        pending.remove(i)
                except CallError as e:
                    info["method"] = "process" if len(pending) == len(rest) else "mixed"
                    info["fallback"] = str(e)[:300]
                    await asyncio.gather(*(self._process_steps(steps, i) for i in pending))
                finally:
                    self._forget_saved_prefix()
        finally:
            # Warmed slots go to the front of the queue so the first calls land on them.
            cold = []
            while not self._free.empty():
                cold.append(self._free.get_nowait())
            for i in ids + cold:
                self._free.put_nowait(i)
        info["seconds"] = round(time.monotonic() - t0, 2)
        return info

    def _forget_saved_prefix(self) -> None:
        # The saved slot is the work under review, written where it outlives runs/; nothing reads it after
        # the restores. Only a server on this machine has its slot folder here; a verified launch says which
        # folder (serve.sh passes its own, and a later --slot-save-path after "--" wins).
        u = urlparse(self.url)
        if not is_local(u.hostname):
            return
        path = slot_file(u.port or 80)
        argv = (self.settings.get("launch") or {}).get("argv") or []
        dirs = [argv[i + 1] for i, a in enumerate(argv[:-1]) if a == "--slot-save-path"]
        if self.settings.get("launch_verified") and dirs:
            path = Path(dirs[-1]) / SLOT_FILE
        # Cleanup must never fail a run, nor hide the error a failed warm-up raised.
        with contextlib.suppress(OSError):
            path.unlink(missing_ok=True)

    def _take(self, slot: int) -> bool:
        """Take one particular slot if it's free, keeping the others' order."""
        rest, found = [], False
        while not self._free.empty():
            s = self._free.get_nowait()
            if s == slot and not found:
                found = True
            else:
                rest.append(s)
        for s in rest:
            self._free.put_nowait(s)
        return found

    async def chat(self, messages: list[dict], *, schema: dict, temperature: float,
                   seed: int, max_tokens: int, prefer_slot: int | None = None) -> dict:
        """One schema-constrained chat call on a free slot (prefer_slot if it's
        free: a follow-up runs from the cache its first call left there).
        Retries once if the output was cut off or didn't parse."""
        t_queued = time.monotonic()
        if prefer_slot is not None and self._take(prefer_slot):
            slot = prefer_slot
        else:
            slot = await self._free.get()
        t_start = time.monotonic()
        attempts, retries = [], []
        paging_wait = 0.0
        try:
            for attempt in range(2):
                paging_wait += await self._paging_gate()
                body = {
                    "messages": messages,
                    "temperature": temperature,
                    "seed": seed + attempt,
                    "max_tokens": max_tokens,
                    "cache_prompt": True,
                    "id_slot": slot,
                    "response_format": {
                        "type": "json_schema",
                        "json_schema": {"name": "answer", "schema": schema, "strict": True},
                    },
                }
                r = await self._post("/v1/chat/completions", body, retries)
                choice = r["choices"][0]
                text = choice["message"].get("content") or ""
                attempts.append({"finish_reason": choice.get("finish_reason"),
                                 "timings": r.get("timings", {})})
                if choice.get("finish_reason") == "length":
                    max_tokens *= 2
                    continue
                try:
                    content = json.loads(text)
                except json.JSONDecodeError:
                    continue
                timings = r.get("timings", {})
                return {
                    "content": content,
                    "raw": text,
                    "slot": slot,
                    "seed": seed + attempt,
                    "queued_s": round(t_start - t_queued, 2),
                    "seconds": round(time.monotonic() - t_start, 2),
                    "prompt_tokens": timings.get("prompt_n"),
                    "cached_tokens": timings.get("cache_n"),
                    "generated_tokens": timings.get("predicted_n"),
                    "tokens_per_s": round(timings.get("predicted_per_second") or 0, 1),
                    **({"paging_wait_s": paging_wait} if paging_wait else {}),
                    "attempts": attempts,
                    **({"retries": retries} if retries else {}),
                }
            raise CallError(f"no valid answer after {len(attempts)} attempts: {attempts[-1]}",
                            kind="NoValidAnswer", attempts=attempts)
        finally:
            self._free.put_nowait(slot)
