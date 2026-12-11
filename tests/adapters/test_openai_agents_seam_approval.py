"""The Agents SDK tool seam keeps the SDK's approval argument checks.

The SDK prepares a call's arguments for a callable ``needs_approval`` only when
``isinstance(on_invoke_tool, _FailureHandlingFunctionToolInvoker)``; it then
requires approval whenever validation changes the arguments. A seam that fails
that check let the policy see raw arguments, so a call the unwrapped tool pauses
for approval could run without it. These tests compare the wrapped tool with the
original, through the SDK's own approval evaluation.
"""

from __future__ import annotations

import asyncio
import copy
import logging
from collections.abc import Iterator
from typing import Any

import pytest

pytest.importorskip("agents")

from agents import RunContextWrapper, function_tool  # noqa: E402
from agents.tool import _FailureHandlingFunctionToolInvoker  # noqa: E402
from agents.tool_context import ToolContext  # noqa: E402
from agents.util._approvals import evaluate_function_tool_approval  # noqa: E402

from novafabric.adapters import _oai_tool_seam as seam  # noqa: E402
from novafabric.adapters.openai_agents import wrap_tools  # noqa: E402

CALLS: list[tuple[int, int]] = []


async def _never_needs_approval(ctx: Any, params: dict[str, Any], call_id: str) -> bool:
    return False


@function_tool(needs_approval=_never_needs_approval)
def transfer(a: int, b: int) -> int:
    CALLS.append((a, b))
    return a + b


class Recorder:
    def __init__(self) -> None:
        self.calls: list[Any] = []

    def before(self, call: Any) -> Any:
        self.calls.append(call)
        return None

    def after(self, tool_context: Any, result: Any) -> None:
        pass

    def on_error(self, tool_context: Any, error: BaseException) -> None:
        pass


@pytest.fixture(autouse=True)
def _clean() -> Iterator[None]:
    CALLS.clear()
    previous = seam._set_handler(None)
    yield
    seam._set_handler(previous)


def _evaluate(tool: Any, arguments: str) -> Any:
    return asyncio.run(
        evaluate_function_tool_approval(
            tool, RunContextWrapper(context=None), arguments, "call-1"
        )
    )


def test_the_seam_is_still_an_sdk_invoker() -> None:
    (wrapped,) = wrap_tools([transfer])
    invoker = wrapped.on_invoke_tool
    assert isinstance(invoker, _FailureHandlingFunctionToolInvoker)
    assert isinstance(invoker, seam._SeamInvoker)
    assert getattr(invoker, seam._MARKER) is True
    assert not isinstance(transfer.on_invoke_tool, seam._SeamInvoker)


def test_wrapped_callable_stays_readable() -> None:
    (wrapped,) = wrap_tools([transfer])
    assert wrapped.__wrapped__ is transfer.__wrapped__


def test_coerced_arguments_require_approval_as_unwrapped() -> None:
    # "1" -> 1: validation changes the arguments, so the SDK requires approval
    # whatever the policy says. The wrapped tool must answer the same.
    args = '{"a": "1", "b": 2}'
    (wrapped,) = wrap_tools([transfer])
    original = _evaluate(transfer, args)
    seamed = _evaluate(wrapped, args)
    assert original.outcome == "require_approval"
    assert seamed.outcome == original.outcome
    assert seamed.prepared is None


def test_unchanged_arguments_follow_the_policy_and_keep_the_prepared_call() -> None:
    args = '{"a": 1, "b": 2}'
    (wrapped,) = wrap_tools([transfer])
    original = _evaluate(transfer, args)
    seamed = _evaluate(wrapped, args)
    assert original.outcome == seamed.outcome == "invoke"
    assert seamed.prepared is not None and seamed.prepared.unchanged is True

    handler = Recorder()
    seam._set_handler(handler)
    ctx = ToolContext(
        context=None, tool_name=wrapped.name, tool_call_id="call-1", tool_arguments=args
    )
    ctx._function_tool_arguments = seamed.prepared
    assert asyncio.run(wrapped.on_invoke_tool(ctx, args)) == 3
    assert CALLS == [(1, 2)]
    (call,) = handler.calls
    assert call.arguments == {"a": 1, "b": 2}


