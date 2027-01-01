"""Public façade for emitting extended capture events (ADR-0209 P1, experimental).

``novafabric.capture.record`` is the stable, documented entry point through
which user code and framework adapters emit the extended capture events
defined by ADR-0082 into whatever run is currently being captured:

.. code-block:: python

    from novafabric.capture import record

    record.file_event(operation="write", path="out/report.md", size_bytes=1024)
    record.guardrail(guardrail_name="pii-filter", outcome="blocked")
    record.evaluator(evaluator_name="answer-relevance", score=0.91)

Contract (normative in ``the private design/spec/extended-event-wiring-v0.md``):

- Every function resolves the current :class:`~novafabric.capture.event_recorder.EventRecorder`
  singleton **per call**. With no active capture run, each call is a silent
  no-op returning ``None`` — instrumented library code runs unchanged outside
  capture.
- With an active run, the event is appended to the run's dedicated JSONL
  stream. Recording is fail-open and thread-safe (delegated to
  :class:`EventRecorder`); a bookkeeping failure never reaches caller code.
- Signatures mirror ``EventRecorder.record_*`` minus ``run_id``/``capsule_id``,
  which are owned and injected by the active run.
- The façade passes caller-supplied payload fields through at every capture
  level (the caller owns their data); everything lands in streams covered by
  the secret scanner (ADR-0209 D5). The *default-path wirings* — including
  :func:`wrap_retriever` — populate payload-bearing fields only at
  ``forensic``/``air_gapped`` capture level (ADR-0021 §4).

:func:`tool` (ADR-0306 slice 1, **experimental**) declares a Python function as a
tool boundary: under capture each call is recorded in ``tool-calls.jsonl``
(``transport: "python"``), and a mocked replay serves the recorded result
instead of running the body. Arguments and results are recorded only when the
capture level permits payloads (``forensic``/``air_gapped``) -- otherwise the
record carries digests only and replay refuses it with a re-capture hint.

``network_event`` and ``human_approval`` are deliberately **not** exposed:
both streams already have owning producers (the wire-level hooks and
``nova seal-propose`` respectively), and a second public entry point would
invite double-recording.
"""
from __future__ import annotations

import asyncio
import functools
import hashlib
import inspect
import json
import logging
import os
import re
import stat
import time
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Protocol, TypeVar, cast, overload

from novafabric.capture._content_policy import withholds_content
from novafabric.capture._content_projection import NOT_RECORDED_TEXT, WITHHELD_TEXT
from novafabric.capture._hold import (
    DEFAULT_TIMEOUT_S,
    Gate,
    HoldPolicy,
    HoldRequest,
    ToolDeniedError,
)
from novafabric.capture._tool_codec import MUTATION_CLASSES
from novafabric.capture.event_recorder import get_current_recorder, get_current_writer
from novafabric.capture.run_settings import run_settings
from novafabric.capture.secrets import cut_after_redaction, redact_secrets_in_text
from novafabric.policies.capture_level import PAYLOAD_LEVELS

__all__ = [
    "active",
    "file_event",
    "gateway_receipt",
    "state_transition",
    "memory_operation",
    "guardrail",
    "evaluator",
    "reranker",
    "vector_retrieval",
    "wrap_retriever",
    "tool",
    "asset",
    "skill",
    "external_prompt",
    "HoldRequest",
    "ToolDeniedError",
]

logger = logging.getLogger(__name__)

_R = TypeVar("_R", bound=Sequence[Any])
_F = TypeVar("_F", bound=Callable[..., Any])

#: Upper bound on per-document ``content`` captured by :func:`wrap_retriever`
#: at forensic/air_gapped level — keeps per-event size bounded (ADR-0021).
_MAX_DOC_CONTENT_CHARS = 4096

#: Larger than any skill file; bounds what :func:`skill` reads into memory.
_MAX_SKILL_BYTES = 1024 * 1024

#: A prompt in the MLflow Prompt Registry, by version or by alias.
_MLFLOW_PROMPT_URI = re.compile(
    r"prompts:/(?P<name>[^/@:\s]{1,256})"
    r"(?:/(?P<version>[0-9]{1,18})|@(?P<alias>[^/@:\s]{1,256}))"
)
#: A prompt of a Langfuse project, by version or by label. Langfuse has no URI of its own.
_LANGFUSE_PROMPT_REF = re.compile(
    r"langfuse-prompt:(?P<name>[^@:\x00-\x1f\x7f]{1,256})@(?P<selector>[A-Za-z0-9_.-]{1,64})"
)
#: A registry is a short name, never a URI: a URI can hold credentials and host names.
_REGISTRY_NAME = re.compile(r"[A-Za-z0-9_.-]{1,64}")


