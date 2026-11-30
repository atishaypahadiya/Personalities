"""A stand-in llama-server for tests: answers every endpoint the app uses."""

from __future__ import annotations

import json

import httpx


def fill(schema: dict, hint: str = "x", ctx: dict | None = None):
    """A minimal answer to a schema. A chairman map places every point exactly
    once: one ID per entry, and the rest under dropped."""
    ctx = {"pool": None, "dropped": False} if ctx is None else ctx
    t = schema.get("type")
    if "enum" in schema:
        return schema["enum"][0]
    if t == "object":
        out = {}
        for k, v in schema["properties"].items():
            inner = {**ctx, "dropped": True} if k == "dropped" else ctx
            out[k] = fill(v, k, inner)
            ctx["pool"] = inner["pool"]
        return out
    if t == "array":
        if hint == "placements":  # the placement call: each missing ID once, to the first target
            props = schema["items"]["properties"]
            return [{"id": i, "to": props["to"]["enum"][0]} for i in props["id"]["enum"]]
        if hint == "ids" and "enum" in schema["items"]:
            if ctx["pool"] is None:
                ctx["pool"] = list(schema["items"]["enum"])
            pool = ctx["pool"]
            if ctx["dropped"]:
                taken, ctx["pool"] = pool or schema["items"]["enum"][:1], []
                return taken
            return [pool.pop(0)] if pool else schema["items"]["enum"][:1]
        return [fill(schema["items"], hint, ctx) for _ in range(max(1, schema.get("minItems", 1)))]
    return f"{hint} text"


class FakeServer:
    def __init__(self, slots: int = 2, n_ctx: int = 16384, answer=None,
                 slot_save: bool = True, short_restore_on: int | None = None,
                 chat_failure: str | None = None):
        self.slots = slots
        self.slot_save = slot_save              # False: server started without --slot-save-path
        self.short_restore_on = short_restore_on  # slot whose restore comes back short
        self.saved_tokens = 0
        self.chat_failure = chat_failure  # None, "timeout" (empty ReadTimeout, as httpx raises it) or "http500"
        self.n_ctx = n_ctx
        self.requests: list[tuple[str, dict]] = []
        self.answer = answer  # optional fn(body) -> dict content

    def handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content) if request.content else {}
        self.requests.append((path, body))
        if path == "/props":
            return httpx.Response(200, json={"total_slots": self.slots, "model_path": "/m/fake.gguf",
                                             "model_alias": "fake", "build_info": "b0"})
        if path.startswith("/slots/") and request.method == "POST":
            if not self.slot_save:
                return httpx.Response(501, json={"error": {"code": 501, "message": "Start it with `--slot-save-path`"}})
            slot = int(path.rsplit("/", 1)[1])
            action = request.url.params.get("action")
            if action == "save":
                return httpx.Response(200, json={"id_slot": slot, "n_saved": self.saved_tokens, "n_written": 1000})
            if action == "restore":
                n = self.saved_tokens - (5 if slot == self.short_restore_on else 0)
                return httpx.Response(200, json={"id_slot": slot, "n_restored": n, "n_read": 1000})
        if path == "/slots":
            return httpx.Response(200, json=[{"id": i, "n_ctx": self.n_ctx} for i in range(self.slots)])
        if path == "/v1/models":
            return httpx.Response(200, json={"data": [{"id": "fake", "meta": {"ftype": "Q6_K"}}]})
        if path == "/apply-template":
            return httpx.Response(200, json={"prompt": "".join(
                f"<|{m['role']}|>\n{m['content']}\n" for m in body["messages"]) + "<|assistant|>\n"})
        if path == "/tokenize":
            return httpx.Response(200, json={"tokens": list(range(len(body["content"]) // 4))})
        if path == "/completion":
            self.saved_tokens = len(body["prompt"]) // 4
            return httpx.Response(200, json={"timings": {"prompt_n": self.saved_tokens}})
        if path == "/v1/chat/completions" and self.chat_failure == "timeout":
            raise httpx.ReadTimeout("", request=request)
        if path == "/v1/chat/completions" and self.chat_failure == "http500":
            return httpx.Response(500, text="slot 3: failed to decode, KV cache full")
        if path == "/v1/chat/completions":
            schema = body["response_format"]["json_schema"]["schema"]
            content = self.answer(body) if self.answer else fill(schema)
            return httpx.Response(200, json={
                "choices": [{"message": {"content": json.dumps(content)}, "finish_reason": "stop"}],
                "timings": {"prompt_n": 10, "cache_n": 100, "predicted_n": 50, "predicted_per_second": 20.0},
            })
        return httpx.Response(404, json={"error": path})

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self.handler)

    def chats(self) -> list[dict]:
        return [b for p, b in self.requests if p == "/v1/chat/completions"]
