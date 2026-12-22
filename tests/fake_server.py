"""A stand-in llama-server for tests: answers every endpoint the app uses."""

from __future__ import annotations

import asyncio
import contextlib
import json
import re

import httpx

from council.chat.lifecycle import NotLoading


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


def grouped_map(body: dict):
    """fill(), except that a chairman's map over eight or more seats raises points by several of them: the first
    point of four seats, of two, and of one alone as agreed entries, one singleton, a split of one seat against two,
    and every other point dropped."""
    schema = body["response_format"]["json_schema"]["schema"]
    props = schema.get("properties", {})
    if "agreed" not in props:
        return fill(schema)
    every = props["agreed"]["items"]["properties"]["ids"]["items"]["enum"]
    by_label: dict[str, list[str]] = {}
    for i in every:
        by_label.setdefault(i.split("-", 1)[0], []).append(i)
    labs = sorted(by_label)
    if len(labs) < 8:
        return fill(schema)
    first = [by_label[lab][0] for lab in labs]
    used = set(first[:8])
    return {
        "agreed": [{"point": "Opening hours miss the commute.", "ids": first[:4]},
                   {"point": "No price list.", "ids": first[4:6]},
                   {"point": "Unsold bread has no plan.", "ids": first[6:7]}],
        "singletons": [{"seat": labs[7], "quote": "quote text", "point": "Flour costs are left out.",
                        "ids": first[7:8]}],
        "clashes": [{"about": "Whether nine is too early", "sides": [
            {"seat": labs[0], "quote": "quote text", "position": "Nine is too early.", "ids": by_label[labs[0]][1:2]},
            {"seat": labs[1], "quote": "quote text", "position": "Nine is fine.", "ids": by_label[labs[1]][1:2]}]}],
        "questions": ["Who buys bread before nine?", "What happens to unsold loaves?", "Who bakes on Sundays?"],
        "dropped": [{"ids": [i for i in every if i not in used and i not in (by_label[labs[0]][1:2] +
                                                                          by_label[labs[1]][1:2])],
                     "reason": props["dropped"]["items"]["properties"]["reason"]["enum"][0]}],
    }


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


def sse(chunks: list[str]) -> bytes:
    lines = [f"data: {json.dumps({'choices': [{'delta': {'content': c}}]})}\n\n" for c in chunks]
    return ("".join(lines) + "data: [DONE]\n\n").encode()


def preflight_answer(body: dict) -> dict:
    """A plausible fill: the want quoted when the work asks a question, a guessed audience, the stage unsure."""
    text = body["messages"][-1]["content"]
    work = text.split("<work>\n", 1)[-1].split("\n</work>", 1)[0]
    first = next((l.strip(" #") for l in work.splitlines() if l.strip()), "")
    quote = " ".join(first.split()[:6])
    asked = next((q.strip() for q in re.findall(r"[^.?!\n]*\?", work) if len(q.split()) >= 3), "")
    shop = any(w in work.lower() for w in ("bakery", "shop", "app", "customers"))

    def slot(value="", basis="unsure", quote="", options=()):
        return {"value": value, "basis": basis, "quote": quote, "options": list(options)}

    return {"kind": "service" if shop else "plan", "owners_own": False,
            "for_whom": slot("people in the neighbourhood" if shop else "the people it's for", "guessed",
                             options=["neighbours", "commuters", "cafes nearby"] if shop else []),
            "stage": slot("draft", "unsure"),
            "want": (slot(asked, "stated_in_work", asked) if asked
                     else slot("critique", "guessed")),
            "goal": slot(first[:60], "stated_in_work", quote) if quote else slot(),
            "constraints": slot(), "place": slot(options=["one street", "the town", "online"] if shop else []),
            "scale": slot(options=["a few dozen a day", "hundreds a day"] if shop else [])}


