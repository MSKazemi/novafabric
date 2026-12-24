"""NovaFabric adapter for Pydantic AI.

Wraps a ``pydantic_ai.Agent`` so that each run writes a Run Capsule. Wire-level
hooks capture the model calls the agent makes.

Pydantic AI is an **optional** dependency — this module must stay importable
without it; :func:`wrap_agent` raises :class:`ImportError` at call time.

Pydantic AI's primary API is **async** (``Agent.run``), with ``run_sync`` as the
blocking convenience wrapper. Both are patched: wrapping only ``run_sync`` would
silently capture nothing for the async callers the framework steers people
towards, and wrapping only ``run`` would double-count, because ``run_sync``
drives ``run`` internally.

That last point is the reason for the re-entrancy guard below. Without it a
single ``run_sync`` call produces **two** capsules — an outer one from the sync
wrapper and an inner one from the async method it delegates to — and the inner
capsule steals the wire hooks from the outer.

The streaming entry points ``run_stream`` and ``iter`` are ``async with``
context managers: the model calls happen inside the caller's ``async with``
body, after the method has returned. Both are wrapped so the capsule opens on
entry and closes on exit, and records how the run ended — ``success`` when it
finished, ``failure`` when the body or the run raised, ``partial`` when the
caller left the block before the run finished (a ``run_stream`` whose output was
never fully read, an ``iter`` abandoned before its ``End`` node) or it was
cancelled. ``run`` and ``run_stream`` drive ``iter`` internally, and
``run_stream_sync`` drives ``run_stream``; the guard makes each of those one
capsule, owned by the outermost call.
"""
from __future__ import annotations

import contextvars
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from novafabric.adapters._capsule import begin_capture, leave, require
from novafabric.adapters._entry_points import bind_to
from novafabric.adapters._streaming import (
    ABANDONED,
    CANCELLED,
    GuardedAsyncContext,
    record_outcome,
)
from novafabric.capture.hooks._lifecycle import guarded

#: Set while a capture is already in flight on this task. A nested call records
#: into the capsule that is already open rather than opening a second one.
_in_flight: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "novafabric_pydantic_ai_in_flight", default=False
)


def wrap_agent(
    agent: Any,
    *,
    run_name: str | None = None,
    data_dir: Path | None = None,
) -> Any:
    """Wrap a Pydantic AI ``Agent`` for NovaFabric capture.

    Patches ``run``, ``run_sync``, ``run_stream`` and ``iter`` in place and
    returns the same object.

    Args:
        agent: A ``pydantic_ai.Agent`` instance.
        run_name: Name recorded in the manifest. Defaults to the agent's
            ``name``, then its class name.
        data_dir: Base directory for capsules.

    Raises:
        ImportError: If ``pydantic-ai`` is not installed.

    Usage::

        from novafabric.adapters.pydantic_ai import wrap_agent
        agent = wrap_agent(agent, run_name="support-bot")
        result = agent.run_sync("Where is my order?")
    """
    require("pydantic_ai", "pydantic-ai")

    resolved_name = (
        run_name
        or getattr(agent, "name", None)
        or type(agent).__name__
        or "pydantic-ai-run"
    )

    def _capture(entry_point: str) -> Any:
        cap = begin_capture(
            framework="pydantic-ai", run_name=resolved_name, data_dir=data_dir
        )
        cap.tags["entry_point"] = entry_point
        return cap

    if hasattr(agent, "run_sync"):

        def make_run_sync(original_run_sync: Any) -> Any:
            def wrapped_run_sync(*args: Any, **kwargs: Any) -> Any:
                if _in_flight.get():
                    return original_run_sync(*args, **kwargs)
                cap = _capture("run_sync")
                token = _in_flight.set(True)
                try:
                    return original_run_sync(*args, **kwargs)
                except BaseException as exc:
                    record_outcome(cap, exc)
                    raise
                finally:
                    leave(_in_flight, token)
                    cap.finish()

            return wrapped_run_sync

        agent.run_sync = bind_to(agent, agent.run_sync, make_run_sync)

    if hasattr(agent, "run"):

        def make_run(original_run: Any) -> Any:
            async def wrapped_run(*args: Any, **kwargs: Any) -> Any:
                if _in_flight.get():
                    return await original_run(*args, **kwargs)
                cap = _capture("run")
                token = _in_flight.set(True)
                try:
                    return await guarded(original_run(*args, **kwargs))
                except BaseException as exc:
                    # e.g. ``run_stream_events`` abandoned mid-run: not a success.
                    record_outcome(cap, exc)
                    raise
                finally:
                    leave(_in_flight, token)
                    cap.finish()

            return wrapped_run

        agent.run = bind_to(agent, agent.run, make_run)

    for name, settle in (("run_stream", _stream_unfinished), ("iter", _iter_unfinished)):
        if callable(getattr(agent, name, None)):
            _patch_context(agent, name, settle, _capture)

    return agent


