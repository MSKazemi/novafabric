"""OpenAI Agents SDK function-tool seam (ADR-0306 slice 3, experimental).

Unlike Google ADK, the Agents SDK documents **no** way to skip a tool.
:func:`wrap_tools` therefore replaces ``FunctionTool.on_invoke_tool`` on a
*copy* of each tool with :class:`_SeamInvoker`. That is an undocumented seam
(``openai-agents`` 0.17.x): it was checked to be reached by ``Runner.run``,
``Runner.run_streamed``, parallel tool calls, ``Agent.clone`` and
``Agent.as_tool`` (ADR-0306 *OpenAI Agents precondition spike*), and
``needs_approval`` still interrupts a run before it. Because it is private SDK
surface, the seam fails safe:

* a tool whose ``on_invoke_tool`` is not callable is returned unchanged;
* around the SDK's own invoker the seam is a generated subclass of the SDK's
  invoker class (:func:`_seam_invoker`), so the SDK's ``isinstance`` checks --
  approval argument preparation for a callable ``needs_approval``,
  ``FunctionTool.__wrapped__`` -- answer as they would for the unwrapped tool;
* the invoker delegates to the SDK's own invoker for every attribute it does
  not define (``prepare_arguments``, the sync marker, ``__wrapped__`` lookups)
  and re-wraps itself when the SDK rebinds it to a copied tool;
* outside capture and replay no handler is registered and the invoker only
  forwards the call.

The registered handler is either the capture sink (:class:`OaiToolHook`, a
built-in capture hook, writing one ``transport: "python"`` record per call with
the ``record.tool`` codec) or the mocked-replay server
(``replay._oai_tool_server``), which answers *before* the tool body runs.

**Function tools that were not wrapped** are observed (ADR-0306 r3 amendment).
While capture or a mocked replay is active, :func:`install_observer` patches
the SDK's private helper that every run invokes a ``FunctionTool`` through,
``agents.tool._invoke_function_tool_with_metadata`` (and the copy
``agents.run_internal.tool_execution`` imported by name; checked against
``openai-agents`` 0.24.0 only -- not an SDK extension point; restored by
:func:`uninstall_observer`). A call whose invoker is not a seam copy reaches
the same handler with ``wrapped=False`` and mutation class ``unknown``: capture
records it (marked ``observed``), and mocked replay serves or refuses it like
a wrapped tool declared ``unknown``. The observer steps aside for seam copies
(they ask themselves) and ``record.tool`` functions. Agents used as tools
(``Agent.as_tool``) are observed since ADR-0306 r3c: served when recorded and
servable, their sub-run's calls consumed as covered; one whose sub-run has an
effect beyond its value (``on_stream``, ``hooks``, ``session``, a server-side
conversation, a nested approval) is recorded not servable
(:func:`agent_tool_option_obstacles`, :func:`agent_tool_run_pending`). A
release that renames the helper leaves unwrapped tools unobserved again (they
then run live in a replay).

Nothing here imports ``agents`` at module level: the module is importable, and
the capture hook installable, without it.
"""

from __future__ import annotations

import copy
import functools
import json
import logging
import sys
from collections.abc import Iterable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from novafabric.adapters import _adk_tool_seam as _base
from novafabric.adapters._adk_tool_seam import AdkToolCall, AdkToolHandler, AdkToolHook
from novafabric.capture import _tool_codec as codec
from novafabric.capture._locks import CaptureLock
from novafabric.capture.hooks._lifecycle import abandonment_safe

_log = logging.getLogger(__name__)

#: The model's ``call_id`` (``ToolContext.tool_call_id``). Feeds the replay
#: matcher's id tier.
CALL_ID_EXT = "io.novafabric.openai_agents_call_id"
#: ``module.qualname`` of the tool class, informational.
TOOL_CLASS_EXT = "io.novafabric.openai_agents_tool_class"

FAILURE_REASON = (
    "the tool raised: a recorded Agents SDK tool failure is not served -- the SDK "
    "either turns it into a model-visible error string (recorded as that string) "
    "or fails the run, and replay cannot reproduce the second faithfully"
)

