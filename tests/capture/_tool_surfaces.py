"""Every path that writes a tool-call record, driven offline into a real ``CapsuleWriter``.

Each producer makes a successful call and a failed one, with marker strings in the
arguments, the result and the error, so a test can compare or search what was stored.
No network and no provider: fake MCP sessions and servers, fake models, real tool
libraries.
"""

from __future__ import annotations

import asyncio
import io
import json
import re
import sys
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from novafabric.capture.capsule import CapsuleWriter

RUN_ID = "01HXTEST000000000000000000"
SPAN = "aabbccddeeff0011"
LEVELS = ("minimal", "standard", "forensic", "air_gapped")

ARG = "canary-arg-7QK2XW"
RESULT = "canary-result-M4X9PD"
ERROR = "canary-error-T8C1RB"

Writers = Callable[[Path], CapsuleWriter]


def writers(policy: Any = None) -> Writers:
    def make(base: Path) -> CapsuleWriter:
        kwargs = {} if policy is None else {"content_policy": policy}
        writer = CapsuleWriter(run_id=RUN_ID, base_dir=base, **kwargs)
        writer.open()
        return writer

    return make


def _installed(writer: CapsuleWriter, body: Callable[[], None]) -> None:
    from novafabric.capture.hooks import install_all, uninstall_all

    token = install_all(writer, SPAN)
    try:
        body()
    finally:
        uninstall_all(token)


# ── MCP ──────────────────────────────────────────────────────────────────────


class _Content:
    def __init__(self, text: str) -> None:
        self.type, self.text = "text", text


class _Result:
    def __init__(self, text: str) -> None:
        self.content, self.isError = [_Content(text)], False


class _Session:
    server_name = "filesystem"
    server_version = "1.2.3"

    async def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> _Result:
        if name == "broken":
            raise RuntimeError(ERROR)
        return _Result(RESULT)


def mcp_hook(tmp: Path, make: Writers) -> Path:
    from novafabric.capture.hooks._mcp import MCPHook

    writer = make(tmp)
    session_module = types.ModuleType("mcp.client.session")
    session_module.ClientSession = _Session  # type: ignore[attr-defined]
    client = types.ModuleType("mcp.client")
    client.session = session_module  # type: ignore[attr-defined]
    mcp = types.ModuleType("mcp")
    mcp.client = client  # type: ignore[attr-defined]
    hook = MCPHook(writer=writer, parent_span_id=SPAN)

    async def calls() -> None:
        session = _Session()
        await session.call_tool("read_file", {"path": ARG})
        with pytest.raises(RuntimeError):
            await session.call_tool("broken", {"path": ARG})

    modules = {"mcp": mcp, "mcp.client": client, "mcp.client.session": session_module}
    with patch.dict(sys.modules, modules):
        hook.install()
        try:
            asyncio.run(calls())
        finally:
            hook.uninstall()
    return writer.capsule_dir


_STDIO_SERVER = r"""
import json, sys
RESULT, ERROR = sys.argv[1], sys.argv[2]
for line in sys.stdin:
    msg = json.loads(line)
    rpc_id, method = msg.get("id"), msg.get("method")
    if rpc_id is None:
        continue
    name = (msg.get("params") or {}).get("name")
    if name == "silent":
        continue
    if method == "tools/call" and name != "broken":
        reply = {"result": {"content": [{"type": "text", "text": RESULT}]}}
    else:
        reply = {"error": {"code": -32000, "message": ERROR}}
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": rpc_id, **reply}) + "\n")
    sys.stdout.flush()
"""


def _call_message(rpc_id: str, name: str) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": rpc_id, "method": "tools/call",
            "params": {"name": name, "arguments": {"path": ARG}}}


def mcp_stdio(tmp: Path, make: Writers) -> Path:
    """Two answered calls, one never answered, and one elicitation leg."""
    from novafabric.proxy.mcp_proxy import MCPProxy

    writer = make(tmp)
    messages = [
        {"jsonrpc": "2.0", "id": "1", "method": "elicitation/inputResponses",
         "params": {"responses": [ARG]}},
        _call_message("2", "read_file"),
        _call_message("3", "broken"),
        _call_message("4", "silent"),
    ]
    MCPProxy(
        upstream_cmd=[sys.executable, "-c", _STDIO_SERVER, RESULT, ERROR],
        writer=writer,
        parent_span_id=SPAN,
        client_in=io.BytesIO(b"".join(json.dumps(m).encode() + b"\n" for m in messages)),
        client_out=io.BytesIO(),
    ).run()
    return writer.capsule_dir


