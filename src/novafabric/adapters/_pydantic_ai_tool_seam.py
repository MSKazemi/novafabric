"""Pydantic AI tool seam (ADR-0306 slice 3, experimental).

Pydantic AI documents ``WrapperToolset.call_tool`` as the way to change how a tool is
executed. :func:`novafabric.adapters.pydantic_ai.make_tool_capability` puts one around
each *leaf* toolset of a run (``AbstractCapability.get_wrapper_toolset`` and
``AbstractToolset.visit_and_replace``) and sends every call to :func:`call_tool` here.
Around the leaf, not the assembled toolset and not in ``wrap_tool_execute``: only there
do approval checks and ``before_tool_execute`` hooks still run before a call is answered.
``tests/replay/test_pydantic_ai_tool_seam_probe.py`` holds that against the real library
(checked with pydantic-ai-slim 2.84.0 only).

As for the other seams, the registered handler decides: none (the tool runs as if the
seam were absent), the capture sink :class:`PydanticAiToolHook`, or, in a mocked replay,
``replay._pydantic_ai_tool_server.PydanticAiToolServer``. Nothing here imports
``pydantic_ai``.
"""

from __future__ import annotations

import copy
from contextvars import ContextVar
from typing import Any

from novafabric.adapters import _adk_tool_seam as _base
from novafabric.adapters._adk_tool_seam import AdkToolCall, AdkToolHandler, AdkToolHook
from novafabric.adapters._oai_tool_seam import Served
from novafabric.capture import _tool_codec as codec

#: The model's tool call id (``RunContext.tool_call_id``); feeds the matcher's id tier.
CALL_ID_EXT = "io.novafabric.pydantic_ai_tool_call_id"
#: ``module.qualname`` of the leaf toolset's class, informational.
TOOL_CLASS_EXT = "io.novafabric.pydantic_ai_toolset_class"

FAILURE_REASON = (
    "the tool raised: a recorded Pydantic AI tool failure is not served (this includes "
    "ModelRetry and a tool that asks for approval or defers its call)"
)

_handler: AdkToolHandler | None = None


def _set_handler(handler: AdkToolHandler | None) -> AdkToolHandler | None:
    """Install *handler*; return the one it replaced."""
    global _handler
    previous, _handler = _handler, handler
    return previous


def _get_handler() -> AdkToolHandler | None:
    return _handler


#: ``(tool_call_id, name)`` of the call being executed, under the name the model used. A
#: leaf toolset sees its own name, without a prefix or rename, so two toolsets could
#: otherwise answer each other's calls.
model_facing_name: ContextVar[tuple[Any, str] | None] = ContextVar(
    "novafabric_pydantic_ai_tool_name", default=None
)
#: Marks the toolset this seam puts around a leaf.
SEAM_MARKER = "__novafabric_pydantic_ai_seam__"


def is_mcp_toolset(leaf: Any) -> bool:
    """Its calls reach ``mcp.ClientSession.call_tool``, already an intercepted surface."""
    return any(
        cls.__name__ == "MCPToolset" and cls.__module__.startswith("pydantic_ai.")
        for cls in type(leaf).__mro__
    )


def _is_plain_function_toolset(leaf: Any) -> bool:
    """A ``FunctionToolset`` whose ``call_tool`` is the library's own: it calls the
    function and does nothing else."""
    for cls in type(leaf).__mro__:
        if "call_tool" in vars(cls):
            return bool(
                cls.__name__ == "FunctionToolset" and cls.__module__.startswith("pydantic_ai.")
            )
    return False


def _function_of(leaf: Any, name: str) -> Any:
    try:
        tools = getattr(leaf, "tools", None)
    except Exception:  # noqa: BLE001 -- a workload's own toolset; its call must still run
        return None
    return getattr(tools.get(name), "function", None) if isinstance(tools, dict) else None


def describe_call(
    leaf: Any, name: str, tool_args: Any, ctx: Any, classes: _base.AdkToolSeamPlugin
) -> AdkToolCall:
    """Canonicalise one call: the validated arguments, models and dataclasses dumped."""
    arguments: dict[str, Any] | None = None
    not_canonical: str | None = None
    if not _is_plain_function_toolset(leaf):
        # E.g. a toolset built during the run: an approval check inside it would be
        # skipped by an answer given here.
        not_canonical = (
            f"the tool belongs to a {type(leaf).__name__}, which may hold checks of its "
            "own; only tools of a FunctionToolset or of the agent itself are served"
        )
    else:
        try:
            # A copy: the tool receives (and may mutate) the original.
            arguments = copy.deepcopy({
                str(key): codec._argument_value(value, "a tool argument")
                for key, value in tool_args.items()
            })
        except codec.NotJSONRepresentable as exc:
            not_canonical = f"{exc.where} {exc.why}; it is not JSON-representable"
        except Exception as exc:  # noqa: BLE001 -- an odd argument object is a refusal
            not_canonical = f"the tool arguments could not be copied: {type(exc).__name__}"
    call_id = getattr(ctx, "tool_call_id", None)
    named = model_facing_name.get()
    tool_name = named[1] if named is not None and named[0] == call_id else name
    source = _function_of(leaf, name)
    if not hasattr(source, "__qualname__"):
        source = type(leaf)
    return AdkToolCall(
        tool_name=tool_name,
        arguments=arguments,
        not_canonical=not_canonical,
        function_call_id=call_id if isinstance(call_id, str) and call_id else None,
        mutation_class=classes.mutation_class_for(tool_name),
        tool_class=_base._class_name(leaf),
        qualname=f"{getattr(source, '__module__', 'unknown')}:{source.__qualname__}",
        long_running=False,
        tool_context=ctx,
    )


async def call_tool(
    leaf: Any, name: str, tool_args: Any, ctx: Any, tool: Any, classes: _base.AdkToolSeamPlugin
) -> Any:
    """Answer the call from the registered handler, or run it and tell the handler."""
    handler = _handler
    if (
        handler is None
        # The capability was passed twice: the inner one takes the call, once.
        or getattr(leaf, SEAM_MARKER, False)
        # Declared with ``record.tool``: a boundary of its own (ADR-0306 slice 1).
        or getattr(_function_of(leaf, name), "__novafabric_tool__", None) is not None
    ):
        return await leaf.call_tool(name, tool_args, ctx, tool)
    answer = handler.before(describe_call(leaf, name, tool_args, ctx, classes))
    if isinstance(answer, Served):
        return answer.value
    try:
        result = await leaf.call_tool(name, tool_args, ctx, tool)
    except BaseException as exc:
        handler.on_error(ctx, exc)
        raise
    handler.after(ctx, result)
    return result


#: The call in flight in this context; a variable of its own, so a tool of another
#: framework nested in this one never sees its entry.
_pending: ContextVar[_base._Pending | None] = ContextVar(
    "novafabric_pydantic_ai_tool_pending", default=None
)


class PydanticAiToolHook(AdkToolHook):
    """Capture sink for Pydantic AI tool calls; a built-in hook keyed on ``pydantic_ai``."""

    SURFACE_MARKER = codec.TOOL_SURFACE_PYDANTIC_AI_TOOL
    PROVIDER_SCHEME = "pydantic-ai"
    CALL_ID_EXT = CALL_ID_EXT
    CLASS_EXT = TOOL_CLASS_EXT
    SUBJECT = "Pydantic AI tool"
    FAILURE_REASON = FAILURE_REASON

    _get_handler = staticmethod(lambda: _get_handler())
    _set_handler = staticmethod(lambda handler: _set_handler(handler))
    _pending_var = staticmethod(lambda: _pending)