#: Attribute marking an invoker as already wrapped (``wrap_tools`` is idempotent).
_MARKER = "__novafabric_oai_seam__"


class Served:
    """A replay answer: *value* is returned instead of running the tool.

    A wrapper object because a recorded ``None`` result is a valid answer and
    ``None`` already means "run the tool".
    """

    __slots__ = ("value",)

    def __init__(self, value: Any) -> None:
        self.value = value


@dataclass(frozen=True)
class OaiToolCall(AdkToolCall):
    """One Agents SDK tool call as the seam sees it (ADK's fields, plus ``wrapped``)."""

    #: ``False`` for a tool not passed through :func:`wrap_tools` (seen by the
    #: observer): recorded as ``observed``, gated as ``unknown``.
    wrapped: bool = True
    #: Why serving this ``Agent.as_tool`` call would drop an effect of its
    #: sub-run beyond the returned value (empty for any other tool, ADR-0306 r3c).
    agent_tool_obstacles: tuple[str, ...] = ()
    #: An ``Agent.as_tool`` call (the SDK's ``_is_agent_tool`` marker).
    agent_tool: bool = False


#: How an Agents SDK record was captured (``io.novafabric.openai_agents_tool_seam``).
SEAM_EXT = codec.OPENAI_AGENTS_SEAM_EXT
SEAM_WRAPPED = "wrap_tools"
SEAM_OBSERVED = "observed"
#: The mutation class of a tool that was not wrapped: nothing declared one.
OBSERVED_MUTATION_CLASS = "unknown"


#: The one global the invoker reads. ``None`` outside capture and replay.
_handler: AdkToolHandler | None = None


def _set_handler(handler: AdkToolHandler | None) -> AdkToolHandler | None:
    """Install *handler*; return the one it replaced."""
    global _handler
    previous, _handler = _handler, handler
    return previous


def _get_handler() -> AdkToolHandler | None:
    return _handler


def _function_tool_class() -> Any:
    try:
        from agents import FunctionTool
    except ImportError:
        return None
    return FunctionTool


def _wrapped_callable(tool: Any) -> Any:
    """The user's function behind a ``@function_tool``, if the SDK exposes it."""
    try:
        return tool.__wrapped__
    except Exception:  # noqa: BLE001 -- absent, or the invoker was replaced
        return None


#: ``Agent.as_tool`` options whose effect a served call would drop: a callback
#: fed the sub-run's events or lifecycle, a session the sub-run writes, a
#: server-side conversation it continues (``agents/agent.py`` ``as_tool``,
#: openai-agents 0.24.0; read from the closure of the SDK's ``_run_agent_impl``, or of the
#: original behind its wrapper on 0.28).
_AGENT_TOOL_EFFECT_OPTIONS: tuple[str, ...] = (
    "on_stream", "hooks", "session", "previous_response_id", "conversation_id",
)
_AGENT_TOOL_IMPL = "_run_agent_impl"
AGENT_TOOL_OPTIONS_UNKNOWN = (
    "an Agent.as_tool call whose options could not be read on this openai-agents "
    "version (the SDK's _run_agent_impl closure was not found): serving it could "
    "drop an on_stream / hooks / session effect of its sub-run"
)
AGENT_TOOL_INTERRUPTED = (
    "the Agent.as_tool sub-run paused for approval (nested interruptions) or resumed "
    "one: serving it would drop the paused state the parent run reads"
)


def is_agent_tool(tool: Any) -> bool:
    """An ``Agent.as_tool`` function tool (the SDK's own marker)."""
    return getattr(tool, "_is_agent_tool", False) is True


def _agent_tool_impl(tool: Any) -> Any:
    """The SDK's ``_run_agent_impl`` behind an agent tool's invoker, else ``None``."""
    invoker = getattr(tool, "on_invoke_tool", None)
    for _ in range(3):  # a seam copy wraps the SDK's failure-handling invoker
        if invoker is None:
            return None
        if getattr(invoker, "__name__", None) == _AGENT_TOOL_IMPL:
            return invoker
        nxt = getattr(invoker, "_invoke_tool_impl", None)
        invoker = nxt if nxt is not None else getattr(invoker, "_inner", None)
    return None


