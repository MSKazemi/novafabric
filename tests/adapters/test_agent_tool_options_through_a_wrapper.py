"""An ``Agent.as_tool`` whose implementation the SDK wraps is still read for its options.

openai-agents 0.28 decorates ``_run_agent_impl`` with an ``asynccontextmanager`` (a context
decorator), so the callable the tool holds is a wrapper that carries the original in its
``__wrapped__`` and only ``func``/``self`` in its closure. The five options that decide whether
a served call would drop a sub-run effect live in the original's closure. Read through the
wrapper, or the call is wrongly "options unknown" (not servable) on every as_tool.

These tests build that shape by hand, so they do not depend on which SDK version is installed.
An unreadable option still fails closed.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest

pytest.importorskip("agents")

from novafabric.adapters import _oai_tool_seam as seam  # noqa: E402


@asynccontextmanager
async def _guard() -> AsyncIterator[None]:
    """What the SDK's ``agent_tool_input_guardrails`` is: a context manager used as a decorator."""
    yield


def _impl(
    on_stream: Any = None,
    hooks: Any = None,
    session: Any = None,
    previous_response_id: Any = None,
    conversation_id: Any = None,
) -> Any:
    async def _run_agent_impl(context: Any, input_json: str) -> Any:
        return (on_stream, hooks, session, previous_response_id, conversation_id)

    return _run_agent_impl


def _tool(invoker: Any) -> Any:
    return SimpleNamespace(_is_agent_tool=True, on_invoke_tool=invoker)


def test_the_wrapper_has_the_shape_the_sdk_gives_it() -> None:
    wrapped = _guard()(_impl())
    assert wrapped.__name__ == "_run_agent_impl"
    assert wrapped.__wrapped__.__name__ == "_run_agent_impl"
    assert "on_stream" not in wrapped.__code__.co_freevars  # the options are one level down


def test_a_wrapped_agent_tool_with_no_options_has_no_obstacle() -> None:
    assert seam.agent_tool_option_obstacles(_tool(_guard()(_impl()))) == ()


@pytest.mark.parametrize(
    ("option", "value"),
    [
        ("on_stream", lambda event: None),
        ("hooks", object()),
        ("session", object()),
        ("previous_response_id", "resp_1"),
        ("conversation_id", "conv_1"),
    ],
)
def test_a_wrapped_agent_tool_option_with_an_effect_is_an_obstacle(
    option: str, value: Any
) -> None:
    (reason,) = seam.agent_tool_option_obstacles(_tool(_guard()(_impl(**{option: value}))))
    assert f"sets {option}" in reason


def test_two_wrappers_are_read_through() -> None:
    twice = _guard()(_guard()(_impl(hooks=object())))
    (reason,) = seam.agent_tool_option_obstacles(_tool(twice))
    assert "sets hooks" in reason


def test_a_wrapper_hiding_no_readable_implementation_fails_closed() -> None:
    async def _run_agent_impl(context: Any, input_json: str) -> Any:
        return None  # no option in its closure at all

    (reason,) = seam.agent_tool_option_obstacles(_tool(_guard()(_run_agent_impl)))
    assert reason == seam.AGENT_TOOL_OPTIONS_UNKNOWN


def test_a_wrapper_without_a_link_to_the_original_fails_closed() -> None:
    wrapped = _guard()(_impl())
    del wrapped.__wrapped__
    (reason,) = seam.agent_tool_option_obstacles(_tool(wrapped))
    assert reason == seam.AGENT_TOOL_OPTIONS_UNKNOWN
