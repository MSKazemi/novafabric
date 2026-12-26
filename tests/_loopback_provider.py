"""A deterministic loopback model provider and the SDK workloads that call it.

The server runs in the **test process**, outside the captured workload, so its request log
is an observation NovaFabric had no part in: a request that reaches it during replay is a
live call, whatever the replay report says. It answers from the pinned exchanges in
``tests/fixtures/provider-conformance/`` in the order a test queues them; once the queue is
empty it answers 418, so an extra or repeated request can never pass as a recorded one.

Every payload is synthetic, written to a public API shape. Nothing here was recorded from,
or checked against, a real vendor.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

FIXTURES = Path(__file__).parent / "fixtures" / "provider-conformance"


def load_exchanges(name: str) -> dict[str, Any]:
    exchanges: dict[str, Any] = json.loads(
        (FIXTURES / f"{name}.json").read_text(encoding="utf-8")
    )["exchanges"]
    return exchanges


class LoopbackProvider:
    """``with LoopbackProvider() as p``: ``p.queue(exchanges)``, then ``p.requests``."""

    def __init__(self) -> None:
        self._queue: list[dict[str, Any]] = []
        self._lock = threading.Lock()
        self.requests: list[dict[str, Any]] = []
        provider = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def _answer(self) -> None:
                raw = self.rfile.read(int(self.headers.get("content-length", 0)))
                parts = urlsplit(self.path)
                with provider._lock:
                    provider.requests.append(
                        {
                            "method": self.command,
                            "path": parts.path,
                            "query": parts.query,
                            "headers": {k.lower(): v for k, v in self.headers.items()},
                            "body": json.loads(raw or b"null"),
                        }
                    )
                    queued = provider._queue.pop(0) if provider._queue else None
                if queued is None:
                    self._json(418, {}, {"error": {"message": "nothing queued"}})
                    return
                response = queued["response"]
                if "events" in response:
                    self._sse(response)
                else:
                    self._json(response["status"], response.get("headers", {}), response["body"])

            # Every method is logged: a replay that sent a GET reached the provider too.
            do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = _answer  # noqa: N815

            def _json(self, status: int, headers: dict[str, str], body: Any) -> None:
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                for name, value in headers.items():
                    self.send_header(name, value)
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def _sse(self, response: dict[str, Any]) -> None:
                self.send_response(response["status"])
                self.send_header("content-type", "text/event-stream")
                self.send_header("transfer-encoding", "chunked")
                self.send_header("connection", "close")
                self.end_headers()
                events = [json.dumps(e) for e in response["events"]]
                if response.get("done"):
                    events.append("[DONE]")
                for event in events:
                    data = f"data: {event}\n\n".encode()
                    self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
                    self.wfile.flush()
                # ``cut``: close without the terminating chunk, which the client sees as a
                # broken stream -- not as a short, complete one.
                if not response.get("cut"):
                    self.wfile.write(b"0\r\n\r\n")
                self.close_connection = True

            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                pass

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.base_url = f"http://127.0.0.1:{self._server.server_address[1]}"

    def queue(self, exchanges: list[dict[str, Any]]) -> None:
        with self._lock:
            self._queue = list(exchanges)
            self.requests.clear()

    def __enter__(self) -> LoopbackProvider:
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_: object) -> None:
        self._server.shutdown()
        self._server.server_close()


#: Shared by both workloads. The audit hook is a second independent witness: it sees every
#: name lookup and connect the interpreter makes, wherever NovaFabric patches, and
#: refuses any that is not loopback, so no test here can reach the network.
_PRELUDE = r'''
import asyncio, json, os, sys

_OUTSIDE = os.environ["AGENT_OUTSIDE"]
_LOCAL = {"127.0.0.1", "localhost", "::1"}


def _guard(event, args):
    if event == "socket.getaddrinfo":
        host = args[0]
    elif event == "socket.connect" and isinstance(args[1], tuple):
        host = args[1][0]
    else:
        return
    if isinstance(host, bytes):
        host = host.decode()
    if host and host not in _LOCAL:
        with open(_OUTSIDE, "a") as fh:
            fh.write(f"{event} {host}\n")
        raise OSError(f"external network refused by the test: {host}")


sys.addaudithook(_guard)
BASE = os.environ["PROVIDER_URL"]
KEY = os.environ["PROVIDER_API_KEY"]
PLAN = json.loads(os.environ["AGENT_PLAN"])
OUT = []


def weather(city):
    """The tool body. The line it writes is the test's own record that it ran."""
    with open(os.environ["AGENT_TOOL_LOG"], "a") as fh:
        fh.write(f"get_weather {city}\n")
    return {"sky": "sunny"}