def _with_options(impl: Any) -> Any:
    """The callable whose closure holds the ``as_tool`` options.

    openai-agents 0.28 wraps ``_run_agent_impl`` in a context-manager decorator, so the
    callable the tool holds keeps only ``func`` and ``self``; the original, with the options
    in its closure, is its ``__wrapped__``. Follow ``__wrapped__`` (a few links at most)
    until the closure names every option; return the last callable if none does, so the
    caller fails closed as before.
    """
    for _ in range(4):
        code = getattr(impl, "__code__", None)
        if code is not None and all(n in code.co_freevars for n in _AGENT_TOOL_EFFECT_OPTIONS):
            return impl
        nxt = getattr(impl, "__wrapped__", None)
        if nxt is None:
            break
        impl = nxt
    return impl


def agent_tool_option_obstacles(tool: Any) -> tuple[str, ...]:
    """Why serving this agent tool's call would drop a sub-run effect (static
    options only); ``()`` when nothing does or *tool* is no agent tool. Fails
    closed: options that cannot be read are an obstacle."""
    if not is_agent_tool(tool):
        return ()
    impl = _with_options(_agent_tool_impl(tool))
    code = getattr(impl, "__code__", None)
    closure = getattr(impl, "__closure__", None)
    if code is None or closure is None:
        return (AGENT_TOOL_OPTIONS_UNKNOWN,)
    cells = dict(zip(code.co_freevars, closure))
    if not all(name in cells for name in _AGENT_TOOL_EFFECT_OPTIONS):
        return (AGENT_TOOL_OPTIONS_UNKNOWN,)
    out = []
    for name in _AGENT_TOOL_EFFECT_OPTIONS:
        try:
            value = cells[name].cell_contents
        except ValueError:  # an empty cell
            return (AGENT_TOOL_OPTIONS_UNKNOWN,)
        if value is not None:
            out.append(
                f"the Agent.as_tool call sets {name}: serving it would drop that "
                "effect of its sub-run"
            )
    return tuple(out)


def agent_tool_run_pending(context: Any) -> bool:
    """Whether the SDK holds a nested run result for this agent-tool call -- a
    sub-run that paused for approval, or one being resumed. Fails closed: ``True``
    when the SDK's private store cannot be read."""
    tool_call = getattr(context, "tool_call", None)
    if tool_call is None:
        return False
    try:
        from agents.agent_tool_state import (
            get_agent_tool_state_scope,
            peek_agent_tool_run_result,
        )

        scope = get_agent_tool_state_scope(context)
        return peek_agent_tool_run_result(tool_call, scope_id=scope) is not None
    except Exception:  # noqa: BLE001 -- an SDK without the store: assume the worst
        return True


def describe_call(
    tool: Any, func: Any, context: Any, arguments_json: Any, mutation_class: str,
    *, wrapped: bool = True,
) -> OaiToolCall:
    """Canonicalise one call (D6): the arguments are the JSON the model sent."""
    arguments: dict[str, Any] | None = None
    not_canonical: str | None = None
    try:
        parsed = json.loads(arguments_json) if arguments_json else {}
        if not isinstance(parsed, dict):
            raise codec.NotJSONRepresentable(
                "the tool arguments", f"are a {type(parsed).__name__}, not an object"
            )
        arguments = copy.deepcopy(codec.json_native(parsed, "the tool arguments"))
    except codec.NotJSONRepresentable as exc:
        not_canonical = f"{exc.where} {exc.why}; it is not JSON-representable"
    except (TypeError, ValueError):
        not_canonical = "the tool arguments are not valid JSON"
    except Exception as exc:  # noqa: BLE001 -- e.g. RecursionError on deeply nested JSON
        # The SDK's own invoker turns any parse failure into a ModelBehaviorError (a
        # model-visible error string by default); raising here, before it runs,
        # would crash a run that works without NovaFabric. A refusal, as in the
        # ADK and LangChain seams.
        not_canonical = f"the tool arguments could not be copied: {type(exc).__name__}"
    if func is not None and hasattr(func, "__qualname__"):
        qualname = f"{getattr(func, '__module__', 'unknown')}:{func.__qualname__}"
    else:
        qualname = f"{type(tool).__module__}:{type(tool).__qualname__}"
    raw_id = getattr(context, "tool_call_id", None)
    agent_tool = is_agent_tool(tool)
    obstacles = agent_tool_option_obstacles(tool)
    if agent_tool and agent_tool_run_pending(context):  # a resumed sub-run
        obstacles = (*obstacles, AGENT_TOOL_INTERRUPTED)
    return OaiToolCall(
        tool_name=str(getattr(tool, "name", None) or type(tool).__name__),
        arguments=arguments,
        not_canonical=not_canonical,
        function_call_id=raw_id if isinstance(raw_id, str) and raw_id else None,
        mutation_class=mutation_class,
        tool_class=f"{type(tool).__module__}.{type(tool).__qualname__}",
        qualname=qualname,
        long_running=False,
        tool_context=context,
        wrapped=wrapped,
        agent_tool_obstacles=obstacles,
        agent_tool=agent_tool,
    )