def mcp_http(tmp: Path, make: Writers) -> Path:
    from novafabric.proxy.mcp_proxy import MCPHttpProxy

    writer = make(tmp)
    proxy = MCPHttpProxy(
        listen_host="127.0.0.1", listen_port=0, upstream_url="http://upstream/mcp",
        writer=writer, parent_span_id=SPAN,
    )
    replies = {
        "read_file": {"result": {"content": [{"type": "text", "text": RESULT}]}},
        "broken": {"error": {"code": -32000, "message": ERROR}},
    }
    for rpc_id, (name, reply) in enumerate(replies.items()):
        response = MagicMock(
            status_code=200, headers={"content-type": "application/json"},
            content=json.dumps({"jsonrpc": "2.0", "id": str(rpc_id), **reply}).encode(),
        )
        with patch("httpx.post", return_value=response):
            proxy.serve_one_request_for_test(
                json.dumps(_call_message(str(rpc_id), name)).encode()
            )
    return writer.capsule_dir


# ── Python tool seams ────────────────────────────────────────────────────────


def record_tool(tmp: Path, make: Writers) -> Path:
    from novafabric.capture import record

    writer = make(tmp)

    @record.tool
    def lookup(query: str) -> dict[str, str]:
        return {"answer": RESULT}

    @record.tool
    def fail(query: str) -> str:
        raise ValueError(ERROR)

    def calls() -> None:
        lookup(ARG)
        with pytest.raises(ValueError):
            fail(ARG)

    _installed(writer, calls)
    return writer.capsule_dir


def adk(tmp: Path, make: Writers) -> Path:
    pytest.importorskip("google.adk")
    from google.adk.agents import LlmAgent
    from google.adk.models.base_llm import BaseLlm
    from google.adk.models.llm_response import LlmResponse
    from google.adk.runners import Runner
    from google.adk.sessions import InMemorySessionService
    from google.genai import types as genai

    from novafabric.adapters.google_adk import make_tool_plugin

    writer = make(tmp)

    def lookup(query: str) -> dict[str, str]:
        return {"answer": RESULT}

    def fail(query: str) -> str:
        raise ValueError(ERROR)

    class Fake(BaseLlm):
        model: str = "fake-offline"

        async def generate_content_async(self, llm_request: Any, stream: bool = False) -> Any:
            if any(p.function_response for c in llm_request.contents for p in (c.parts or [])):
                yield LlmResponse(
                    content=genai.Content(role="model", parts=[genai.Part(text="done")])
                )
                return
            yield LlmResponse(content=genai.Content(role="model", parts=[
                genai.Part(function_call=genai.FunctionCall(
                    name=name, args={"query": ARG}, id=f"call-{name}"
                ))
                for name in ("lookup", "fail")
            ]))

    async def run() -> None:
        sessions = InMemorySessionService()
        runner = Runner(
            app_name="surfaces", agent=LlmAgent(name="agent", model=Fake(), tools=[lookup, fail]),
            session_service=sessions, plugins=[make_tool_plugin()],
        )
        session = await sessions.create_session(app_name="surfaces", user_id="u")
        with pytest.raises(ValueError):
            async for _event in runner.run_async(
                user_id="u", session_id=session.id,
                new_message=genai.Content(role="user", parts=[genai.Part(text="go")]),
            ):
                pass

    _installed(writer, lambda: asyncio.run(run()))
    return writer.capsule_dir


def langchain(tmp: Path, make: Writers) -> Path:
    pytest.importorskip("langchain_core")
    from langchain_core.tools import ToolException, tool

    from novafabric.adapters.langchain_tools import wrap_tools

    writer = make(tmp)

    @tool
    def lookup(query: str) -> str:
        """Look something up."""
        return RESULT

    @tool
    def fail(query: str) -> str:
        """Always raises."""
        raise ToolException(ERROR)

    def calls() -> None:
        good, bad = wrap_tools([lookup, fail])
        good.invoke({"query": ARG})
        with pytest.raises(ToolException):
            bad.invoke({"query": ARG})

    _installed(writer, calls)
    return writer.capsule_dir


