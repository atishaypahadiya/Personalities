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


class ServerError(RuntimeError):
    pass


class CallError(RuntimeError):
    pass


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
            timeout=httpx.Timeout(900, connect=5),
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
        try:
            r = await self.http.post(path, json=body)
        except httpx.ConnectError as e:
            raise ServerError(f"lost the llama-server at {self.url}") from e
        if r.status_code >= 400:
            raise CallError(f"{path} returned {r.status_code}: {r.text[:300]}")
        return r.json()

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

    async def warm(self, prefix: str, n: int) -> dict:
        """Process a shared prefix once in each of n slots, so every later call
        in that slot only has to read its own tail."""
        ids = [await self._free.get() for _ in range(min(n, self.settings["slots"]))]
        t0 = time.monotonic()
        try:
            results = await asyncio.gather(*(
                self._post("/completion", {"prompt": prefix, "n_predict": 0,
                                           "cache_prompt": True, "id_slot": i})
                for i in ids
            ))
        finally:
            # Warmed slots go to the front of the queue so the first calls land on them.
            rest = []
            while not self._free.empty():
                rest.append(self._free.get_nowait())
            for i in ids + rest:
                self._free.put_nowait(i)
        return {
            "seconds": round(time.monotonic() - t0, 2),
            "slots": ids,
            "prompt_tokens": [r.get("timings", {}).get("prompt_n") for r in results],
        }

    async def chat(self, messages: list[dict], *, schema: dict, temperature: float,
                   seed: int, max_tokens: int) -> dict:
        """One schema-constrained chat call on a free slot. Retries once if the
        output was cut off or didn't parse."""
        t_queued = time.monotonic()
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
            raise CallError(f"no valid answer after {len(attempts)} attempts: {attempts[-1]}")
        finally:
            self._free.put_nowait(slot)
