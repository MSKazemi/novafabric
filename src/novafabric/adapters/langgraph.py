"""NovaFabric adapter for LangGraph.

Wraps a LangGraph ``StateGraph`` or compiled graph so that each
``invoke()`` / ``ainvoke()`` / ``stream()`` / ``astream()`` / ``batch()`` /
``abatch()`` / ``batch_as_completed()`` / ``abatch_as_completed()`` /
``astream_events()`` / ``astream_log()`` / ``transform()`` / ``atransform()``
call creates a nova run capsule (one per call: a batch is one
capsule, not one per input). Wire-level hooks (requests, httpx, openai, anthropic …) capture
every model call automatically; no modification of graph internals is needed.

What ``with_config``, ``with_retry``, ``with_fallbacks``, ``with_types``,
``with_listeners``, ``bind`` and ``copy`` return is captured too.

``stream`` and ``astream`` return before the graph runs: LangGraph's own
methods are (async) generator functions, so every node executes while the
caller iterates. The capsule therefore stays open until the stream ends and
records how it ended — ``success`` when it was read to the end, ``failure``
when it raised (the exception still propagates), ``partial`` with
``metadata.partial_reason: abandoned`` when the caller closed it early or
dropped it unread, and ``partial`` / ``cancelled`` when the run was cancelled.
A run that LangGraph paused (``interrupt()``, ``interrupt_before`` /
``interrupt_after``) is ``partial`` with ``metadata.partial_reason: interrupted``.

The wrapper of a compiled graph is itself a LangChain ``Runnable``, so it can be
piped, mapped, used as a tool or added as a node, and those runs are captured.

A wrapped graph called while another wrapped run is producing — a wrapped
subgraph invoked from inside a node — records into the capsule that is already
open instead of opening a second one that would steal the wire hooks.

LangGraph is an **optional** dependency — this module must be importable
even when ``langgraph`` is not installed.  The :func:`wrap` function will
raise :class:`ImportError` at call time if the framework is missing.
"""
from __future__ import annotations

import contextvars
import functools
import hashlib
import json
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

# These are imported at module level so tests can patch them via
# ``novafabric.adapters.langgraph.<name>``.
from novafabric._capsule_fs import count_capsule_lines as _count_lines
from novafabric._capsule_version import CAPSULE_SCHEMA_VERSION
from novafabric._paths import current_dir, recorded_working_directory
from novafabric.adapters._capsule import bounded_error_text
from novafabric.adapters._context import leave
from novafabric.adapters._streaming import (
    Closer,
    close_when_collected,
    guard_async_iterator,
    guard_iterator,
    record_outcome,
)
from novafabric.capture import record as _record
from novafabric.capture._content_policy import allows_unkeyed_digests
from novafabric.capture.env import capture_environment, host_info
from novafabric.capture.finalize import finalize_in_process_capsule
from novafabric.capture.hooks._fail_open import exception_text, note_capture_failure
from novafabric.capture.hooks._lifecycle import finaliser_safe, guarded
from novafabric.capture.process_invocation import attach_facet, begin_adapter_run
from novafabric.capture.record import _error_message, _payloads_enabled
from novafabric.capture.record_roles import count_logical_model_calls_in_file
from novafabric.capture.teardown import TeardownSteps, novafabric_version, open_capsule_writer

#: Set while a wrapped run is producing — in this context, and in the node
#: threads and tasks LangGraph starts from it (its executors ``copy_context()``
#: at submit time). A nested wrapped call then records into the open capsule.
_in_flight: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "novafabric_langgraph_in_flight", default=False
)


#: ``metadata.partial_reason`` of a run LangGraph paused for a human or a breakpoint.
INTERRUPTED = "interrupted"


def _bubble_up_kind(exc: BaseException) -> str | None:
    """``GraphInterrupt`` / ``ParentCommand`` when *exc* is LangGraph control flow."""
    for cls in type(exc).__mro__:
        if cls.__module__ == "langgraph.errors" and cls.__name__ in (
            "GraphInterrupt",
            "ParentCommand",
        ):
            return cls.__name__
    return None