def _skip(func: Any) -> bool:
    """Step aside for a function already declared with ``record.tool``."""
    return func is not None and getattr(func, "__novafabric_tool__", None) is not None


class _SeamInvoker:
    """``FunctionTool.on_invoke_tool`` replacement that consults the handler."""

    def __init__(self, inner: Any, config: _Config, tool: Any, func: Any) -> None:
        self._inner = inner
        self._config = config
        self._tool = tool
        #: The user's function, read from the tool *before* its invoker was
        #: replaced (afterwards the SDK's ``__wrapped__`` raises unless the seam
        #: is the SDK-class subclass built by :func:`_seam_invoker`).
        self._func = func
        setattr(self, _MARKER, True)

    def __getattr__(self, name: str) -> Any:
        # Only reached for names this class lacks: ``prepare_arguments`` (approval
        # preparation), ``__agents_sync_function_tool__``, ...
        if name.startswith("__") and name.endswith("__") and name not in (
            "__agents_sync_function_tool__",
        ):
            raise AttributeError(name)
        return getattr(self._inner, name)

    def __agents_bind_function_tool__(self, function_tool: Any) -> Any:
        """The SDK rebinds the invoker when it copies a tool; keep the seam."""
        bind = getattr(self._inner, "__agents_bind_function_tool__", None)
        inner = bind(function_tool) if callable(bind) else self._inner
        if inner is self._inner:
            self._tool = function_tool
            return self
        seam = _seam_invoker(inner, self._config, function_tool, self._func)
        # None: the copy keeps the SDK's own invoker, so its approval checks hold.
        return inner if seam is None else seam

    @abandonment_safe
    async def __call__(self, context: Any, arguments_json: Any) -> Any:
        handler = _handler
        if handler is None or _skip(self._func):
            return await self._inner(context, arguments_json)
        call = describe_call(
            self._tool, self._func, context, arguments_json,
            self._config.mutation_class_for(str(getattr(self._tool, "name", "") or "")),
        )
        answer = handler.before(call)
        if isinstance(answer, Served):
            return answer.value
        try:
            result = await self._inner(context, arguments_json)
        except BaseException as exc:
            handler.on_error(context, exc)
            raise
        handler.after(context, result)
        return result


#: The SDK's own invoker class, by module and name (``agents.tool``, 0.24.0).
_SDK_INVOKER = ("agents.tool", "_FailureHandlingFunctionToolInvoker")
#: Generated seam classes, one per SDK invoker class.
_SDK_SEAM_CLASSES: dict[type, type] = {}
_SDK_SEAM_LOCK = CaptureLock()


def _sdk_seam_class(cls: type) -> type:
    """A subclass of the SDK invoker class *cls* with the seam's methods first."""
    with _SDK_SEAM_LOCK:
        seam_cls = _SDK_SEAM_CLASSES.get(cls)
        if seam_cls is None:
            seam_cls = type("_SeamInvoker", (_SeamInvoker, cls), {"__module__": __name__})
            _SDK_SEAM_CLASSES[cls] = seam_cls
        return seam_cls


