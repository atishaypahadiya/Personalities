"""Client for one llama-server: settings, slots, prompt rendering, chat calls."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx

STATE_DIR = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state")) / "personalities"
# One fixed name, overwritten each stage, so saved slot state never piles up on disk.
SLOT_FILE = "council-prefix.bin"


class ServerError(RuntimeError):
    pass


READ_TIMEOUT_S = 900


class CallError(RuntimeError):
    """A call that didn't produce an answer. Always carries something readable:
    the HTTP status and server text, or the exception type and detail."""

    def __init__(self, message: str, *, status: int | None = None, kind: str | None = None):
        super().__init__(message)
        self.status = status
        self.kind = kind

    def record(self) -> dict:
        return {"kind": self.kind or "CallError", "status": self.status, "message": str(self)}


def describe(e: BaseException) -> str:
    """Never an empty string: some httpx errors (ReadTimeout) have no message."""
    text = str(e).strip()
    return f"{type(e).__name__}: {text}" if text else f"{type(e).__name__} ({e!r})"


def launch_record_path(port: int) -> Path:
    return STATE_DIR / f"server-{port}.json"


def listening_pids(port: int) -> set[int]:
    try:
        out = subprocess.run(
            ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
            capture_output=True, text=True, timeout=5,
        ).stdout
    except (OSError, subprocess.TimeoutExpired):
        return set()
    return {int(x) for x in out.split()}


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
            base_url=self.url, transport=transport,
            timeout=httpx.Timeout(READ_TIMEOUT_S, connect=5),
        )
        self.settings: dict = {}
        self._free: asyncio.Queue[int] = asyncio.Queue()

    async def __aenter__(self) -> "Server":
        return self

    async def __aexit__(self, *exc) -> None:
        await self.http.aclose()

    async def _get(self, path: str):
        try:
            r = await self.http.get(path)
        except httpx.ConnectError as e:
            raise ServerError(f"no llama-server at {self.url} (start it with scripts/serve.sh)") from e
        r.raise_for_status()
        return r.json()

    async def _post(self, path: str, body: dict):
        t0 = time.monotonic()
        try:
            r = await self.http.post(path, json=body)
        except httpx.ConnectError as e:
            raise ServerError(f"lost the llama-server at {self.url}") from e
        except httpx.TimeoutException as e:
            raise CallError(
                f"{path}: no response after {time.monotonic() - t0:.0f}s ({type(e).__name__}). "
                "The server may be out of memory and swapping; check its log for tokens/s near zero.",
                kind=type(e).__name__) from e
        except httpx.HTTPError as e:
            raise CallError(f"{path}: {describe(e)}", kind=type(e).__name__) from e
        if r.status_code >= 400:
            raise CallError(f"{path} returned HTTP {r.status_code}: {r.text[:300] or '(empty body)'}",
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
        if host in ("localhost", "127.0.0.1"):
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
            # Warmed slots go to the front of the queue so the first calls land on them.
            cold = []
            while not self._free.empty():
                cold.append(self._free.get_nowait())
            for i in ids + cold:
                self._free.put_nowait(i)
        info["seconds"] = round(time.monotonic() - t0, 2)
        return info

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
        attempts = []
        try:
            for attempt in range(2):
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
                r = await self._post("/v1/chat/completions", body)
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
                    "attempts": attempts,
                }
            raise CallError(f"no valid answer after {len(attempts)} attempts: {attempts[-1]}",
                            kind="NoValidAnswer")
        finally:
            self._free.put_nowait(slot)