def _note_pause(run: _GraphRun, chunk: Any) -> None:
    """Mark *run* paused when *chunk* says so: a caller that stops reading there
    leaves before LangGraph reports the pause to its callbacks. Never raises."""
    try:
        data = chunk[-1] if isinstance(chunk, tuple) else chunk
        if isinstance(data, dict) and ("__interrupt__" in data or data.get("interrupts")):
            run.mark_partial(INTERRUPTED)
    except Exception as exc:  # noqa: BLE001 -- fail-open, counted
        note_capture_failure("langgraph", "capsule.yaml", exc)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _state_digest(obj: Any) -> str:
    """``sha256:`` digest of the canonical JSON of *obj* (ADR-0209 D2.2).

    Undigestable objects (non-JSON-serializable) fall back to a digest of
    their ``repr()`` bytes — recorded, never raised.
    """
    try:
        payload = json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()
    except (TypeError, ValueError):
        payload = repr(obj).encode("utf-8", errors="replace")
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def _digest_or_none(obj: Any) -> str | None:
    """:func:`_state_digest`, or ``None`` when *obj* cannot be digested at all.

    The ``repr()`` fallback runs the workload's own code (a detached ORM object
    raises there), and capture never breaks the graph call.
    """
    try:
        return _state_digest(obj)
    except Exception as exc:  # noqa: BLE001 -- fail-open, counted
        note_capture_failure("langgraph", "state_transitions.jsonl", exc)
        return None


def _state_payload(obj: Any, payloads_on: bool) -> dict[str, Any] | None:
    """Return *obj* as a state payload only at forensic/air_gapped level."""
    return obj if payloads_on and isinstance(obj, dict) else None


def _run_capture(
    fn_result: Any,
    *,
    run_name: str,
    data_dir: Path,
    tags: dict[str, str],
    error: dict[str, Any] | None,
    t0: float,
    created_at: str,
    exit_code: int,
    writer: Any,
    root_span_id: str,
    run_id: str,
    cap_dir: Path,
    cwd: Path | None,
    partial_reason: str | None = None,
    steps: TeardownSteps | None = None,
    process_invocation: dict[str, Any] | None = None,
) -> None:
    """Write capsule artifacts after a graph invocation finishes. Never raises.

    *partial_reason* marks a run that stopped before it finished (``status:
    partial``, stamped into ``metadata.partial_reason``); a failure wins. A
    failed step is recorded in *steps* and leaves the capsule unsealed.
    """
    steps = steps if steps is not None else TeardownSteps("adapter-langgraph")
    from novafabric.capture.replay import minimal_replay_policy

    finished_at = _now()
    duration_ms = int((time.monotonic() - t0) * 1000)
    if exit_code != 0:
        status = "failure"
    elif partial_reason is not None:
        status = "partial"
        tags = {**tags, "partial_reason": partial_reason}
    else:
        status = "success"

    steps.do("trace", lambda: writer.append_trace_span({
        "span_id": root_span_id,
        "parent_span_id": None,
        "name": f"novafabric.adapter.langgraph.{run_name}",
        "started_at": created_at,
        "finished_at": finished_at,
        "duration_ms": duration_ms,
        "status": "ok" if exit_code == 0 else "error",
        "attributes": {"run_name": run_name, **tags},
    }))
    steps.do("env.lock", lambda: writer.write_text("env.lock", yaml.dump(
        capture_environment(created_at=created_at, run_id=run_id, cwd=cwd),
        allow_unicode=True
    )))
    steps.do("replay.yaml", lambda: writer.write_text(
        "replay.yaml", yaml.dump(minimal_replay_policy(), allow_unicode=True)
    ))
    model_call_count = steps.run(
        "model-calls",
        lambda: count_logical_model_calls_in_file(cap_dir / "model-calls.jsonl"),
        0,
    )
    tool_call_count = steps.run(
        "tool-calls", lambda: _count_lines(cap_dir / "tool-calls.jsonl"), 0
    )
    host: dict[str, Any] = steps.run("host", host_info, {})

    manifest: dict[str, Any] = {
        "schema_version": CAPSULE_SCHEMA_VERSION,
        "run_id": run_id,
        "created_at": created_at,
        "finished_at": finished_at,
        "duration_ms": duration_ms,
        "status": status,
        "command": [f"@langgraph:{run_name}"],
        "capture_mode": "sdk-decorator",
        "novafabric_version": novafabric_version(),
        "working_directory": recorded_working_directory(cwd),
        "host": host,
        "environment_ref": "env.lock",
        "replay_policy_ref": "replay.yaml",
        "redaction_proof_ref": "redaction-proof.json",
        "trace_ref": "trace.jsonl",
        "trace_root_span_id": root_span_id,
        "model_calls_ref": "model-calls.jsonl",
        "tool_calls_ref": "tool-calls.jsonl",
        "assets_ref": "assets.jsonl",
        "inputs": [],
        "outputs": [],
        "model_call_count": model_call_count,
        "tool_call_count": tool_call_count,
        "mutating_tool_count": 0,
        "exit_code": exit_code,
        "metadata": tags,
    }
    if error:
        manifest["error"] = error
    # ADR-0306 Q7: how the process was started, so replay can re-run it.
    attach_facet(manifest, process_invocation)

    # Main scan (after replay.yaml), manifest redaction, lineage, residual
    # pass, evidence_digests, gate and opt-in seal: the path `nova capture`
    # uses. Never raises; a failure — or a failed step above — leaves the capsule
    # unsealed and says why in metadata.finalization_error.
    finalize_in_process_capsule(
        cap_dir, manifest, run_id=run_id, writer=writer,
        incomplete_reason=steps.incomplete_reason,
    )