def _seam_invoker(inner: Any, config: _Config, tool: Any, func: Any) -> _SeamInvoker | None:
    """The seam around *inner*, still an instance of the SDK's invoker class.

    The SDK decides by ``isinstance(on_invoke_tool, _FailureHandlingFunctionToolInvoker)``
    whether it may prepare a call's arguments for a callable ``needs_approval``
    (``util/_approvals.py``): only then does it check that validation leaves the
    arguments unchanged, and require approval when it does not or cannot tell
    (validators, coercion such as ``"5"`` to ``5``). A plain wrapper fails that check,
    so the policy saw the raw arguments and a call the unwrapped tool would pause for
    approval could run without it. The SDK also reads ``FunctionTool.__wrapped__``
    through the same check. So the seam around the SDK's own invoker is a generated
    subclass of that class carrying a copy of its state: the SDK's methods
    (``prepare_arguments``, ``_get_wrapped_callable``) work unchanged, the seam's
    ``__call__`` and rebinding come first, and the call still goes through *inner*.
    Any other invoker gets the plain :class:`_SeamInvoker`.

    Returns ``None`` -- leave the tool unwrapped -- when *inner* is an SDK invoker
    (or a subclass of one), the subclass cannot be built, and the tool has a
    callable ``needs_approval``: the plain seam would fail the SDK's check and
    re-open the gap above, so approval wins over capture. When the observer of
    unwrapped function tools is installed, it still sees the call.
    """
    cls = type(inner)
    if not _is_sdk_invoker(cls):
        return _SeamInvoker(inner, config, tool, func)
    if isinstance(getattr(inner, "__dict__", None), dict):
        try:
            seam: _SeamInvoker = object.__new__(_sdk_seam_class(cls))
            seam.__dict__.update(vars(inner))
            _SeamInvoker.__init__(seam, inner, config, tool, func)
            return seam
        except Exception:  # noqa: BLE001 -- fail safe, below
            _log.warning(
                "novafabric: could not build the Agents SDK seam as a subclass of the "
                "SDK invoker",
                exc_info=True,
            )
    if callable(getattr(tool, "needs_approval", None)):
        _log.warning(
            "novafabric: Agents SDK tool %r left unwrapped so its callable "
            "needs_approval keeps the SDK's argument checks; its calls are not "
            "routed through the seam",
            str(getattr(tool, "name", "") or ""),
        )
        return None
    return _SeamInvoker(inner, config, tool, func)


def _is_sdk_invoker(cls: type) -> bool:
    """Whether *cls* is the SDK's invoker class or a subclass of it (by name, no import)."""
    return any(
        (getattr(base, "__module__", None), getattr(base, "__name__", None)) == _SDK_INVOKER
        for base in getattr(cls, "__mro__", (cls,))
    )


class _Config:
    def __init__(
        self, mutation_classes: Mapping[str, str] | None, default_mutation_class: str
    ) -> None:
        self.classes = dict(mutation_classes or {})
        for tool_name, value in [*self.classes.items(), ("<default>", default_mutation_class)]:
            if value not in codec.MUTATION_CLASSES:
                raise ValueError(
                    f"mutation class for {tool_name!r} must be one of "
                    f"{codec.MUTATION_CLASSES}, got {value!r}"
                )
        self.default = default_mutation_class

    def mutation_class_for(self, tool_name: str) -> str:
        return self.classes.get(tool_name, self.default)


def wrap_tools(
    tools: Iterable[Any],
    mutation_classes: Mapping[str, str] | None = None,
    default_mutation_class: str = "unknown",
) -> list[Any]:
    """Return *tools* with every ``FunctionTool`` routed through the seam.

    Each wrapped tool is a **copy**; the originals are not touched. Tools that
    are not ``FunctionTool`` instances (hosted tools, MCP servers, ...), tools
    already wrapped, tools whose ``on_invoke_tool`` is not callable, and tools
    with a callable ``needs_approval`` the seam cannot wrap without losing the
    SDK's approval checks (see :func:`_seam_invoker`) are returned as they are,
    and keep running live in a replay.

    ``mutation_classes`` maps a tool name to one of ``codec.MUTATION_CLASSES``
    (declared in the workload's own code, never read from a capsule); the
    default is ``"unknown"``, the most restrictive class.
    """
    config = _Config(mutation_classes, default_mutation_class)
    function_tool = _function_tool_class()
    out: list[Any] = []
    for tool in tools:
        invoker = getattr(tool, "on_invoke_tool", None)
        if (
            function_tool is None
            or not isinstance(tool, function_tool)
            or not callable(invoker)
            or getattr(invoker, _MARKER, False)
        ):
            out.append(tool)
            continue
        wrapped = copy.copy(tool)
        func = _wrapped_callable(wrapped)
        seam = _seam_invoker(wrapped.on_invoke_tool, config, wrapped, func)
        if seam is None:
            out.append(tool)  # see _seam_invoker: approval checks over capture
            continue
        wrapped.on_invoke_tool = seam
        out.append(wrapped)
    return out