class Backend:
    """FakeServer for panel calls, streamed replies for the chat, and a gate that can hold panel calls."""

    def __init__(self, reply=("Nice ", "idea."), hold_after: int | None = None, delay_s: float = 0):
        self.delay_s = delay_s
        self.fake = FakeServer(slots=4)
        self.reply = list(reply)
        self.hold_after = hold_after
        self.gate = asyncio.Event()
        self.held = asyncio.Event()
        self.panel_calls = 0
        self.order: list[str] = []
        self.streams: list[dict] = []
        self.fail_stream = False
        self.fills = 0
        self.fill_bodies: list[dict] = []

    def stream_reply(self, body: dict) -> list[str]:
        """The panel marker only goes out to a prompt that asked for it, as the real chat's does."""
        from council.chat.talk import MARKER

        asked = MARKER in str(body["messages"][0]["content"])
        return [c for c in self.reply if asked or c != MARKER]

    async def handler(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        if request.url.path == "/v1/chat/completions" and body.get("stream"):
            if self.fail_stream:
                return httpx.Response(500, text="slot 0: failed to decode")
            self.streams.append(body)
            self.order.append("chat")
            return httpx.Response(200, content=sse(self.stream_reply(body)), headers={"content-type": "text/event-stream"})
        if request.url.path == "/v1/chat/completions" and "owners_own" in str(body.get("response_format", "")):
            # The pre-flight's fill isn't a panel call, so the gates below still count only the panel's.
            self.fills += 1
            self.fill_bodies.append(body)
            self.order.append("fill")
            return httpx.Response(200, json={
                "choices": [{"message": {"content": json.dumps(preflight_answer(body))}, "finish_reason": "stop"}],
                "timings": {"prompt_n": 10, "cache_n": 0, "predicted_n": 50, "predicted_per_second": 20.0}})
        if request.url.path == "/v1/chat/completions":
            self.panel_calls += 1
            if self.delay_s:
                await asyncio.sleep(self.delay_s)
            if self.hold_after is not None and self.panel_calls > self.hold_after:
                self.held.set()
                await self.gate.wait()
            self.order.append("panel")
        return self.fake.handler(request)


class FakeModel:
    def __init__(self, fail: str | None = None):
        self.url = "http://fake:8080"
        self.fail = fail
        self.ensured = self.touched = self.idle_checks = 0
        self.closed = False
        self.is_ready = True
        self.load_s = 42

    async def ready(self):
        return self.is_ready

    async def ensure(self):
        self.ensured += 1
        if self.fail:
            raise NotLoading(self.fail)

    def touch(self):
        self.touched += 1

    @contextlib.asynccontextmanager
    async def using(self):
        self.touch()
        yield

    async def stop_if_idle(self):
        self.idle_checks += 1
        return False

    async def close(self):
        self.closed = True


def fake_app(runs, delay_s: float = 0):
    """The chat's App wired to a stand-in backend and a model that is always ready."""
    from council.chat import web
    from council.llm import Server

    from council.chat.talk import MARKER

    transport = httpx.MockTransport(Backend(reply=("Nice idea.\n", MARKER), delay_s=delay_s).handler)
    return web.App(runs, FakeModel(), make_server=lambda url: Server(url, transport=transport))


def named_map(body: dict):
    """grouped_map(), except that the calls' points and the chair's map name calls the way a Sweep's prompts let them,
    by seat name, id and point id, and a quote carries a name that must stay as the work has it."""
    got = grouped_map(body)
    if "agreed" not in got:
        for part in got.values():
            if isinstance(part, dict) and "point" in part:
                part["point"] = f"As Reviewer 1, {part['point']}"
                part["quote"] = "Reviewer 3 said so"
        return got
    if len(got.get("agreed", [])) < 3:
        return got
    pid = got["agreed"][0]["ids"][1]
    got["agreed"][0]["point"] = (f"As Reviewer 1, opening hours miss the commute ({pid}). "
                                 "Reviewer 3: so do Reviewer 11 and plain-4.")
    got["clashes"][0]["about"] = "Whether Reviewer 3 is right about nine"
    got["questions"][0] = "What would Reviewer 10 ask?"
    return got