def test_rebinding_on_copy_keeps_the_sdk_class() -> None:
    (wrapped,) = wrap_tools([transfer])
    clone = copy.copy(wrapped)
    assert clone.on_invoke_tool is not wrapped.on_invoke_tool
    assert isinstance(clone.on_invoke_tool, _FailureHandlingFunctionToolInvoker)
    assert getattr(clone.on_invoke_tool, seam._MARKER) is True
    assert _evaluate(clone, '{"a": "1", "b": 2}').outcome == "require_approval"


def test_one_generated_class_per_sdk_invoker_class() -> None:
    first, second = wrap_tools([transfer, copy.copy(transfer)])
    assert type(first.on_invoke_tool) is type(second.on_invoke_tool)


def test_another_invoker_gets_the_plain_seam() -> None:
    async def plain(context: Any, arguments_json: Any) -> Any:
        return "plain"

    config = seam._Config(None, "unknown")
    out = seam._seam_invoker(plain, config, transfer, None)
    assert type(out) is seam._SeamInvoker
    assert asyncio.run(out(None, "{}")) == "plain"


@function_tool
def plain_sum(a: int, b: int) -> int:
    CALLS.append((a, b))
    return a + b


def _boom(cls: type) -> type:
    raise TypeError("layout")


def test_a_failed_subclass_leaves_an_approval_gated_tool_unwrapped(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    # The plain seam fails the SDK's isinstance check, so a coerced call would
    # follow the policy's "no approval" instead of pausing. Approval wins.
    monkeypatch.setattr(seam, "_sdk_seam_class", _boom)
    with caplog.at_level(logging.WARNING, logger=seam.__name__):
        (out,) = wrap_tools([transfer])
    assert out is transfer
    assert not getattr(out.on_invoke_tool, seam._MARKER, False)
    assert "left unwrapped" in caplog.text
    assert _evaluate(out, '{"a": "1", "b": 2}').outcome == "require_approval"


def test_a_failed_subclass_still_wraps_a_tool_without_callable_approval(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # needs_approval=False: the SDK never prepares arguments, so the plain seam
    # changes no approval outcome and the call is still recorded.
    monkeypatch.setattr(seam, "_sdk_seam_class", _boom)
    (wrapped,) = wrap_tools([plain_sum])
    assert type(wrapped.on_invoke_tool) is seam._SeamInvoker
    ctx = ToolContext(
        context=None, tool_name=wrapped.name, tool_call_id="c", tool_arguments='{"a":1,"b":2}'
    )
    assert asyncio.run(wrapped.on_invoke_tool(ctx, '{"a":1,"b":2}')) == 3


def test_a_failed_subclass_on_rebind_keeps_the_sdk_invoker(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    (wrapped,) = wrap_tools([transfer])
    monkeypatch.setattr(seam, "_sdk_seam_class", _boom)
    clone = copy.copy(wrapped)
    assert type(clone.on_invoke_tool) is _FailureHandlingFunctionToolInvoker
    assert _evaluate(clone, '{"a": "1", "b": 2}').outcome == "require_approval"


def test_a_subclass_of_the_sdk_invoker_gets_the_sdk_class_seam() -> None:
    # Matched by name, the subclass used to get the plain seam and lose the check.
    class Custom(_FailureHandlingFunctionToolInvoker):
        pass

    inner = transfer.on_invoke_tool
    custom = Custom(inner._invoke_tool_impl, inner._on_handled_error, function_tool=transfer)
    config = seam._Config(None, "unknown")
    out = seam._seam_invoker(custom, config, transfer, None)
    assert isinstance(out, Custom)
    assert isinstance(out, seam._SeamInvoker)