class _GraphRun:
    """One in-flight LangGraph capture.

    It has the ``fail`` / ``mark_partial`` / ``finish`` shape that
    :class:`~novafabric.adapters._streaming.Closer` drives, so the stream
    guards shared with the other adapters close it. ``finish`` writes the
    capsule through :func:`_run_capture`, whose manifest is unchanged.
    """

    def __init__(self, graph: _WrappedGraph) -> None:
        from novafabric.capture.hooks import install_all_or_discard

        self._graph = graph
        self.cwd = current_dir()  # the graph may remove it
        # ADR-0306 Q7: counted before the store is opened, so a re-run process
        # numbers its runs the same way; under mocked replay nothing is written.
        self._run = begin_adapter_run("langgraph")
        made = None if self._run.replaying else graph._make_writer()
        #: False when the capsule store was unusable or the process is being
        #: re-run by mocked replay: the graph runs uncaptured.
        self.captured = made is not None
        self.writer: Any = None
        self.hook_token = ""
        if made is not None:
            self.writer, self.run_id, self.root_span_id, self.cap_dir = made
            self.hook_token = install_all_or_discard(
                writer=self.writer, parent_span_id=self.root_span_id
            )
        self.created_at = _now()
        self.t0 = time.monotonic()
        self.exit_code = 0
        self.error: dict[str, Any] | None = None
        self.partial_reason: str | None = None

    def fail(self, exc: BaseException) -> None:
        # LangGraph's own control flow out of a subgraph is not a failure.
        kind = _bubble_up_kind(exc)
        if kind is not None:
            if kind == "GraphInterrupt":
                self.mark_partial(INTERRUPTED)
            return
        self.exit_code = 1
        self.error = {
            "type": type(exc).__name__,
            "message": _error_message(bounded_error_text(exception_text(exc)), self.writer),
            "traceback_ref": None,
        }

    def mark_partial(self, reason: str) -> None:
        # A caller that stops reading at the pause does not make it "abandoned".
        if self.error is None and self.partial_reason != INTERRUPTED:
            self.partial_reason = reason

    @finaliser_safe
    def finish(self) -> None:
        from novafabric.capture.hooks import uninstall_all, wire_capture_state

        if not self.captured:
            status = (
                "failure" if self.exit_code else "partial" if self.partial_reason else "success"
            )
            self._run.replay_finished(self.exit_code, status)
            return
        # eval-adapters-query-04: teardown never replaces the graph call's outcome.
        steps = TeardownSteps("adapter-langgraph")
        wire_state = steps.run(
            "wire-state", lambda: wire_capture_state(self.hook_token, final=True), "unknown"
        )
        steps.do("hooks", lambda: uninstall_all(self.hook_token))
        _run_capture(
            None,
            run_name=self._graph._run_name,
            data_dir=self._graph._data_dir,
            tags={**self._graph._tags, "wire_capture": wire_state},
            error=self.error,
            t0=self.t0,
            created_at=self.created_at,
            exit_code=self.exit_code,
            writer=self.writer,
            root_span_id=self.root_span_id,
            run_id=self.run_id,
            cap_dir=self.cap_dir,
            cwd=self.cwd,
            partial_reason=self.partial_reason,
            steps=steps,
            process_invocation=self._run.facet,
        )


