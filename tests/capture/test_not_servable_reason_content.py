"""Why a tool record is not servable names the declared parameter and the type only.

The reason is stored at every capture level, in ``tool-calls.jsonl`` and in
``replayability.json``, and replay prints it. So it may hold no key of an argument or a
result, no name a caller chose, and no exception text.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from capture import _tool_surfaces as surfaces
from novafabric.capture import _tool_codec as codec
from novafabric.capture.capsule import CapsuleWriter
from novafabric.replay._contract import not_servable_reason
from novafabric.replay._replayability_summary import assess_capsule

ARG_KEY = "canary-argument-key"
RESULT_KEY = "canary-result-key"
NAME = "canary_caller_name"
TEXT = "canary-exception-text"
MARKERS = (ARG_KEY, RESULT_KEY, NAME, TEXT)


class _Undumpable:
    def model_dump(self, mode: str) -> Any:
        raise ValueError(TEXT)


def _record_tool(writer: CapsuleWriter) -> None:
    from novafabric.capture import record

    @record.tool
    def lookup(query: Any, **options: Any) -> Any:
        return {RESULT_KEY: (1, 2)}

    def calls() -> None:
        lookup({ARG_KEY: (1,)})
        lookup(_Undumpable())
        lookup("q", **{NAME: {ARG_KEY: object()}})
        lookup("q")

    surfaces._installed(writer, calls)


def _adk(writer: CapsuleWriter) -> None:
    pytest.importorskip("google.adk")
    from google.adk.agents import LlmAgent
    from google.adk.models.base_llm import BaseLlm
    from google.adk.models.llm_response import LlmResponse
    from google.adk.runners import Runner
    from google.adk.sessions import InMemorySessionService
    from google.genai import types as genai

    from novafabric.adapters import _adk_tool_seam as seam
    from novafabric.adapters.google_adk import make_tool_plugin

    def lookup(query: Any) -> Any:
        return {RESULT_KEY: (1, 2)}

    class Fake(BaseLlm):
        model: str = "fake-offline"

        async def generate_content_async(self, llm_request: Any, stream: bool = False) -> Any:
            if any(p.function_response for c in llm_request.contents for p in (c.parts or [])):
                part = genai.Part(text="done")
            else:
                call = genai.FunctionCall(name="lookup", args={"query": "q"}, id="c1")
                part = genai.Part(function_call=call)
            yield LlmResponse(content=genai.Content(role="model", parts=[part]))

    async def run() -> None:
        sessions = InMemorySessionService()
        runner = Runner(
            app_name="reasons", agent=LlmAgent(name="agent", model=Fake(), tools=[lookup]),
            session_service=sessions, plugins=[make_tool_plugin()],
        )
        session = await sessions.create_session(app_name="reasons", user_id="u")
        message = genai.Content(role="user", parts=[genai.Part(text="go")])
        async for _event in runner.run_async(
            user_id="u", session_id=session.id, new_message=message
        ):
            pass

    surfaces._installed(writer, lambda: asyncio.run(run()))
    call = seam.describe_call(lookup, {"query": {ARG_KEY: (1,)}}, None, "unknown")
    assert call.not_canonical is not None and ARG_KEY not in call.not_canonical


def _langchain(writer: CapsuleWriter) -> None:
    pytest.importorskip("langchain_core")
    from langchain_core.tools import tool

    from novafabric.adapters.langchain_tools import wrap_tools

    @tool
    def lookup(query: Any) -> Any:
        """Look something up."""
        return {RESULT_KEY: (1, 2)}

    def calls() -> None:
        (wrapped,) = wrap_tools([lookup])
        wrapped.invoke({"query": {ARG_KEY: (1,)}})
        wrapped.invoke({"query": "q", NAME: "x"})

    surfaces._installed(writer, calls)


def _openai_agents(writer: CapsuleWriter) -> None:
    pytest.importorskip("agents")
    from agents import function_tool
    from agents.tool_context import ToolContext

    from novafabric.adapters.openai_agents import wrap_tools

    @function_tool(strict_mode=False)
    def lookup(query: Any) -> Any:
        return {RESULT_KEY: (1, 2)}

    async def invoke(tool: Any, arguments: str) -> None:
        context = ToolContext(
            context=None, tool_name=tool.name, tool_call_id="c1", tool_arguments=arguments
        )
        await tool.on_invoke_tool(context, arguments)

    def calls() -> None:
        (wrapped,) = wrap_tools([lookup])
        asyncio.run(invoke(wrapped, json.dumps({"query": {ARG_KEY: float("nan")}})))
        asyncio.run(invoke(wrapped, json.dumps({"query": "q"})))

    surfaces._installed(writer, calls)


PATHS: dict[str, Callable[[CapsuleWriter], None]] = {
    "record-tool": _record_tool,
    "adk": _adk,
    "langchain": _langchain,
    "openai-agents": _openai_agents,
}


@pytest.mark.parametrize("level", ["minimal", "standard"])
@pytest.mark.parametrize("path", PATHS)
def test_no_content_reaches_the_reason_or_the_replay_summary(
    path: str, level: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    writer = surfaces.writers()(tmp_path)
    PATHS[path](writer)

    records = surfaces.tool_records(writer.capsule_dir)
    reasons = [r["extensions"][codec.NOT_SERVABLE_REASON_EXT] for r in records]
    assert any("holds a tuple" in reason for reason in reasons)
    stored = (writer.capsule_dir / "tool-calls.jsonl").read_text(encoding="utf-8")
    manifest = {"status": "success", "command": ["python", "agent.py"]}
    summary = json.dumps(assess_capsule(writer.capsule_dir, manifest).as_dict())
    assert "holds a tuple" in summary
    for marker in MARKERS:
        assert marker not in stored
        assert marker not in summary


def test_the_reason_still_names_the_declared_parameter_and_the_type() -> None:
    import inspect

    def fn(query: Any, *rest: Any, **options: Any) -> None: ...

    def reason(*args: Any, **kwargs: Any) -> str:
        call = codec.canonical_call(inspect.signature(fn), frozenset(), args, kwargs)
        assert call.not_canonical is not None
        return call.not_canonical

    assert reason((1,)).startswith("argument `query` is a tuple")
    assert reason({ARG_KEY: [b"x"]}).startswith("argument `query` holds a bytes")
    assert reason({ARG_KEY: {1: 2}}).startswith("argument `query` has a non-str key of type int")
    assert reason(1, 2, {3}).startswith("argument `rest` is a set")
    assert reason(1, **{NAME: (1,)}).startswith("argument `options` is a tuple")
    dumped = reason(_Undumpable())
    assert dumped.startswith("argument `query` could not be dumped (ValueError)")
    assert TEXT not in dumped


@pytest.mark.parametrize("update", [
    {RESULT_KEY: {1, 2}},
    {RESULT_KEY: [object()]},
], ids=["value", "list"])
def test_a_langgraph_command_reason_names_no_state_key(update: dict[str, Any]) -> None:
    pytest.importorskip("langgraph")
    from langgraph.types import Command

    from novafabric.adapters._langgraph_command import encode_command

    _envelope, reason = encode_command(Command(update=update), "c1")
    assert reason is not None and "Command.update" in reason
    assert RESULT_KEY not in reason


def test_a_record_written_with_the_earlier_text_reads_as_before() -> None:
    old = "the result['total'] is a tuple, which JSON would turn into a list"
    record = {
        "tool_name": "lookup", "transport": "python", "status": "success", "arguments": {},
        "result": None,
        "extensions": {
            codec.TOOL_SURFACE_EXT: "python.function",
            codec.RESULT_CODEC_EXT: codec.CODEC_NOT_SERVABLE,
            codec.NOT_SERVABLE_REASON_EXT: old,
        },
    }
    assert not_servable_reason(record) == old