def active() -> bool:
    """Return ``True`` iff a capture run is currently receiving events."""
    return get_current_recorder() is not None


def _payloads_enabled(writer: Any = None) -> bool:
    """True when the run's capture level permits payload-bearing fields (D5.2).

    The level is the one *writer*'s run (else the current run) started with.

    Default-path wirings (adapters, :func:`wrap_retriever`) consult this;
    at ``minimal``/``standard`` they emit structure, digests, counts, names,
    scores, and timings only. Never raises.
    """
    try:
        level = run_settings(writer).level
    except Exception:  # pragma: no cover — defensive; run_settings does not raise
        return False
    return level in PAYLOAD_LEVELS


def _error_message(message: str, writer: Any = None) -> str:
    """*message* at a payload capture level, else a placeholder.

    Exception text can quote prompts or tool data; the ``error.type`` recorded
    beside it still says what failed. A content policy that withholds content
    withholds it at every level. Never raises.
    """
    if withholds_content(writer):
        return WITHHELD_TEXT
    return message if _payloads_enabled(writer) else NOT_RECORDED_TEXT


def file_event(
    operation: str,
    path: str,
    *,
    size_bytes: int | None = None,
    success: bool = True,
    error: str | None = None,
    agent_id: str | None = None,
) -> None:
    """Record one file I/O operation into ``file_events.jsonl``.

    Façade-only: no automatic file-I/O capture exists (no file hook is
    installed by NovaFabric — future design, ADR-0209 D4).
    """
    recorder = get_current_recorder()
    if recorder is not None:
        recorder.record_file_event(
            operation=operation,
            path=path,
            size_bytes=size_bytes,
            success=success,
            error=error,
            agent_id=agent_id,
        )


def state_transition(
    step_index: int,
    state_digest_before: str,
    state_digest_after: str,
    *,
    agent_id: str | None = None,
    state_before: dict[str, Any] | None = None,
    state_after: dict[str, Any] | None = None,
) -> None:
    """Record one agent-step state transition into ``state_transitions.jsonl``."""
    recorder = get_current_recorder()
    if recorder is not None:
        recorder.record_state_transition(
            step_index=step_index,
            state_digest_before=state_digest_before,
            state_digest_after=state_digest_after,
            agent_id=agent_id,
            state_before=state_before,
            state_after=state_after,
        )


def memory_operation(
    operation: str,
    memory_key: str,
    *,
    relevance_score: float | None = None,
    freshness_seconds: float | None = None,
    agent_id: str | None = None,
    value: object | None = None,
    origin_run_id: str | None = None,
    origin_memory_key: str | None = None,
    origin_timestamp_utc: str | None = None,
) -> None:
    """Record one memory read/write into ``memory_operations.jsonl``.

    The ``origin_*`` fields feed the ADR-0143 memory-provenance lineage
    consumer (``novafabric.lineage.memory``) — recorded as a claim, not fact.
    """
    recorder = get_current_recorder()
    if recorder is not None:
        recorder.record_memory_operation(
            operation=operation,
            memory_key=memory_key,
            relevance_score=relevance_score,
            freshness_seconds=freshness_seconds,
            agent_id=agent_id,
            value=value,
            origin_run_id=origin_run_id,
            origin_memory_key=origin_memory_key,
            origin_timestamp_utc=origin_timestamp_utc,
        )