class _Transitions:
    """ADR-0209 D2.2 (experimental): one StateTransition per yielded chunk.

    Digest-chaining invariant: ``state_digest_after[i] ==
    state_digest_before[i+1]``, seeded with the digest of the invocation input.
    Digests always; raw state payloads only at forensic/air_gapped capture
    level (D5.2). Whatever ``stream_mode`` produces is digested as-is; a
    single-key dict chunk (the default ``"updates"`` shape) names its node.
    """

    def __init__(self, graph_input: Any, writer: Any) -> None:
        # A StateTransition cannot be written without its unkeyed digests, so a run
        # under a content policy records none.
        self._on = allows_unkeyed_digests(writer)
        self._payloads_on = _payloads_enabled()
        digest = _digest_or_none(graph_input) if self._on else None
        self._on = digest is not None
        self._prev_digest = digest or ""
        self._prev_payload = _state_payload(graph_input, self._payloads_on)
        self._step = 0

    def record(self, chunk: Any) -> None:
        if not self._on:
            return
        cur_digest = _digest_or_none(chunk)
        if cur_digest is None:  # the digest chain is broken from here on
            self._on = False
            return
        agent_id: str | None = None
        if isinstance(chunk, dict) and len(chunk) == 1:
            only_key = next(iter(chunk))
            if isinstance(only_key, str):
                agent_id = only_key
        cur_payload = _state_payload(chunk, self._payloads_on)
        _record.state_transition(
            self._step, self._prev_digest, cur_digest,
            agent_id=agent_id,
            state_before=self._prev_payload,
            state_after=cur_payload,
        )
        self._prev_digest = cur_digest
        self._prev_payload = cur_payload
        self._step += 1


def _ignore(chunk: Any) -> None:
    """Observer for a stream whose chunks record nothing."""


def _note_returned_error(run: _GraphRun, results: Any) -> None:
    """Fail the run when a batch handed an input's exception back as its result
    (``return_exceptions=True``). Never raises: the caller still gets *results*."""
    try:
        for item in results:
            if isinstance(item, Exception):
                run.fail(item)
                return
    except Exception as exc:  # noqa: BLE001 -- fail-open, counted
        note_capture_failure("langgraph", "capsule.yaml", exc)


def _batch_item_observer(inputs: Any, run: _GraphRun) -> Callable[[Any], None]:
    """Observe ``(index, output)`` items: a state transition each, in completion
    order, and a failed run when an output is a returned exception."""
    transitions = _Transitions(inputs, run.writer)

    def observe(item: Any) -> None:
        if isinstance(item, tuple):
            _note_returned_error(run, item)
        transitions.record(item)

    return observe


def _recorded(
    inner: Iterator[Any], run: _GraphRun, observe: Callable[[Any], None]
) -> Iterator[Any]:
    """Yield *inner*'s chunks, observing each; close *inner* however this ends."""
    try:
        for chunk in inner:
            _note_pause(run, chunk)
            observe(chunk)
            yield chunk
    finally:
        close = getattr(inner, "close", None)
        if callable(close):
            close()


async def _arecorded(
    inner: AsyncIterator[Any], run: _GraphRun, observe: Callable[[Any], None]
) -> AsyncIterator[Any]:
    """Async twin of :func:`_recorded`."""
    try:
        async for chunk in inner:
            _note_pause(run, chunk)
            observe(chunk)
            yield chunk
    finally:
        aclose = getattr(inner, "aclose", None)
        if callable(aclose):
            await aclose()