# ── observer: function tools that were not wrapped ───────────────────────────

#: Modules holding a reference to the SDK's function-tool invocation helper:
#: ``agents.tool`` defines it, ``agents.run_internal.tool_execution`` imports it
#: by name (``invoke_function_tool``, used by realtime sessions, looks it up in
#: ``agents.tool`` at call time). Checked against openai-agents 0.24.0.
_INVOKE_HELPER = "_invoke_function_tool_with_metadata"
_INVOKE_MODULES = ("agents.tool", "agents.run_internal.tool_execution")
#: Imported last of the two; the post-import hook patches both after it runs.
_TRIGGER_MODULE = "agents.run_internal.tool_execution"
#: Attribute marking the observer's replacement helper.
_OBSERVER_MARKER = "__novafabric_oai_observer__"

_OBSERVER_LOCK = CaptureLock()
_observer_users = 0
#: The helper the observer replaced (one function, bound in several modules).
_observer_original: Any = None


def _observer_skip(tool: Any) -> bool:
    """Whether the observer leaves this call alone (the seam or another surface
    owns it): a seam copy or a ``record.tool`` function. An agent used as a tool
    (``Agent.as_tool``) is observed since ADR-0306 r3c: served when recorded,
    its sub-run's calls consumed as covered."""
    invoker = getattr(tool, "on_invoke_tool", None)
    if getattr(invoker, _MARKER, False):
        return True
    return _skip(_wrapped_callable(tool))


def _observing(original: Any) -> Any:
    """The helper, asking the handler about every unwrapped function-tool call."""

    @functools.wraps(original)
    @abandonment_safe
    async def invoke(*args: Any, **kwargs: Any) -> Any:
        handler = _handler
        tool = kwargs.get("function_tool")
        context = kwargs.get("context")
        if handler is None or tool is None or args or _observer_skip(tool):
            return await original(*args, **kwargs)
        call = describe_call(
            tool, _wrapped_callable(tool), context, kwargs.get("arguments"),
            OBSERVED_MUTATION_CLASS, wrapped=False,
        )
        answer = handler.before(call)
        if isinstance(answer, Served):
            # The helper's own result type, built the way it builds a normal one.
            result_cls = getattr(sys.modules.get("agents.tool"), "_FunctionToolInvocationResult")
            return result_cls(answer.value)
        try:
            result = await original(*args, **kwargs)
        except BaseException as exc:
            handler.on_error(context, exc)
            raise
        handler.after(context, getattr(result, "output", result))
        return result

    setattr(invoke, _OBSERVER_MARKER, True)
    return invoke


def _patch_invoke(_module: Any = None) -> None:
    """Replace the helper in every loaded module that holds it (idempotent)."""
    global _observer_original
    with _OBSERVER_LOCK:
        if _observer_users <= 0:
            return
        defining = sys.modules.get(_INVOKE_MODULES[0])
        current = getattr(defining, _INVOKE_HELPER, None)
        if not callable(current):
            _log.warning(
                "novafabric: agents.tool.%s not found; OpenAI Agents function tools "
                "not passed through wrap_tools are not observed (they run live in a "
                "mocked replay)", _INVOKE_HELPER,
            )
            return
        if _observer_original is None:
            original = getattr(current, "__wrapped__", current) if getattr(
                current, _OBSERVER_MARKER, False
            ) else current
            _observer_original = original
        replacement = _observing(_observer_original)
        for name in _INVOKE_MODULES:
            module = sys.modules.get(name)
            if module is None:
                continue
            value = getattr(module, _INVOKE_HELPER, None)
            if value is _observer_original or getattr(value, _OBSERVER_MARKER, False):
                setattr(module, _INVOKE_HELPER, replacement)