def make_tool_capability(
    mutation_classes: Mapping[str, str] | None = None,
    *,
    default_mutation_class: str = "unknown",
) -> Any:
    """Create the NovaFabric tool capability for Pydantic AI (ADR-0306 slice 3, experimental).

    Pass it **first** in ``Agent(capabilities=[...])``, so that it also sees the tools
    the other capabilities add. It does nothing on its own: under ``nova capture python …``
    each tool call becomes one ``tool-calls.jsonl`` record; under a mocked ``nova replay``
    of that capsule the recorded result is returned and the tool body never runs. A call
    with no matching or servable record is refused.

    Served: tools of the agent itself and of a ``FunctionToolset``. Calls of an
    ``MCPToolset`` and of functions declared with ``record.tool`` are left to their own
    surfaces. A call of any other toolset is recorded but refused at replay.

    It uses the documented ``get_wrapper_toolset``, ``visit_and_replace`` and
    ``WrapperToolset.call_tool``, checked with pydantic-ai-slim 2.84.0 only.

    Args:
        mutation_classes: ADR-0012 mutation class per tool name, as the model sees it. It
            gates ``--permissive`` and ``replay.yaml`` ``allow: true`` at replay, and is
            declared here, in the workload's code, never read from a capsule.
        default_mutation_class: Class of every tool not named above.

    Raises:
        ImportError: If ``pydantic-ai`` is not installed or has no capabilities.
        ValueError: If a mutation class is not an ADR-0012 class.

    Usage::

        from novafabric.adapters.pydantic_ai import make_tool_capability
        agent = Agent(model, capabilities=[make_tool_capability({"lookup": "read-only"})])
    """
    require("pydantic_ai", "pydantic-ai")
    try:
        from pydantic_ai.capabilities import AbstractCapability
        from pydantic_ai.toolsets import WrapperToolset
    except ImportError as exc:
        raise ImportError(
            "this pydantic-ai release has no capabilities or WrapperToolset; the "
            "NovaFabric tool capability was checked with pydantic-ai-slim 2.84.0"
        ) from exc
    from novafabric.adapters import _pydantic_ai_tool_seam as seam
    from novafabric.adapters._adk_tool_seam import AdkToolSeamPlugin

    classes = AdkToolSeamPlugin(mutation_classes, default_mutation_class)

    @dataclass
    class _SeamToolset(WrapperToolset):  # type: ignore[misc,unused-ignore]
        """Asks the seam before the wrapped leaf toolset runs a tool."""

        async def call_tool(self, name: str, tool_args: Any, ctx: Any, tool: Any) -> Any:
            return await seam.call_tool(self.wrapped, name, tool_args, ctx, tool, classes)

    setattr(_SeamToolset, seam.SEAM_MARKER, True)

    class _ToolCapability(AbstractCapability):  # type: ignore[misc,unused-ignore]
        def get_wrapper_toolset(self, toolset: Any) -> Any:
            return toolset.visit_and_replace(
                lambda leaf: leaf if seam.is_mcp_toolset(leaf) else _SeamToolset(leaf)
            )

        async def wrap_tool_execute(
            self, ctx: Any, *, call: Any, tool_def: Any, args: Any, handler: Any
        ) -> Any:
            # Only to learn the name the model used; the call is never answered here.
            token = seam.model_facing_name.set((call.tool_call_id, call.tool_name))
            try:
                return await handler(args)
            finally:
                seam.model_facing_name.reset(token)

    return _ToolCapability()


def _patch_context(agent: Any, name: str, settle: Any, capture: Any) -> None:
    def make(original: Any) -> Any:
        def wrapped(*args: Any, **kwargs: Any) -> GuardedAsyncContext:
            return GuardedAsyncContext(
                original(*args, **kwargs),
                begin=lambda: capture(name),
                in_flight=_in_flight,
                settle=settle,
            )

        return wrapped

    setattr(agent, name, bind_to(agent, getattr(agent, name), make))


def _stream_unfinished(streamed: Any) -> str | None:
    """Why a ``run_stream`` result is not a finished run, or ``None`` if it is.

    ``StreamedRunResult.is_complete`` turns true once the output has been read
    to the end (``get_output``, ``stream_output``, ``stream_text``, …). A
    result built from an already-settled run — Pydantic AI's ``wrap_run``
    short-circuit, or a deferred-tool ending — carries no stream at all and is
    finished from the start.
    """
    if getattr(streamed, "cancelled", False) is True:
        return CANCELLED
    complete = getattr(streamed, "is_complete", None)
    if complete is True or not isinstance(complete, bool):
        return None
    if getattr(streamed, "_stream_response", ...) is None:
        return None
    return ABANDONED


def _iter_unfinished(agent_run: Any) -> str | None:
    """An ``AgentRun`` has a ``result`` only once the graph reached ``End``."""
    if not hasattr(agent_run, "result"):
        return None
    return ABANDONED if agent_run.result is None else None
