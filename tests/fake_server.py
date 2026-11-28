"""A stand-in llama-server for tests: answers every endpoint the app uses."""

from __future__ import annotations

import json

import httpx


def fill(schema: dict, hint: str = "x"):
    t = schema.get("type")
    if "enum" in schema:
        return schema["enum"][0]
    if t == "object":
        return {k: fill(v, k) for k, v in schema["properties"].items()}
    if t == "array":
        return [fill(schema["items"], hint) for _ in range(max(1, schema.get("minItems", 1)))]
    return f"{hint} text"


class FakeServer:
    def __init__(self, slots: int = 2, n_ctx: int = 16384, answer=None):
        self.slots = slots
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
            return httpx.Response(200, json={"timings": {"prompt_n": len(body["prompt"]) // 4}})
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