class _WrappedGraph:
    """Thin wrapper around a LangGraph compiled graph that instruments
    every invocation with nova capture."""

    def __init__(
        self,
        inner: Any,
        run_name: str,
        data_dir: Path,
        tags: dict[str, str],
    ) -> None:
        self._inner = inner
        self._run_name = run_name
        self._data_dir = data_dir
        self._tags = tags

    def _make_writer(self) -> tuple[Any, str, str, Path] | None:
        """Allocate a fresh run ID, span ID, and CapsuleWriter; ``None`` when the
        capsule store is unusable (the graph then runs uncaptured)."""
        from novafabric.capture._ulid import new_span_id, new_ulid

        run_id = new_ulid()
        root_span_id = new_span_id()
        writer = open_capsule_writer(self._data_dir, run_id, hook="adapter-langgraph")
        if writer is None:
            return None
        writer.record_identity({"framework": "langgraph"})
        return writer, run_id, root_span_id, writer.capsule_dir

    def _start_invoke(
        self, input: Any
    ) -> tuple[_GraphRun, str | None, dict[str, Any] | None]:
        # ADR-0209 D2.2 (experimental): invoke() emits a start→end
        # StateTransition pair — a start marker at entry (input digest on both
        # sides: no transition observed yet) and the whole-invocation
        # transition on success. Digests always; payloads only at
        # forensic/air_gapped capture level (D5.2). Fail-open via the façade.
        run = _GraphRun(self)
        if not allows_unkeyed_digests(run.writer):
            return run, None, None
        input_digest = _digest_or_none(input)
        if input_digest is None:
            return run, None, None
        input_payload = _state_payload(input, _payloads_enabled())
        _record.state_transition(0, input_digest, input_digest, state_before=input_payload)
        return run, input_digest, input_payload

    @staticmethod
    def _end_invoke(input_digest: str | None, input_payload: Any, result: Any) -> None:
        if input_digest is None:
            return
        result_digest = _digest_or_none(result)
        if result_digest is None:
            return
        _record.state_transition(
            1, input_digest, result_digest,
            state_before=input_payload,
            state_after=_state_payload(result, _payloads_enabled()),
        )

    def _observed(self, config: Any, run: _GraphRun | None) -> Any:
        """The config handed to the inner graph; :class:`_RunnableGraph` adds to it."""
        return config

    def _call(
        self, call: Callable[[_GraphRun | None], Any], input: Any, *, batched: bool = False
    ) -> Any:
        """Capture one blocking entry point: *call* runs the graph to the end."""
        if _in_flight.get():
            return call(None)
        run, input_digest, input_payload = self._start_invoke(input)
        token = _in_flight.set(True)
        try:
            result = call(run)
            if batched:
                _note_returned_error(run, result)
            self._end_invoke(input_digest, input_payload, result)
            return result
        except BaseException as exc:
            record_outcome(run, exc)
            raise
        finally:
            leave(_in_flight, token)
            run.finish()

    async def _acall(
        self,
        call: Callable[[_GraphRun | None], Awaitable[Any]],
        input: Any,
        *,
        batched: bool = False,
    ) -> Any:
        """Async twin of :meth:`_call`."""
        if _in_flight.get():
            return await call(None)
        run, input_digest, input_payload = self._start_invoke(input)
        token = _in_flight.set(True)
        try:
            result = await guarded(call(run))
            if batched:
                _note_returned_error(run, result)
            self._end_invoke(input_digest, input_payload, result)
            return result
        except BaseException as exc:
            record_outcome(run, exc)
            raise
        finally:
            leave(_in_flight, token)
            run.finish()

    def _iterate(
        self,
        call: Callable[[_GraphRun | None], Iterator[Any]],
        observe: Callable[[_GraphRun], Callable[[Any], None]],
    ) -> Iterator[Any]:
        """Capture one generator entry point.

        The capsule opens here and closes when the returned iterator ends:
        read to the end, raised, closed early, or garbage-collected unread.
        """
        if _in_flight.get():
            return call(None)
        run = _GraphRun(self)
        closer = Closer(run)
        try:
            inner = call(run)
        except Exception as exc:
            closer.close(error=exc)
            raise
        stream = guard_iterator(_recorded(inner, run, observe(run)), closer, _in_flight)
        close_when_collected(stream, closer)
        return stream

    def _aiterate(
        self,
        call: Callable[[_GraphRun | None], AsyncIterator[Any]],
        observe: Callable[[_GraphRun], Callable[[Any], None]],
    ) -> AsyncIterator[Any]:
        """Async twin of :meth:`_iterate`; a run cancelled mid-stream is
        ``partial`` / ``cancelled``."""
        if _in_flight.get():
            return call(None)
        run = _GraphRun(self)
        closer = Closer(run)
        try:
            inner = call(run)
        except Exception as exc:
            closer.close(error=exc)
            raise
        stream = guard_async_iterator(_arecorded(inner, run, observe(run)), closer, _in_flight)
        close_when_collected(stream, closer)
        return stream

    def invoke(self, input: Any, config: Any = None, **kwargs: Any) -> Any:
        return self._call(
            lambda run: self._inner.invoke(input, self._observed(config, run), **kwargs),
            input,
        )

    async def ainvoke(self, input: Any, config: Any = None, **kwargs: Any) -> Any:
        return await self._acall(
            lambda run: self._inner.ainvoke(input, self._observed(config, run), **kwargs), input
        )

    def stream(self, input: Any, config: Any = None, **kwargs: Any) -> Iterator[Any]:
        """Wrap ``stream``; every ``stream_mode`` / ``subgraphs`` / ``version``
        keyword passes through untouched."""
        return self._iterate(
            lambda run: self._inner.stream(input, self._observed(config, run), **kwargs),
            lambda run: _Transitions(input, run.writer).record,
        )

    def astream(self, input: Any, config: Any = None, **kwargs: Any) -> AsyncIterator[Any]:
        """Async twin of :meth:`stream`."""
        return self._aiterate(
            lambda run: self._inner.astream(input, self._observed(config, run), **kwargs),
            lambda run: _Transitions(input, run.writer).record,
        )

    # The batch methods and ``astream_events`` come from LangChain's ``Runnable``
    # and call the *inner* graph's invoke / ainvoke / astream, never this
    # wrapper's, so each call opens exactly one capsule. LangChain copies the
    # context into its batch threads and tasks, so the wire hooks follow.

    def batch(self, inputs: Any, config: Any = None, **kwargs: Any) -> Any:
        return self._call(
            lambda run: self._inner.batch(
                inputs, self._observed(config, run), **kwargs
            ), inputs, batched=True
        )

    async def abatch(self, inputs: Any, config: Any = None, **kwargs: Any) -> Any:
        return await self._acall(
            lambda run: self._inner.abatch(
                inputs, self._observed(config, run), **kwargs
            ), inputs, batched=True
        )

    def batch_as_completed(
        self, inputs: Any, config: Any = None, **kwargs: Any
    ) -> Iterator[Any]:
        return self._iterate(
            lambda run: self._inner.batch_as_completed(
                inputs, self._observed(config, run), **kwargs
            ),
            lambda run: _batch_item_observer(inputs, run),
        )

    def abatch_as_completed(
        self, inputs: Any, config: Any = None, **kwargs: Any
    ) -> AsyncIterator[Any]:
        return self._aiterate(
            lambda run: self._inner.abatch_as_completed(
                inputs, self._observed(config, run), **kwargs
            ),
            lambda run: _batch_item_observer(inputs, run),
        )

    def astream_events(self, input: Any, config: Any = None, **kwargs: Any) -> Any:
        """Wrap ``astream_events`` ``v1`` / ``v2``. Events are not graph state, so
        no state transitions are recorded. ``version="v3"`` returns a run object
        the caller drives, not a stream of events; see :meth:`_events_v3`."""
        if kwargs.get("version") == "v3":
            return self._events_v3("_apregel_stream_v3", "astream_events", input, config, kwargs)
        return self._aiterate(
            lambda run: self._inner.astream_events(input, self._observed(config, run), **kwargs),
            lambda run: _ignore,
        )

    def astream_log(self, input: Any, config: Any = None, **kwargs: Any) -> AsyncIterator[Any]:
        """Wrap ``astream_log``. Its patches are not graph state, so no state
        transitions are recorded."""
        return self._aiterate(
            lambda run: self._inner.astream_log(
                input, self._observed(config, run), **kwargs
            ), lambda run: _ignore
        )

    def transform(self, input: Any, config: Any = None, **kwargs: Any) -> Iterator[Any]:
        """Wrap ``transform`` (input read from an iterator; no state transitions)."""
        return self._iterate(
            lambda run: self._inner.transform(
                input, self._observed(config, run), **kwargs
            ), lambda run: _ignore
        )

    def atransform(self, input: Any, config: Any = None, **kwargs: Any) -> AsyncIterator[Any]:
        """Async twin of :meth:`transform`."""
        return self._aiterate(
            lambda run: self._inner.atransform(
                input, self._observed(config, run), **kwargs
            ), lambda run: _ignore
        )

    def stream_events(self, input: Any, config: Any = None, **kwargs: Any) -> Any:
        """Wrap ``stream_events(version="v3")``; LangChain has no sync v1 / v2."""
        if kwargs.get("version") == "v3":
            return self._events_v3("_pregel_stream_v3", "stream_events", input, config, kwargs)
        return self._inner.stream_events(input, config, **kwargs)

    def _events_v3(
        self, builder: str, public: str, input: Any, config: Any, kwargs: dict[str, Any]
    ) -> Any:
        """Build LangGraph's v3 run object around this wrapper.

        The object drives the run through ``self.stream`` / ``self.astream``, so
        building it on the wrapper captures the run with the outcome it really
        had. *builder* is private to LangGraph: without it (another version, or
        a ``with_retry`` wrapper) the call passes through uncaptured, as does one
        LangGraph will refuse.
        """
        build = getattr(type(self._inner), builder, None)
        if build is None or {"stream_mode", "subgraphs"} & kwargs.keys():
            return getattr(self._inner, public)(input, config, **kwargs)
        passed = {k: v for k, v in kwargs.items() if k != "version"}
        return build(self, input, config, **passed)

    # These return a new runnable around the inner graph, which would run
    # uncaptured unless it is wrapped again. The wrapper sits outside, so every
    # retry attempt and fallback of one call lands in one capsule.

    def _derive(self, name: str, *args: Any, **kwargs: Any) -> _WrappedGraph:
        return type(self)(
            getattr(self._inner, name)(*args, **kwargs),
            self._run_name,
            self._data_dir,
            self._tags,
        )

    def with_config(self, *args: Any, **kwargs: Any) -> _WrappedGraph:
        return self._derive("with_config", *args, **kwargs)

    def with_retry(self, *args: Any, **kwargs: Any) -> _WrappedGraph:
        return self._derive("with_retry", *args, **kwargs)

    def with_fallbacks(self, *args: Any, **kwargs: Any) -> _WrappedGraph:
        return self._derive("with_fallbacks", *args, **kwargs)

    def with_types(self, *args: Any, **kwargs: Any) -> _WrappedGraph:
        return self._derive("with_types", *args, **kwargs)

    def with_listeners(self, *args: Any, **kwargs: Any) -> _WrappedGraph:
        return self._derive("with_listeners", *args, **kwargs)

    def with_alisteners(self, *args: Any, **kwargs: Any) -> _WrappedGraph:
        return self._derive("with_alisteners", *args, **kwargs)

    def bind(self, *args: Any, **kwargs: Any) -> _WrappedGraph:
        return self._derive("bind", *args, **kwargs)

    def copy(self, *args: Any, **kwargs: Any) -> _WrappedGraph:
        return self._derive("copy", *args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


#: What ``Runnable`` defines to describe a runnable. Its generic versions would
#: hide the inner graph's, so the wrapper keeps answering with the graph's own.
_DESCRIBED = (
    "InputType",
    "OutputType",
    "config_schema",
    "config_specs",
    "get_config_jsonschema",
    "get_graph",
    "get_input_jsonschema",
    "get_input_schema",
    "get_name",
    "get_output_jsonschema",
    "get_output_schema",
    "get_prompts",
    "input_schema",
    "output_schema",
)


def _forwarded(name: str) -> property:
    return property(lambda self: getattr(self._inner, name))


class _RunnableGraph(_WrappedGraph):
    """What is added to the wrapper of a LangChain ``Runnable``."""

    def _observed(self, config: Any, run: _GraphRun | None) -> Any:
        """Add a handler that marks *run* ``partial`` when LangGraph pauses it."""
        if run is None:
            return config
        try:
            from langchain_core.runnables.config import merge_configs
            from langgraph.callbacks import (  # type: ignore[import-not-found,unused-ignore]
                GraphCallbackHandler,
            )
        except ImportError:  # an older LangGraph reports no lifecycle events
            return config

        watched = run

        class _Pauses(GraphCallbackHandler):  # type: ignore[misc,unused-ignore]
            run_inline = True

            def on_interrupt(self, event: Any) -> None:
                watched.mark_partial(INTERRUPTED)

        watch: Any = {"callbacks": [_Pauses()]}
        if isinstance(config, list):  # one per batch input
            return [merge_configs(item, watch) for item in config]
        return merge_configs(config, watch)


@functools.cache
def _runnable_class(pregel: bool) -> type[_WrappedGraph]:
    """The wrapper class that is also a ``Runnable``, built on first use because
    LangChain is optional.

    ``|``, ``pipe``, ``pick``, ``assign``, ``map`` and ``as_tool`` come from
    ``Runnable`` and call back into the wrapper, so what they build is captured.
    """
    from langchain_core.runnables import Runnable

    namespace = {name: _forwarded(name) for name in _DESCRIBED}
    name = "_PregelWrapper" if pregel else "_RunnableWrapper"
    cls = type(name, (_RunnableGraph, Runnable), namespace)
    if pregel:
        # So a parent graph still finds a wrapped node as its subgraph.
        from langgraph.pregel.protocol import (  # type: ignore[import-not-found,unused-ignore]
            PregelProtocol,
        )

        PregelProtocol.register(cls)
    return cls


def _wrapper_class(graph: Any) -> type[_WrappedGraph]:
    """:class:`_WrappedGraph`, or its ``Runnable`` form for a compiled graph."""
    try:
        from langchain_core.runnables import Runnable
    except ImportError:
        return _WrappedGraph
    if not isinstance(graph, Runnable):
        return _WrappedGraph
    pregel = any(c.__name__ == "Pregel" for c in type(graph).__mro__)
    return _runnable_class(pregel)


def wrap(
    graph: Any,
    *,
    run_name: str | None = None,
    data_dir: Path | None = None,
    capture_node_capsules: bool = True,  # noqa: ARG001 — reserved for future child capsules
) -> _WrappedGraph:
    """Wrap a LangGraph graph for NovaFabric capture.

    Returns a wrapper with the same ``invoke()`` / ``stream()`` / ``batch()`` /
    ``batch_as_completed()`` interface, their async twins and
    ``astream_events()``.  Each call creates a nova run capsule (a nested call
    inside a wrapped run reuses the open one); wire-level hooks record every
    model and tool call automatically. A stream closed early or dropped unread
    is recorded as ``status: partial``.

    Args:
        graph: A ``langgraph.graph.StateGraph`` or compiled graph object.
        run_name: Human-readable name stored in the capsule manifest.
            Defaults to ``"langgraph-run"``.
        data_dir: Base directory for capsules.  Defaults to
            ``$NOVAFABRIC_HOME/runs`` or ``.novafabric/runs`` under CWD.
        capture_node_capsules: Reserved for future per-node child capsules
            (BQ-012 parent/child hierarchy).  Currently a no-op.

    Raises:
        ImportError: If ``langgraph`` is not installed.

    Usage::

        from novafabric.adapters.langgraph import wrap
        graph = wrap(graph, run_name="my-workflow")
        result = graph.invoke({"input": "hello"})
    """
    try:
        import langgraph  # type: ignore[import-not-found,unused-ignore]  # noqa: F401
    except ImportError:
        raise ImportError(
            "langgraph is not installed. "
            "Install it with: pip install langgraph"
        )

    from novafabric._paths import adapter_default_runs_dir

    resolved_data_dir = data_dir or adapter_default_runs_dir()

    return _wrapper_class(graph)(
        inner=graph,
        run_name=run_name or "langgraph-run",
        data_dir=resolved_data_dir,
        tags={"framework": "langgraph"},
    )