def openai_agents(tmp: Path, make: Writers) -> Path:
    pytest.importorskip("agents")
    from agents import function_tool
    from agents.tool_context import ToolContext

    from novafabric.adapters.openai_agents import wrap_tools

    writer = make(tmp)

    @function_tool
    def lookup(query: str) -> str:
        return RESULT

    @function_tool(failure_error_function=None)
    def fail(query: str) -> str:
        raise ValueError(ERROR)

    async def invoke(tool: Any) -> Any:
        arguments = json.dumps({"query": ARG})
        context = ToolContext(
            context=None, tool_name=tool.name, tool_call_id=f"call-{tool.name}",
            tool_arguments=arguments,
        )
        return await tool.on_invoke_tool(context, arguments)

    def calls() -> None:
        good, bad = wrap_tools([lookup, fail])
        asyncio.run(invoke(good))
        with pytest.raises(ValueError):
            asyncio.run(invoke(bad))

    _installed(writer, calls)
    return writer.capsule_dir


def smolagents(tmp: Path, make: Writers) -> Path:
    """The adapter opens its own writer, so the factory stands in for its opener."""
    from adapters import _fake_smolagents as fake

    from novafabric.adapters.smolagents import wrap_agent

    opened: list[CapsuleWriter] = []

    def opener(base_dir: Path, run_id: str, *, hook: str) -> CapsuleWriter:
        opened.append(make(base_dir))
        return opened[-1]

    def lookup(query: str) -> str:
        return RESULT

    def fail(query: str) -> str:
        raise ValueError(ERROR)

    with pytest.MonkeyPatch.context() as mp:
        fake.install(mp)
        mp.setattr("novafabric.adapters._capsule.open_capsule_writer", opener)
        mp.setattr("novafabric.adapters._capsule.capture_environment", lambda **_: {})
        agent = fake.ToolCallingAgent(
            [{"call": ("lookup", {"query": ARG})}, {"call": ("fail", {"query": ARG})},
             {"final": "done"}],
            tools={"lookup": lookup, "fail": fail},
        )
        wrap_agent(agent, data_dir=tmp).run("go")
    (writer,) = opened
    return writer.capsule_dir


SURFACES: dict[str, Callable[[Path, Writers], Path]] = {
    "mcp-hook": mcp_hook,
    "mcp-stdio": mcp_stdio,
    "mcp-http": mcp_http,
    "record-tool": record_tool,
    "adk": adk,
    "langchain": langchain,
    "openai-agents": openai_agents,
    "smolagents": smolagents,
}


# ── reading what was stored ──────────────────────────────────────────────────


def tool_records(capsule: Path) -> list[dict[str, Any]]:
    text = (capsule / "tool-calls.jsonl").read_text(encoding="utf-8")
    return [json.loads(line) for line in text.splitlines() if line]


_VOLATILE = (
    (re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(\.\d+)?(Z|\+00:00)?"), "<time>"),
    (re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"), "<uuid>"),
    (re.compile(r"(?<![0-9A-Z])[0-7][0-9A-HJKMNP-TV-Z]{25}(?![0-9A-Z])"), "<ulid>"),
    (re.compile(r"0x[0-9a-f]{6,}"), "<address>"),
    # A keyed digest differs per installation, so per test run.
    (re.compile(r"(?<=^hmac-sha256:)[0-9A-F]{64}$"), "<digest>"),
    (re.compile(re.escape(__name__)), "<module>"),
)
_TIMINGS = frozenset({"duration_ms", "latency_ms"})


def masked(value: Any, key: str = "") -> Any:
    """*value* with clocks and generated ids replaced; key order is kept."""
    if isinstance(value, dict):
        return {k: masked(v, k) for k, v in value.items()}
    if isinstance(value, list):
        return [masked(v, key) for v in value]
    if key in _TIMINGS and value is not None:
        return 0
    if key == "io.novafabric.mcp_digest_key_id":
        return "<key_id>"
    if isinstance(value, str) and key != "parent_span_id":
        for pattern, mark in _VOLATILE:
            value = pattern.sub(mark, value)
    elif key == "parent_span_id":
        return "<span>"
    return value