def tool_body(declared):
    """:func:`weather`, as a ``record.tool`` replay can serve or as a plain function."""
    if not declared:
        return weather
    from novafabric.capture import record

    return record.tool(name="get_weather")(weather)


def finish():
    with open(os.environ["AGENT_OUT"], "w") as fh:
        json.dump(OUT, fh)


def failed(exc):
    status = getattr(exc, "status_code", None) or getattr(exc, "code", None)
    return {"error": type(exc).__name__, "status": status if isinstance(status, int) else None}
'''

OPENAI_AGENT_SOURCE = _PRELUDE + r'''
import openai

MODEL = "mistral-small-latest"
TOOLS = [{"type": "function", "function": {
    "name": "get_weather",
    "parameters": {"type": "object", "properties": {"city": {"type": "string"}}}}}]


def client(retries, kind=openai.OpenAI):
    return kind(api_key=KEY, base_url=BASE + "/openai-compatible/v1", max_retries=retries)


def add_chunk(entry, chunk):
    if chunk.model not in entry["models"]:
        entry["models"].append(chunk.model)
    for choice in chunk.choices:
        entry["text"] += choice.delta.content or ""
        if choice.finish_reason:
            entry["finish"].append(choice.finish_reason)


def seen(reply):
    message = reply.choices[0].message
    return {"text": message.content, "model": reply.model,
            "tool_calls": [[c.id, c.function.name, json.loads(c.function.arguments)]
                           for c in message.tool_calls or []]}


async def call_async(kwargs, entry):
    async with client(0, openai.AsyncOpenAI) as sdk:
        reply = await sdk.chat.completions.create(**kwargs)
        if not kwargs.get("stream"):
            return seen(reply)
        async for chunk in reply:
            add_chunk(entry, chunk)


def tool_loop(prompt, declared):
    """The model asks, the workload runs the tool and sends the result, the model answers."""
    create = client(0).chat.completions.create
    messages = [{"role": "user", "content": prompt}]
    asked = create(model=MODEL, messages=messages, tools=TOOLS).choices[0].message.tool_calls[0]
    function = {"name": asked.function.name, "arguments": asked.function.arguments}
    result = tool_body(declared)(**json.loads(asked.function.arguments))
    messages += [
        {"role": "assistant", "content": None,
         "tool_calls": [{"id": asked.id, "type": "function", "function": function}]},
        {"role": "tool", "tool_call_id": asked.id, "content": json.dumps(result)},
    ]
    reply = create(model=MODEL, messages=messages, tools=TOOLS)
    OUT.append({"text": reply.choices[0].message.content})


def call(op, prompt):
    kwargs = {"model": MODEL, "messages": [{"role": "user", "content": prompt}]}
    if op == "legacy":  # an SDK method mocked replay does not serve
        reply = client(0).completions.create(model=MODEL, prompt=prompt)
        OUT.append({"text": reply.choices[0].text, "model": reply.model})
        return
    if op.endswith("tool"):
        kwargs["tools"] = TOOLS
    entry = None
    if op.endswith("stream"):
        kwargs["stream"] = True
        entry = {"text": "", "models": [], "finish": []}
        OUT.append(entry)  # before the read: what a broken stream delivered is kept
    if op.startswith("async"):
        reply = asyncio.run(call_async(kwargs, entry))
        if entry is None:
            OUT.append(reply)
        return
    reply = client(1 if op == "retry" else 0).chat.completions.create(**kwargs)
    if entry is None:
        OUT.append(seen(reply))
        return
    for chunk in reply:
        add_chunk(entry, chunk)