def guardrail(
    guardrail_name: str,
    outcome: str,
    *,
    category: str | None = None,
    score: float | None = None,
    agent_id: str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    """Record one guardrail evaluation into ``guardrail_events.jsonl``."""
    recorder = get_current_recorder()
    if recorder is not None:
        recorder.record_guardrail(
            guardrail_name=guardrail_name,
            outcome=outcome,
            category=category,
            score=score,
            agent_id=agent_id,
            details=details,
        )


def evaluator(
    evaluator_name: str,
    *,
    score: float | None = None,
    label: str | None = None,
    passed: bool | None = None,
    dataset_id: str | None = None,
    agent_id: str | None = None,
    rationale: str | None = None,
) -> None:
    """Record one in-trace evaluator result into ``evaluator_events.jsonl``."""
    recorder = get_current_recorder()
    if recorder is not None:
        recorder.record_evaluator(
            evaluator_name=evaluator_name,
            score=score,
            label=label,
            passed=passed,
            dataset_id=dataset_id,
            agent_id=agent_id,
            rationale=rationale,
        )


def reranker(
    reranker_model: str,
    *,
    input_count: int | None = None,
    output_count: int | None = None,
    documents: list[Any] | None = None,
    agent_id: str | None = None,
) -> None:
    """Record one reranker application into ``reranker_events.jsonl``."""
    recorder = get_current_recorder()
    if recorder is not None:
        recorder.record_reranker(
            reranker_model=reranker_model,
            input_count=input_count,
            output_count=output_count,
            documents=documents,
            agent_id=agent_id,
        )


def vector_retrieval(
    vector_store: str,
    *,
    phase: str = "completed",
    operation: str = "query",
    collection: str | None = None,
    top_k: int | None = None,
    returned_count: int | None = None,
    duration_ms: float | None = None,
    error: str | None = None,
    documents: list[Any] | None = None,
    agent_id: str | None = None,
) -> None:
    """Record one vector-store retrieval span into ``vector_retrievals.jsonl``.

    ``phase`` selects the event type: ``"started"``, ``"completed"`` (default),
    or ``"failed"``.
    """
    recorder = get_current_recorder()
    if recorder is not None:
        recorder.record_vector_retrieval(
            vector_store=vector_store,
            phase=phase,
            operation=operation,
            collection=collection,
            top_k=top_k,
            returned_count=returned_count,
            duration_ms=duration_ms,
            error=error,
            documents=documents,
            agent_id=agent_id,
        )


def gateway_receipt(
    configured: Mapping[str, Any],
    *,
    observations: Sequence[Mapping[str, Any]] = (),
    usage: Sequence[Mapping[str, Any]] = (),
    cost: Sequence[Mapping[str, Any]] = (),
    latency: Sequence[Mapping[str, Any]] = (),
    model_call_id: str | None = None,
) -> None:
    """Record one AI gateway route receipt into ``gateway_receipts.jsonl`` (experimental).

    *configured* is what the client was set to call; the rest is what was reported,
    each entry with its source (:mod:`novafabric.provenance.gateway_receipt`). Leave
    out what nobody reported. A receipt holds identifiers and numbers only, so it is
    the same at every capture level.
    """
    recorder = get_current_recorder()
    if recorder is None:
        return
    receipt: dict[str, Any] = {"configured": configured}
    for name, entries in (
        ("observations", observations),
        ("usage", usage),
        ("cost", cost),
        ("latency", latency),
    ):
        if entries:
            receipt[name] = entries
    if model_call_id is not None:
        receipt["model_call_id"] = model_call_id
    recorder.record_gateway_receipt(receipt)


def _documents_from(result: Any) -> list[dict[str, Any]]:
    """Best-effort ``RetrievedDocument`` payloads from a retriever result.

    Used by :func:`wrap_retriever` only at forensic/air_gapped level. Reads
    common id/content shapes (dicts, LangChain ``Document.page_content``,
    DSPy ``long_text``); anything unrecognized keeps a positional id with no
    content. Only a re-iterable collection is read; an iterator or generator
    result is left for the caller and yields no documents. Never raises.
    """
    id_keys = ("document_id", "id")
    content_keys = ("page_content", "content", "text", "long_text")

    def _first_str(get: Callable[[str], Any], keys: tuple[str, ...]) -> str | None:
        for key in keys:
            value = get(key)
            if isinstance(value, str) and value:
                return value
        return None

    docs: list[dict[str, Any]] = []
    if not isinstance(result, Collection) or isinstance(result, (str, bytes)):
        # An iterator or generator can be read once, and that read belongs to the
        # caller: consuming it here returned an empty result (capture-runners-08).
        return docs
    try:
        items = list(result)
    except Exception:  # noqa: BLE001 -- capture must never block the workload
        logger.debug("record.wrap_retriever: the result could not be listed")
        return docs
    for i, item in enumerate(items):
        doc_id: str | None = None
        content: str | None = None
        # A document's properties are user code (a lazy load can raise): the
        # retrieval already succeeded, so such a document keeps only its position.
        try:
            if isinstance(item, str):
                content = item
            elif isinstance(item, dict):
                doc_id = _first_str(item.get, id_keys)
                content = _first_str(item.get, content_keys)
            else:
                def _attr_get(key: str, _obj: Any = item) -> Any:
                    return getattr(_obj, key, None)

                doc_id = _first_str(_attr_get, id_keys)
                content = _first_str(_attr_get, content_keys)
        except Exception:  # noqa: BLE001 -- capture must never block the workload
            logger.debug("record.wrap_retriever: document %d could not be read", i)
        docs.append({
            "document_id": doc_id or f"doc-{i}",
            "content": cut_after_redaction(content, _MAX_DOC_CONTENT_CHARS) if content else None,
        })
    return docs


def _retrieval_error(exc: BaseException) -> str:
    """The ``error`` of a ``VectorRetrievalFailed`` event. Never raises.

    The exception type always; its message only when payloads are enabled
    (``forensic``/``air_gapped``), as :func:`tool` does: a retriever's message
    may quote the query. Below that level, and in a run whose content policy withholds
    content, the type alone is recorded.
    """
    kind = type(exc).__name__
    if not _payloads_enabled() or withholds_content(get_current_writer()):
        return kind
    try:
        message = str(exc)
    except Exception:  # noqa: BLE001 -- a hostile __str__ must not reach the workload
        return kind
    return f"{kind}: {message}" if message else kind


def wrap_retriever(
    fn: Callable[..., _R],
    *,
    vector_store: str,
    collection: str | None = None,
    operation: str = "query",
) -> Callable[..., _R]:
    """Wrap a callable retriever so each call is recorded as a retrieval span.

    Emits ``VectorRetrievalStarted`` before the call, ``…Completed`` (with
    ``returned_count`` and ``duration_ms``) on return, and ``…Failed`` (with
    ``error``: the exception type, plus its message at ``forensic``/
    ``air_gapped`` only) on exception — then re-raises. By default only counts,
    timings and the exception type are recorded; retrieved document payloads
    and exception messages are included only at ``forensic``/``air_gapped``
    capture level (ADR-0209 D5.2).

    A coroutine that *fn* returns (an async retriever) is recorded when it is
    awaited: ``completed`` or ``failed`` then, not when it is made. Another
    awaitable, or an async generator, is returned as it is and only ``started``
    is recorded. Outside a capture run the wrapper adds one no-op call per phase
    and nothing else.

    Usage (LangChain retriever / DSPy Retrieve)::

        search = record.wrap_retriever(
            retriever.invoke, vector_store="qdrant", collection="docs")
        docs = search("what changed in v0.63?")
    """

    def _failed(exc: BaseException, t0: float) -> None:
        vector_retrieval(
            vector_store, phase="failed", operation=operation,
            collection=collection,
            duration_ms=(time.monotonic() - t0) * 1000.0,
            error=_retrieval_error(exc),
        )

    def _completed(result: Any, t0: float) -> None:
        duration_ms = (time.monotonic() - t0) * 1000.0
        try:
            returned_count: int | None = len(result)
        except Exception:
            # A result without a length is recorded with its count unknown (null).
            returned_count = None
        documents = _documents_from(result) if _payloads_enabled() else None
        vector_retrieval(
            vector_store, phase="completed", operation=operation,
            collection=collection,
            returned_count=returned_count,
            duration_ms=duration_ms,
            documents=documents,
        )

    async def _when_awaited(pending: Any) -> Any:
        t0 = time.monotonic()
        try:
            result = await pending
        except (Exception, asyncio.CancelledError) as exc:
            _failed(exc, t0)
            raise
        _completed(result, t0)
        return result

    @functools.wraps(fn)
    def _instrumented(*args: Any, **kwargs: Any) -> _R:
        vector_retrieval(
            vector_store, phase="started", operation=operation,
            collection=collection,
        )
        t0 = time.monotonic()
        try:
            result = fn(*args, **kwargs)
        except Exception as exc:
            _failed(exc, t0)
            raise
        if inspect.iscoroutine(result):
            return cast("_R", _when_awaited(result))
        # Nothing has been retrieved yet, and how it ends cannot be seen from here.
        if not (inspect.isawaitable(result) or inspect.isasyncgen(result)):
            _completed(result, t0)
        return result

    return _instrumented


# ── record.tool (ADR-0306 slice 1, experimental) ─────────────────────────────

_MUTATION_CLASSES = MUTATION_CLASSES


@dataclass(frozen=True)
class ToolSpec:
    """What :func:`tool` knows about one decorated function."""

    name: str
    module: str
    qualname: str
    mutation_class: str
    version: str
    ignore: frozenset[str]
    signature: inspect.Signature
    #: A decorator under ``record.tool`` may complete the arguments, so *signature* need
    #: not be what Python binds a call to.
    may_be_completed: bool = False


def _may_be_completed(func: Callable[..., Any]) -> bool:
    """False for a function whose signature is its own: Python refuses a call that does
    not fit it before any of the function's code runs."""
    while True:
        func = getattr(func, "__func__", func)  # a bound method
        # ``inspect.signature`` follows these on a partial too, so every layer is asked.
        if hasattr(func, "__wrapped__") or hasattr(func, "__signature__"):
            return True
        if not isinstance(func, functools.partial):
            return not inspect.isfunction(func)
        func = func.func


class ToolHandler(Protocol):
    """A capture sink or a replay server for decorated calls (internal)."""

    def call(
        self, spec: ToolSpec, fn: Callable[..., Any],
        args: tuple[Any, ...], kwargs: dict[str, Any],
    ) -> Any: ...

    async def call_async(
        self, spec: ToolSpec, fn: Callable[..., Any],
        args: tuple[Any, ...], kwargs: dict[str, Any],
    ) -> Any: ...


#: The one global a decorated call reads. ``None`` outside capture and replay;
#: set by ``hooks._python_tool.PythonToolHook`` (capture) or the replay
#: ``MockToolDispatcher`` (mocked replay).
_tool_handler: ToolHandler | None = None


def _set_tool_handler(handler: ToolHandler | None) -> ToolHandler | None:
    """Install *handler* for decorated calls; return the one it replaced."""
    global _tool_handler
    previous, _tool_handler = _tool_handler, handler
    return previous


def _get_tool_handler() -> ToolHandler | None:
    return _tool_handler


@overload
def tool(fn: _F, /) -> _F: ...


@overload
def tool(
    *,
    name: str | None = None,
    mutation_class: str = "unknown",
    version: str | None = None,
    ignore: Sequence[str] = (),
    hold: Callable[[HoldRequest], bool] | None = None,
    hold_timeout_s: float | None = None,
    hold_fail_closed: bool = False,
) -> Callable[[_F], _F]: ...


def tool(
    fn: Callable[..., Any] | None = None,
    /,
    *,
    name: str | None = None,
    mutation_class: str = "unknown",
    version: str | None = None,
    ignore: Sequence[str] = (),
    hold: Callable[[HoldRequest], bool] | None = None,
    hold_timeout_s: float | None = None,
    hold_fail_closed: bool = False,
) -> Any:
    """Declare a Python function as a replayable tool boundary (ADR-0306, experimental).

    .. code-block:: python

        from novafabric.capture import record

        @record.tool(mutation_class="external-side-effect", ignore=("ctx",))
        def send_invoice(ctx, customer_id: str, amount_cents: int) -> dict: ...

        @record.tool  # name = fn.__name__, mutation_class = "unknown"
        async def lookup_order(order_id: str) -> dict: ...

    * **Outside capture and replay** the wrapper makes one global read and calls
      the function -- nothing is recorded anywhere.
    * **Under** ``nova capture`` the body runs and one ``tool-calls.jsonl``
      record (``transport: "python"``) is written; exceptions propagate
      unchanged. Arguments and the result are kept only at the ``forensic`` /
      ``air_gapped`` capture level (``NOVA_CAPTURE_LEVEL``); otherwise only
      digests are kept and the record is not servable.
    * **Under mocked** ``nova replay`` the recorded result is returned *before*
      the body runs, matched by name and canonical arguments (bound to the
      signature, defaults applied, ``ignore`` names dropped). An unmatched or
      unservable call raises a ``ReplayDivergenceError`` instead of running.

    Results are served only if JSON-native (``dict``, ``list``, ``str``,
    numbers, ``bool``, ``None``) and at most 1 MiB
    (``NOVAFABRIC_TOOL_RESULT_MAX_BYTES``). Methods need ``ignore=("self",)``.
    Generator functions are rejected: streamed tool output is out of scope.

    **Hold (experimental, off unless** ``hold=`` **is passed).** Before the body
    would run -- with or without capture -- ``hold(HoldRequest)`` is asked and
    waited for up to ``hold_timeout_s`` (default 60). ``True`` runs it, ``False``
    raises :class:`ToolDeniedError`. A timeout, an exception or any other answer
    runs it anyway unless ``hold_fail_closed=True``. A captured record carries
    the outcome under ``io.novafabric.hold*`` extension keys. A result served by
    mocked replay runs no body and asks nothing.
    """
    if mutation_class not in _MUTATION_CLASSES:
        raise ValueError(
            f"record.tool: mutation_class must be one of {_MUTATION_CLASSES}, "
            f"got {mutation_class!r}"
        )
    if isinstance(ignore, str):
        raise TypeError("record.tool: ignore must be a sequence of names, not a str")

    if hold is None and (hold_timeout_s is not None or hold_fail_closed):
        # Otherwise a caller could believe a tool is gated when it is not.
        raise ValueError("record.tool: hold_timeout_s / hold_fail_closed need hold=")
    policy = None
    if hold is not None:
        timeout_s = DEFAULT_TIMEOUT_S if hold_timeout_s is None else hold_timeout_s
        policy = HoldPolicy(hold, timeout_s, hold_fail_closed)

    def decorate(func: Callable[..., Any]) -> Callable[..., Any]:
        if inspect.isgeneratorfunction(func) or inspect.isasyncgenfunction(func):
            raise TypeError(
                f"record.tool cannot wrap the generator function "
                f"{getattr(func, '__qualname__', func)!r}: streamed tool output is "
                "out of scope (ADR-0306 D2)"
            )
        if not callable(func):
            raise TypeError(f"record.tool expects a function, got {func!r}")
        signature = inspect.signature(func)
        unknown = [n for n in ignore if n not in signature.parameters]
        if unknown:
            raise ValueError(
                f"record.tool: ignore names {unknown} are not parameters of "
                f"{getattr(func, '__qualname__', func)!r}"
            )
        spec = ToolSpec(
            name=str(name or getattr(func, "__name__", None) or "tool"),
            module=str(getattr(func, "__module__", None) or "unknown"),
            qualname=str(getattr(func, "__qualname__", None) or getattr(func, "__name__", "")),
            mutation_class=mutation_class,
            version=version or "unknown",
            ignore=frozenset(ignore),
            signature=signature,
            may_be_completed=_may_be_completed(func),
        )
        def gate(args: tuple[Any, ...], kwargs: dict[str, Any]) -> Gate | None:
            # No check that the call binds: the signature follows ``__wrapped__``, so a
            # call an inner decorator completes would fail it and run unasked.
            if policy is None:
                return None
            return Gate(policy, func, spec.name, spec.version, spec.mutation_class)

        wrapper: Callable[..., Any]
        if inspect.iscoroutinefunction(func):

            @functools.wraps(func)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                held = gate(args, kwargs)
                body = func if held is None else held.run_async
                handler = _tool_handler
                if handler is None:
                    return await body(*args, **kwargs)
                return await handler.call_async(spec, body, args, kwargs)

            wrapper = async_wrapper
        else:

            @functools.wraps(func)
            def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
                held = gate(args, kwargs)
                body = func if held is None else held.run
                handler = _tool_handler
                if handler is None:
                    return body(*args, **kwargs)
                return handler.call(spec, body, args, kwargs)

            wrapper = sync_wrapper
        wrapper.__dict__["__novafabric_tool__"] = spec
        return wrapper

    if fn is not None:
        return decorate(fn)
    return decorate


def asset(ref: str) -> dict[str, Any] | None:
    """Record which registry version *ref* is right now, into ``assets.jsonl`` (experimental).

    *ref* is ``<asset_type>:<asset_name>@<label-or-version>``, for example
    ``prompt:triage@production``. Call it where the run loads the asset: a label
    moves later, the recorded version and content hash do not. Returns the
    ADR-0113 ``resolved-asset-ref`` record, or ``None`` outside a capture and
    when *ref* does not resolve; an unresolved reference is recorded with
    ``resolved_version: "unknown"``. No asset content is recorded, and nothing
    is raised. The registry is only read: no schema init, no write, no file
    created beside it.
    """
    recorder = get_current_recorder()
    if recorder is None:
        return None
    resolved = _resolve_for_record(ref, "record.asset")
    if resolved is None:
        return None
    line, resolution, _, _ = resolved
    recorder.record_asset(line)
    return resolution


def external_prompt(
    prompt: Any, *, requested_ref: str, registry: str | None = None
) -> dict[str, Any] | None:
    """Record the version of a prompt loaded from MLflow or Langfuse (experimental).

    .. code-block:: python

        prompt = mlflow.genai.load_prompt("prompts:/triage@production")
        record.external_prompt(prompt, requested_ref="prompts:/triage@production")

        prompt = langfuse.get_prompt("triage", label="production")
        record.external_prompt(prompt, requested_ref="langfuse-prompt:triage@production")

    *prompt* is the object the application loaded. Its ``name``, ``version`` and text are
    read: ``template`` for MLflow; ``prompt``, ``labels`` and ``is_fallback`` for Langfuse.
    *requested_ref* says what was asked for: ``prompts:/<name>/<version>`` or
    ``prompts:/<name>@<alias>`` for MLflow, ``langfuse-prompt:<name>@<label-or-version>``
    for Langfuse. Nothing is looked up: a label may have moved, and a cached object is
    what the run had. *registry* is the name the capsule gets, by default ``mlflow`` or
    ``langfuse``.

    Appends one ``assets.jsonl`` line of type ``mlflow-prompt`` or ``langfuse-prompt`` with
    the version and a SHA-256 of the text, and returns its ``resolved-asset-ref`` record.
    This is what the application reports, not a registry lookup. The text is never stored.
    A Langfuse line says in ``fetch_source`` whether the SDK handed out the object
    (``sdk_object``, from the server or its cache) or the application's own fallback
    (``sdk_fallback``). An object that cannot be read, that is a fallback, or that names
    another prompt, version or label than the reference gives a line with
    ``resolved_version: "unknown"``.

    Returns ``None`` then, outside a capture, and for a *requested_ref* or *registry* that
    is refused (nothing is recorded). Neither SDK is imported, no connection is opened and
    nothing is raised.
    """
    recorder = get_current_recorder()
    if recorder is None:
        return None
    bound = _bind_external_prompt(prompt, requested_ref, registry, "record.external_prompt")
    if bound is None:
        return None
    line, resolution, _ = bound
    recorder.record_asset(line)
    return resolution


def _bind_external_prompt(
    prompt: Any, requested_ref: str, registry: str | None, caller: str
) -> tuple[dict[str, Any], dict[str, Any] | None, str | None] | None:
    """``(assets.jsonl line, resolution, text template)`` of an application's prompt object.

    ``None`` when the reference or the registry name is refused. An object that cannot be
    bound to the reference still gets a line.
    """
    # Neither value is quoted in a log: a string passed by mistake may be prompt text.
    text = requested_ref if isinstance(requested_ref, str) else ""
    asked: str | None
    label: str | None
    if uri := _MLFLOW_PROMPT_URI.fullmatch(text):
        source, asset_type = "mlflow", "mlflow-prompt"
        name, asked, label = uri.group("name", "version", "alias")
    elif found := _LANGFUSE_PROMPT_REF.fullmatch(text):
        source, asset_type = "langfuse", "langfuse-prompt"
        name, selector = found.group("name", "selector")
        asked, label = (selector, None) if selector.isdigit() else (None, selector)
    else:
        logger.warning("%s: not an MLflow or Langfuse prompt reference; not recorded", caller)
        return None
    registry = source if registry is None else registry
    if (
        not isinstance(registry, str)
        or not _REGISTRY_NAME.fullmatch(registry)
        or registry == "local"  # NovaFabric's own registry: the lineage nodes would merge
    ):
        logger.warning("%s: not a registry name; not recorded", caller)
        return None
    extra = {"fetch_source": _fetch_source(prompt)} if source == "langfuse" else {}
    try:
        from novafabric.spec.asset_labels import ResolvedAssetRef  # noqa: PLC0415

        if source == "langfuse":
            if extra["fetch_source"] != "sdk_object":
                raise ValueError("the application's fallback is no registry version")
            if label is not None and label not in list(prompt.labels):
                raise ValueError("the object does not hold the label asked for")
        body = prompt.prompt if source == "langfuse" else prompt.template
        version, digest = _read_prompt(prompt.name, prompt.version, body, name, asked)
        resolution: dict[str, Any] = ResolvedAssetRef(
            asset_type=asset_type,
            asset_name=name,
            requested_ref=requested_ref,
            resolved_via="label" if asked is None else "explicit-version",
            resolved_label=label,
            resolved_version=version,
            resolved_content_hash=digest,
            resolved_at=datetime.now(timezone.utc).isoformat(),
        ).model_dump(mode="json")
    except Exception as exc:  # noqa: BLE001 — capture must never block the workload
        # The record is scanned at finalization; the log is not.
        shown = redact_secrets_in_text(requested_ref)
        logger.warning("%s: %r not bound (%s)", caller, shown, type(exc).__name__)
        line: dict[str, Any] = {
            # Not the URI: a reader splits this as <type>:<name>@<selector>.
            "requested_ref": f"{asset_type}:{name}@{label if asked is None else asked}",
            "registry": registry,
            "resolved_version": "unknown",
        }
        return {**line, **extra}, None, None
    line = {"asset_ref": f"{name}@{version}", "registry": registry, "resolution": resolution}
    return {**line, **extra}, resolution, body if isinstance(body, str) else None


def _fetch_source(prompt: Any) -> str:
    """Whether the Langfuse SDK gave out its object or the application's fallback."""
    try:
        return "sdk_fallback" if prompt.is_fallback else "sdk_object"
    except Exception:  # noqa: BLE001 — an object without the attribute is bound no further
        return "sdk_object"


def _read_prompt(
    read_name: Any, number: Any, template: Any, name: str, asked: str | None
) -> tuple[str, str]:
    """``(version, template digest)`` of a prompt, if it is *name* (at version *asked*)."""
    if isinstance(number, bool) or not isinstance(number, (int, str)):
        raise TypeError("version is not a number")
    version = int(number)
    if version < 1 or read_name != name or (asked is not None and version != int(asked)):
        raise ValueError("the object is not what the reference names")
    if isinstance(template, str):
        body = template
    elif isinstance(template, list):  # chat messages
        body = json.dumps(
            template, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False
        )
    else:
        raise TypeError("template is neither text nor messages")
    return str(version), "sha256:" + hashlib.sha256(body.encode("utf-8")).hexdigest()


def skill(
    ref: str, path: str | os.PathLike[str], *, prompt: Any = None
) -> dict[str, str] | None:
    """Pin the skill file a run loads and say whether the registry agrees (experimental).

    *ref* names a text prompt asset holding the skill's text, for example
    ``prompt:inspect@production``; *path* is the file the agent is about to read.
    Appends the :func:`asset` line to ``assets.jsonl`` with a ``skill_check``
    block, which is also returned. ``status`` is ``match``, ``changed``,
    ``missing`` (no file), ``revoked`` (the version is archived), ``unreadable``
    (not a regular UTF-8 file of at most 1 MiB) or ``unknown`` (nothing to
    compare against). ``signature`` is always ``none``: registry assets are not
    signed, so ``match`` is not a statement about who wrote the skill.

    For a skill held as a prompt in MLflow or Langfuse, pass the object your code loaded as
    *prompt* and name it in *ref* as :func:`external_prompt` takes it. The file is then
    compared with that object's text: the line is an :func:`external_prompt` line with the
    ``skill_check`` block. A chat prompt, a fallback and an object that does not match
    *ref* are ``unknown``. A prompt that was only loaded gets no ``skill_check``.

    Returns ``None`` outside a capture and for a string that is not a reference.
    Neither the skill text nor its path is recorded, and nothing is raised.
    """
    recorder = get_current_recorder()
    if recorder is None:
        return None
    registry_status: str | None = None
    if prompt is None:
        resolved = _resolve_for_record(ref, "record.skill")
        if resolved is None:
            return None
        line, _, registry_status, template = resolved
    else:
        bound = _bind_external_prompt(prompt, ref, None, "record.skill")
        if bound is None:
            return None
        line, _, template = bound
    status, digest, text = _read_skill_file(path)
    if registry_status == "archived":
        status = "revoked"  # withdrawn, whatever the file now says
    elif template is None:
        status = "unknown"
    elif status is None:
        # Newlines as `nova prompt register --file` reads them.
        same = text == template
        status = "match" if same else "changed"
    check = {"status": status, "signature": "none"}
    if digest is not None:
        check["file_sha256"] = digest
    line["skill_check"] = check
    recorder.record_asset(line)
    return check


def _read_skill_file(
    path: str | os.PathLike[str],
) -> tuple[str | None, str | None, str | None]:
    """``(problem, digest, text)`` of a skill file; *problem* is ``None`` if read."""
    try:
        # A FIFO or a device would block the workload or never end.
        if not stat.S_ISREG(os.stat(path).st_mode):
            return "unreadable", None, None
        with open(path, "rb") as handle:
            data = handle.read(_MAX_SKILL_BYTES + 1)
        if len(data) > _MAX_SKILL_BYTES:
            return "unreadable", None, None
        digest = "sha256:" + hashlib.sha256(data).hexdigest()
        text = data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    except FileNotFoundError:
        return "missing", None, None
    except Exception:  # noqa: BLE001 — capture must never block the workload
        return "unreadable", None, None
    return None, digest, text


def _resolve_for_record(
    ref: str, caller: str
) -> tuple[dict[str, Any], dict[str, Any] | None, str | None, str | None] | None:
    """``(assets.jsonl line, resolution, registry status, text template)`` for *ref*.

    ``None`` when *ref* is not a reference. An unresolved one still gets a line.
    """
    # Imported here: an instrumented program outside capture needs no registry.
    from novafabric.registry import labels, store  # noqa: PLC0415

    try:
        _, name, _ = labels.parse_asset_ref(ref)
    except Exception:  # noqa: BLE001 — capture must never block the workload
        # Not quoted: a string passed here by mistake may be prompt text.
        logger.warning("%s: not an <type>:<name>@<selector> reference; not recorded", caller)
        return None
    try:
        resolution, status, template = labels.resolve_asset_text_read_only(
            ref, db_path=store.get_db_path()
        )
        version = resolution["resolved_version"]
        line: dict[str, Any] = {
            # The version, never the label: lineage keys its `consumed` edge on this.
            "asset_ref": f"{name}@{version}",
            "registry": "local",
            "status_at_consumption": status,
            "resolution": resolution,
        }
    except Exception as exc:  # noqa: BLE001 — capture must never block the workload
        # The record is scanned at finalization; the log is not.
        shown = redact_secrets_in_text(ref)
        logger.warning("%s: %r not resolved (%s)", caller, shown, type(exc).__name__)
        resolution, status, template = None, None, None
        # No `asset_ref`: an alias must not become a lineage node.
        line = {"requested_ref": ref, "registry": "local", "resolved_version": "unknown"}
    return line, resolution, status, template