def install_observer() -> None:
    """Observe every Agents SDK function-tool call that is not a seam copy.

    Reference-counted (capture and replay may both ask). Never imports
    ``agents``: patched now if the SDK is loaded, otherwise when the workload
    imports it (a one-shot post-import hook).
    """
    global _observer_users
    with _OBSERVER_LOCK:
        _observer_users += 1
        if _observer_users > 1:
            return
    if _TRIGGER_MODULE in sys.modules:
        _patch_invoke()
        return
    from novafabric.capture.hooks._deferred import register_post_import_hook

    register_post_import_hook(_TRIGGER_MODULE, _patch_invoke)


def uninstall_observer() -> None:
    """Drop one :func:`install_observer`; the last one restores the helper."""
    global _observer_users, _observer_original
    with _OBSERVER_LOCK:
        if _observer_users <= 0:
            return
        _observer_users -= 1
        if _observer_users or _observer_original is None:
            return
        for name in _INVOKE_MODULES:
            module = sys.modules.get(name)
            if module is not None and getattr(
                getattr(module, _INVOKE_HELPER, None), _OBSERVER_MARKER, False
            ):
                setattr(module, _INVOKE_HELPER, _observer_original)
        _observer_original = None


# ── capture ──────────────────────────────────────────────────────────────────

#: The call in flight in this context. A separate variable from ADK's, so an
#: ADK tool nested in an Agents tool (or the reverse) never sees the other's entry.
_pending: ContextVar[_base._Pending | None] = ContextVar(
    "novafabric_oai_tool_pending", default=None
)


class OaiToolHook(AdkToolHook):
    """Capture sink for Agents SDK tool calls; a built-in hook keyed on ``agents``.

    Installing it imports nothing from the SDK. It never displaces a replay
    server (see :class:`AdkToolHook`).
    """

    SURFACE_MARKER = codec.TOOL_SURFACE_OPENAI_AGENTS_TOOL
    PROVIDER_SCHEME = "openai-agents"
    CALL_ID_EXT = CALL_ID_EXT
    CLASS_EXT = TOOL_CLASS_EXT
    SUBJECT = "Agents SDK tool"
    FAILURE_REASON = FAILURE_REASON

    _get_handler = staticmethod(lambda: _get_handler())
    _set_handler = staticmethod(lambda handler: _set_handler(handler))
    _pending_var = staticmethod(lambda: _pending)

    def install(self) -> None:
        super().install()
        if self._installed:
            # Function tools the workload never passed through wrap_tools too.
            install_observer()

    def uninstall(self) -> None:
        if self._installed:
            uninstall_observer()
        super().uninstall()

    def build_record(
        self, pending: _base._Pending, nested: int, *,
        value: Any = None, error: BaseException | None = None,
    ) -> dict[str, Any]:
        record = super().build_record(pending, nested, value=value, error=error)
        ext = record["extensions"]
        # Observed records follow the wrapped records' payload and codec rules
        # and are served alike (ADR-0306 r3 amendment).
        ext[SEAM_EXT] = SEAM_WRAPPED if getattr(pending.call, "wrapped", True) else SEAM_OBSERVED
        # ADR-0306 r3c: an Agent.as_tool call is served only when its returned
        # value is all its sub-run did that the workload can see.
        obstacles = list(getattr(pending.call, "agent_tool_obstacles", ()))
        if (
            getattr(pending.call, "agent_tool", False)
            and AGENT_TOOL_INTERRUPTED not in obstacles
            and agent_tool_run_pending(pending.call.tool_context)  # a paused sub-run
        ):
            obstacles.append(AGENT_TOOL_INTERRUPTED)
        if obstacles:
            reasons = [ext.get(codec.NOT_SERVABLE_REASON_EXT), *obstacles]
            ext[codec.RESULT_CODEC_EXT] = codec.CODEC_NOT_SERVABLE
            ext[codec.NOT_SERVABLE_REASON_EXT] = "; ".join(r for r in reasons if r)
        return record