for step in PLAN:
    before = len(OUT)
    try:
        if step["op"] == "tool_loop":
            tool_loop(step["prompt"], step["declared"])
        else:
            call(step["op"], step["prompt"])
    except Exception as exc:
        if not step.get("catch"):
            raise
        if len(OUT) == before:
            OUT.append({})
        OUT[-1].update(failed(exc))
finish()
'''

GEMINI_AGENT_SOURCE = _PRELUDE + r'''
from google import genai
from google.genai import types

MODEL = "gemini-fx"
TOOLS = [types.Tool(function_declarations=[types.FunctionDeclaration(
    name="get_weather",
    parameters=types.Schema(type="OBJECT", properties={"city": types.Schema(type="STRING")}))])]


#: Held for the life of the process: a ``genai.Client`` closes its transport when it is
#: garbage-collected, so ``genai.Client(...).models.generate_content`` can fail mid-call.
CLIENTS = []


def client(retry):
    options = {"base_url": BASE + "/gemini/"}
    if retry:
        options["retry_options"] = types.HttpRetryOptions(
            attempts=2, initial_delay=0.01, max_delay=0.01, jitter=0)
    made = genai.Client(api_key=KEY, vertexai=False, http_options=types.HttpOptions(**options))
    CLIENTS.append(made)
    return made


def seen(reply):
    part = reply.candidates[0].content.parts[0]
    call = part.function_call
    return {"text": part.text, "model": reply.model_version,
            "function_call": [call.name, dict(call.args)] if call else None}


async def generate_async(op, prompt):
    models = client(False).aio.models
    if op == "async_stream":
        parts = []
        async for chunk in await models.generate_content_stream(model=MODEL, contents=prompt):
            parts.append(seen(chunk)["text"])
        return {"parts": parts}
    config = types.GenerateContentConfig(tools=TOOLS) if op == "async_tool" else None
    return seen(await models.generate_content(model=MODEL, contents=prompt, config=config))


def tool_loop(prompt, declared):
    """The model asks, the workload runs the tool and sends the result, the model answers."""
    models = client(False).models
    config = types.GenerateContentConfig(tools=TOOLS)
    contents = [types.Content(role="user", parts=[types.Part(text=prompt)])]
    first = models.generate_content(model=MODEL, contents=contents, config=config)
    asked = first.candidates[0].content.parts[0].function_call
    args = dict(asked.args)
    result = tool_body(declared)(**args)
    contents += [
        types.Content(role="model", parts=[types.Part(
            function_call=types.FunctionCall(name=asked.name, args=args))]),
        types.Content(role="user", parts=[types.Part(
            function_response=types.FunctionResponse(name=asked.name, response=result))]),
    ]
    reply = models.generate_content(model=MODEL, contents=contents, config=config)
    OUT.append({"text": reply.text})


for step in PLAN:
    op, prompt = step["op"], step["prompt"]
    try:
        if op == "tool_loop":
            tool_loop(prompt, step["declared"])
        elif op in ("stream", "cut"):
            entry = {"parts": []}
            OUT.append(entry)
            for chunk in client(False).models.generate_content_stream(
                    model=MODEL, contents=prompt):
                entry["parts"].append(seen(chunk)["text"])
        elif op.startswith("async"):
            OUT.append(asyncio.run(generate_async(op, prompt)))
        else:
            config = types.GenerateContentConfig(tools=TOOLS) if op == "tool" else None
            OUT.append(seen(client(op == "retry").models.generate_content(
                model=MODEL, contents=prompt, config=config)))
    except Exception as exc:
        if not step.get("catch"):
            raise
        if op in ("stream", "cut"):
            OUT[-1].update(failed(exc))
        else:
            OUT.append(failed(exc))
finish()
'''

#: The Gemini host entry, moved to the loopback provider's path. A custom ``base_url`` is
#: not a registry host, so the shipped registry does not record it without this override.
GEMINI_LOOPBACK_REGISTRY = """\
schema_version: "0.1.0"
patterns:
  - match: '^http://127\\.0\\.0\\.1:[0-9]+/gemini/'
    match_kind: regex
    gen_ai_system: "gcp.gemini"
"""
