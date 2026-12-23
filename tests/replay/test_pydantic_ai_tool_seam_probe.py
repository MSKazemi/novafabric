"""Probe: where could mocked replay answer a Pydantic AI tool call? (ADR-0306, S2)

This tests Pydantic AI, not NovaFabric: there is no Pydantic AI tool replay yet.
It compares the two candidate seams against the real library, so a later slice
starts from observed behaviour and notices if a release changes it.

The finding: skipping the tool body is easy at both seams, but skipping it *too
early* also skips checks. ``wrap_tool_execute`` answering without ``handler()``
drops every ``before_tool_execute`` hook and every toolset-level check such as
``ApprovalRequiredToolset``. So does a ``WrapperToolset`` around the assembled
toolset. A ``WrapperToolset`` around each *leaf* toolset keeps both.

Pydantic AI is not a NovaFabric dependency, so this module skips without it
(verified with pydantic-ai-slim 2.84.0). Offline: ``TestModel`` /
``FunctionModel`` only, with real model requests switched off.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any

import pytest

pytest.importorskip("pydantic_ai")

from pydantic import BaseModel  # noqa: E402
from pydantic_ai import (  # noqa: E402
    Agent,
    DeferredToolRequests,
    DeferredToolResults,
    RunContext,
    models,
)
from pydantic_ai.capabilities import AbstractCapability  # noqa: E402
from pydantic_ai.messages import (  # noqa: E402
    ModelMessage,
    ModelResponse,
    TextPart,
    ToolCallPart,
    ToolReturnPart,
)
from pydantic_ai.models.function import AgentInfo, FunctionModel  # noqa: E402
from pydantic_ai.models.test import TestModel  # noqa: E402
from pydantic_ai.toolsets import FunctionToolset, WrapperToolset  # noqa: E402

SERVED = "recorded result"
SEAMS = ["wrap_tool_execute", "outer_toolset", "leaf_toolset"]


class Refused(Exception):
    """Stands for a replay divergence: no record answers this call."""


@dataclass
class Log:
    refuse: bool = False
    #: (tool_call_id, tool name, validated args, ctx.tool_call_approved)
    seen: list[tuple[str, str, dict[str, Any], bool]] = field(default_factory=list)

    def answer(self, ctx: RunContext[Any], name: str, args: dict[str, Any]) -> Any:
        self.seen.append((str(ctx.tool_call_id), name, dict(args), ctx.tool_call_approved))
        if self.refuse:
            raise Refused(name)
        return SERVED


@dataclass
class ServingToolset(WrapperToolset[Any]):
    log: Log

    async def call_tool(self, name: str, tool_args: dict[str, Any], ctx: Any, tool: Any) -> Any:
        return self.log.answer(ctx, name, tool_args)


@dataclass
class Seam(AbstractCapability[Any]):
    kind: str
    log: Log

    async def wrap_tool_execute(
        self, ctx: Any, *, call: Any, tool_def: Any, args: Any, handler: Any
    ) -> Any:
        if self.kind != "wrap_tool_execute":
            return await handler(args)
        assert call.tool_call_id == ctx.tool_call_id
        return self.log.answer(ctx, call.tool_name, args)

    def get_wrapper_toolset(self, toolset: Any) -> Any:
        if self.kind == "outer_toolset":
            return ServingToolset(toolset, self.log)
        if self.kind == "leaf_toolset":
            return toolset.visit_and_replace(lambda leaf: ServingToolset(leaf, self.log))
        return None


def _returns(messages: list[ModelMessage]) -> list[tuple[str, Any]]:
    return [
        (part.tool_call_id, part.content)
        for message in messages
        for part in message.parts
        if isinstance(part, ToolReturnPart)
    ]


def _run(agent: Agent[Any, Any], mode: str = "run_sync", **kwargs: Any) -> Any:
    async def _main() -> Any:
        if mode == "run_stream":
            async with agent.run_stream("go", **kwargs) as stream:
                await stream.get_output()
                return stream
        async with agent.iter("go", **kwargs) as run:
            async for _node in run:
                pass
        assert run.result is not None
        return run.result

    with models.override_allow_model_requests(False):
        if mode == "run_sync":
            return agent.run_sync("go", **kwargs)
        return asyncio.run(_main())


def _calls_model(*calls: ToolCallPart) -> FunctionModel:
    def respond(messages: list[ModelMessage], info: AgentInfo) -> ModelResponse:
        if _returns(messages):
            return ModelResponse(parts=[TextPart("done")])
        return ModelResponse(parts=list(calls))

    return FunctionModel(respond)


@pytest.mark.parametrize("seam", SEAMS)
@pytest.mark.parametrize("mode", ["run_sync", "run_stream", "iter"])
def test_both_seams_answer_before_the_body_runs(seam: str, mode: str) -> None:
    ran: list[str] = []
    log = Log()
    extra: FunctionToolset[Any] = FunctionToolset()

    @extra.tool_plain
    async def async_tool(x: int) -> str:
        ran.append("async_tool")
        return "live"

    agent: Agent[Any, Any] = Agent(
        TestModel(), toolsets=[extra], capabilities=[Seam(seam, log)]
    )

    @agent.tool_plain
    def decorator_tool(x: int) -> str:
        ran.append("decorator_tool")
        return "live"

    result = _run(agent, mode)

    assert ran == []
    assert sorted(name for _id, name, _args, _ok in log.seen) == ["async_tool", "decorator_tool"]
    assert sorted(_returns(result.all_messages())) == sorted(
        (call_id, SERVED) for call_id, _name, _args, _ok in log.seen
    )


class Where(BaseModel):
    city: str


@pytest.mark.parametrize("seam", SEAMS)
def test_parallel_calls_keep_the_model_call_id_and_validated_args(seam: str) -> None:
    log = Log()
    agent: Agent[Any, str] = Agent(
        _calls_model(
            ToolCallPart("lookup", {"n": "1", "where": {"city": "a"}}, tool_call_id="c1"),
            ToolCallPart("lookup", {"n": 2, "where": {"city": "b"}}, tool_call_id="c2"),
        ),
        capabilities=[Seam(seam, log)],
    )

    @agent.tool_plain
    def lookup(n: int, where: Where, unit: str = "m") -> str:
        raise AssertionError("the body must not run")

    _run(agent)

    seen = {call_id: args for call_id, _name, args, _ok in log.seen}
    # Coerced, typed and with defaults filled in, not the model's JSON: a codec
    # has to dump models before it can digest the arguments.
    assert seen == {
        "c1": {"n": 1, "where": Where(city="a"), "unit": "m"},
        "c2": {"n": 2, "where": Where(city="b"), "unit": "m"},
    }


@pytest.mark.parametrize("seam", SEAMS)
def test_structured_output_is_never_offered_to_the_seam(seam: str) -> None:
    class Answer(BaseModel):
        value: int

    log = Log()
    agent: Agent[Any, Answer] = Agent(
        TestModel(), output_type=Answer, capabilities=[Seam(seam, log)]
    )

    @agent.tool_plain
    def lookup() -> str:
        return "live"

    result = _run(agent)

    assert isinstance(result.output, Answer)
    assert [name for _id, name, _args, _ok in log.seen] == ["lookup"]


@pytest.mark.parametrize("seam", SEAMS)
def test_a_tool_marked_requires_approval_is_gated_before_every_seam(seam: str) -> None:
    ran: list[str] = []
    log = Log()
    agent: Agent[Any, Any] = Agent(
        TestModel(),
        output_type=[str, DeferredToolRequests],
        capabilities=[Seam(seam, log)],
    )

    @agent.tool_plain(requires_approval=True)
    def delete() -> str:
        ran.append("delete")
        return "live"

    first = _run(agent)
    assert isinstance(first.output, DeferredToolRequests)
    assert log.seen == []

    call_id = first.output.approvals[0].tool_call_id
    _run(
        agent,
        message_history=first.all_messages(),
        deferred_tool_results=DeferredToolResults(approvals={call_id: True}),
    )
    assert [(i, n, ok) for i, n, _args, ok in log.seen] == [(call_id, "delete", True)]
    assert ran == []


@pytest.mark.parametrize(
    ("seam", "served_without_approval"),
    [("wrap_tool_execute", True), ("outer_toolset", True), ("leaf_toolset", False)],
)
def test_only_the_leaf_seam_keeps_a_toolset_approval_check(
    seam: str, served_without_approval: bool
) -> None:
    log = Log()
    tools: FunctionToolset[Any] = FunctionToolset()

    @tools.tool_plain
    def delete() -> str:
        raise AssertionError("the body must not run")

    agent: Agent[Any, Any] = Agent(
        TestModel(),
        output_type=[str, DeferredToolRequests],
        toolsets=[tools.approval_required()],
        capabilities=[Seam(seam, log)],
    )

    result = _run(agent)

    assert bool(log.seen) is served_without_approval
    assert isinstance(result.output, DeferredToolRequests) is not served_without_approval


@pytest.mark.parametrize(
    ("seam", "policy_hook_runs"),
    [("wrap_tool_execute", False), ("outer_toolset", True), ("leaf_toolset", True)],
)
@pytest.mark.parametrize("policy_first", [True, False])
def test_answering_in_wrap_tool_execute_skips_every_before_hook(
    seam: str, policy_hook_runs: bool, policy_first: bool
) -> None:
    checked: list[str] = []

    class Policy(AbstractCapability[Any]):
        async def before_tool_execute(
            self, ctx: Any, *, call: Any, tool_def: Any, args: Any
        ) -> Any:
            checked.append(call.tool_name)
            return args

    capabilities: list[AbstractCapability[Any]] = [Seam(seam, Log()), Policy()]
    if policy_first:
        capabilities.reverse()
    agent: Agent[Any, str] = Agent(TestModel(), capabilities=capabilities)

    @agent.tool_plain
    def delete() -> str:
        raise AssertionError("the body must not run")

    _run(agent)

    assert bool(checked) is policy_hook_runs


@pytest.mark.parametrize("seam", SEAMS)
def test_a_refusal_raised_at_the_seam_stops_the_run(seam: str) -> None:
    ran: list[str] = []
    agent: Agent[Any, str] = Agent(TestModel(), capabilities=[Seam(seam, Log(refuse=True))])

    @agent.tool_plain
    def delete() -> str:
        ran.append("delete")
        return "live"

    with pytest.raises(Refused):
        _run(agent)
    assert ran == []


def test_an_error_hook_can_swallow_a_leaf_refusal() -> None:
    """So the divergence has to be logged before raising, not inferred from a crash."""

    class Recover(AbstractCapability[Any]):
        async def on_tool_execute_error(
            self, ctx: Any, *, call: Any, tool_def: Any, args: Any, error: Exception
        ) -> Any:
            return "recovered"

    log = Log(refuse=True)
    agent: Agent[Any, str] = Agent(
        TestModel(), capabilities=[Seam("leaf_toolset", log), Recover()]
    )

    @agent.tool_plain
    def delete() -> str:
        raise AssertionError("the body must not run")

    result = _run(agent)

    assert [content for _id, content in _returns(result.all_messages())] == ["recovered"]
    assert len(log.seen) == 1


def test_mcp_tools_reach_the_mcp_client_session(monkeypatch: pytest.MonkeyPatch) -> None:
    """The MCP replay seam already sits under ``MCPToolset``, so it can step aside."""
    fastmcp = pytest.importorskip("fastmcp")
    session = pytest.importorskip("mcp").ClientSession
    from pydantic_ai.mcp import MCPToolset

    calls: list[str] = []
    original = session.call_tool

    async def spy(self: Any, name: str, *args: Any, **kwargs: Any) -> Any:
        calls.append(name)
        return await original(self, name, *args, **kwargs)

    monkeypatch.setattr(session, "call_tool", spy)
    try:
        server = fastmcp.FastMCP("probe")
    except ImportError as exc:  # the client-only install cannot build a server
        pytest.skip(str(exc))

    @server.tool
    def ping() -> str:
        return "pong"

    agent: Agent[Any, str] = Agent(TestModel(), toolsets=[MCPToolset(server)])
    _run(agent)

    assert calls == ["ping"]
