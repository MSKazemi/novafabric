"""Capture sink for ``novafabric.capture.record.tool`` (ADR-0306 slice 1, experimental).

Installed by ``install_all`` like ``MCPHook``, keyed on the always-importable
``novafabric.capture.record`` module. While installed, every call of a function
decorated with ``record.tool`` runs its body and then writes one
``tool-calls.jsonl`` record with ``transport: "python"`` (in-force schema, extra
information under ``io.novafabric.*`` extension keys only).

Payloads follow the façade's default-path rule (``record._payloads_enabled``;
ADR-0306 open question 2, chosen 2026-10-09): arguments and the result are kept
only at the ``forensic``/``air_gapped`` capture level. Otherwise the record keeps
the tool name, an argument digest (so replay can still match the call) and a
result digest, and is marked not servable with a re-capture hint.

Recording never raises into the workload; exceptions from the body propagate
unchanged.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import copy
import dataclasses
import functools
import inspect
import time
from collections.abc import Callable, Coroutine
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from novafabric.capture import _tool_codec as codec
from novafabric.capture import _tool_scope
from novafabric.capture._content_projection import NOT_RECORDED_TEXT
from novafabric.capture._hold import Gate, Verdict
from novafabric.capture._ulid import new_ulid
from novafabric.capture.event_recorder import get_current_writer
from novafabric.capture.hooks._fail_open import (
    TOOL_CALLS_STREAM,
    exception_text,
    fail_open,
    note_capture_failure,
)
from novafabric.capture.hooks._lifecycle import (
    TOOL_CALLS,
    abandonment_safe,
    begin_call,
    tracked,
)

if TYPE_CHECKING:
    from novafabric.capture.capsule import CapsuleWriter
    from novafabric.capture.record import ToolSpec

#: The arguments did not fit the signature of a function that a decorator under
#: ``record.tool`` wraps: it may have completed them. The record cannot say what ran.
UNBOUND_REASON = "the arguments could not be matched to the tool's signature"

#: Such a call that ended in ``TypeError``: a refusal of the arguments and an error of
#: the body look the same from here.
UNKNOWN_BODY_REASON = "it is unknown whether the function body ran"

#: A plain call returned something to await. Replay could only hand back a value.
AWAITED_REASON = (
    "the result came from awaiting what the function returned, which replay cannot hand back"
)

#: A plain call returned a thread or process pool future.
FUTURE_REASON = (
    "the result came from a future the function returned, which replay cannot hand back"
)

#: An awaitable that is neither a coroutine nor a future is handed back untouched.
UNWATCHED_REASON = "the function returned an awaitable object, so how the call ended is unknown"

#: A returned coroutine, task or future was cancelled. The function had already run.
CANCELLED_REASON = (
    "what the function returned was cancelled, so how the call ended is unknown"
)

#: The call ended in a ``BaseException`` that is not an ``Exception``.
INTERRUPTED_REASON = (
    "the call was cancelled or interrupted before it ended, so how much of it ran "
    "is unknown"
)

#: Why a record is not servable when payload capture was off.
PAYLOADS_OFF_REASON = (
    "arguments and result were not recorded: payload capture was off at capture "
    "time (capture level below forensic) -- re-capture with payload capture enabled "
    "(NOVA_CAPTURE_LEVEL=forensic) to make this tool servable"
)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


class _Pending:
    """One decorated call between its start and its record."""

    __slots__ = (
        "spec", "call", "tool_call_id", "started", "t0", "boundary", "token", "bound", "later",
    )

    def __init__(self, spec: ToolSpec, call: codec.CanonicalCall, *, bound: bool) -> None:
        self.bound = bound
        #: Why the end of the call is not one replay can serve, when it came later.
        self.later: str | None = None
        self.spec = spec
        self.call = call
        self.tool_call_id = new_ulid()
        self.started = _now()
        self.t0 = time.monotonic()
        self.boundary, self.token = _tool_scope.enter(self.tool_call_id)

    def resume(self) -> None:
        self.token = _tool_scope.resume(self.boundary)

    def close(self) -> int:
        _tool_scope.leave(self.token)
        return self.boundary.nested


_UNREAD = object()


def _error_of(future: asyncio.Future[Any] | concurrent.futures.Future[Any]) -> Any:
    """What a finished, uncancelled future raised, or ``None``.

    ``exception()`` on an asyncio future also marks the error as taken, and asyncio then
    never reports one the workload did not look at. The stored value is read instead.
    """
    error = getattr(future, "_exception", _UNREAD)
    return future.exception() if error is _UNREAD else error


def _verdict(fn: Callable[..., Any]) -> Verdict | None:
    """The hold verdict of this call, when *fn* is a gated body."""
    owner = getattr(fn, "__self__", None)
    return owner.verdict if isinstance(owner, Gate) else None


class PythonToolHook:
    """Registers the capture sink for ``record.tool`` while installed."""

    def __init__(self, writer: CapsuleWriter, parent_span_id: str) -> None:
        self._writer = writer
        self._parent_span_id = parent_span_id
        self._previous: Any = None
        self._installed = False

    def install(self) -> None:
        from novafabric.capture import record

        self._previous = record._set_tool_handler(self)
        self._installed = True

    def uninstall(self) -> None:
        if not self._installed:
            return
        from novafabric.capture import record

        if record._get_tool_handler() is self:
            record._set_tool_handler(self._previous)
        self._previous = None
        self._installed = False

    # ── handler protocol ────────────────────────────────────────────────────

    @tracked(TOOL_CALLS)
    def call(
        self, spec: ToolSpec, fn: Callable[..., Any],
        args: tuple[Any, ...], kwargs: dict[str, Any],
    ) -> Any:
        pending = self._start(spec, args, kwargs)
        if pending is None:
            return fn(*args, **kwargs)
        try:
            value = fn(*args, **kwargs)
        except Exception as exc:
            self._finish(pending, pending.close(), error=exc, verdict=_verdict(fn))
            raise
        except BaseException as exc:
            self._interrupted_call(pending, pending.close(), exc, fn)
            raise
        return self._settle(pending, pending.close(), value, _verdict(fn))

    @tracked(TOOL_CALLS)
    async def call_async(
        self, spec: ToolSpec, fn: Callable[..., Any],
        args: tuple[Any, ...], kwargs: dict[str, Any],
    ) -> Any:
        pending = self._start(spec, args, kwargs)
        if pending is None:
            return await fn(*args, **kwargs)
        try:
            value = await fn(*args, **kwargs)
        except Exception as exc:
            self._finish(pending, pending.close(), error=exc, verdict=_verdict(fn))
            raise
        except BaseException as exc:
            self._interrupted_call(pending, pending.close(), exc, fn)
            raise
        return self._settle(pending, pending.close(), value, _verdict(fn))

    # ── a result that is still to come ──────────────────────────────────────

    def _settle(
        self, pending: _Pending, nested: int, value: Any, verdict: Verdict | None
    ) -> Any:
        """Record a call that returned *value*, and give the caller what it is to get.

        A coroutine or a future has not ended yet: its record is written when it has.
        """
        if inspect.iscoroutine(value):
            pending.later = AWAITED_REASON
            # The call stays open from here: one that is never awaited, or awaited after
            # the capture has ended, leaves its capsule marked incomplete.
            done = begin_call(TOOL_CALLS_STREAM)
            context = contextvars.copy_context()
            return self._when_awaited(pending, value, verdict, done, context)
        threaded = isinstance(value, concurrent.futures.Future)
        if threaded or asyncio.isfuture(value):
            pending.later = FUTURE_REASON if threaded else AWAITED_REASON
            with fail_open("record.tool", TOOL_CALLS_STREAM):
                done = begin_call(TOOL_CALLS_STREAM)
                # A concurrent future calls back in its worker thread, which does not
                # have the capture's context: the record is written in this one.
                context = contextvars.copy_context()
                finish = functools.partial(self._finish_future, pending, verdict, done)
                value.add_done_callback(lambda future: context.run(finish, future))
            return value
        if inspect.isawaitable(value):
            pending.later = UNWATCHED_REASON
        self._finish(pending, nested, value=value, verdict=verdict)
        return value

    @abandonment_safe
    async def _when_awaited(
        self, pending: _Pending, coroutine: Coroutine[Any, Any, Any],
        verdict: Verdict | None, done: Callable[[], bool], context: contextvars.Context,
    ) -> Any:
        # The record goes to the capture that was current when the function returned,
        # wherever the coroutine is awaited: that capture is the one holding the call open.
        try:
            pending.resume()  # the body runs now, so what it records is inside the call
            try:
                value = await coroutine
            except asyncio.CancelledError as exc:
                # The function ran before it returned this: the call is not lost.
                pending.later = CANCELLED_REASON
                context.run(
                    self._finish, pending, pending.close(), error=exc, verdict=verdict
                )
                raise
            except Exception as exc:
                context.run(
                    self._finish, pending, pending.close(), error=exc, verdict=verdict
                )
                raise
            except BaseException as exc:
                context.run(self._interrupted, pending, pending.close(), exc, verdict)
                raise
            context.run(
                self._finish, pending, pending.close(), value=value, verdict=verdict
            )
            return value
        finally:
            done()

    # ── a call that did not end on its own ──────────────────────────────────

    def _interrupted_call(
        self, pending: _Pending, nested: int, error: BaseException,
        fn: Callable[..., Any],
    ) -> None:
        verdict = _verdict(fn)
        # Interrupted while still held: the body never started, so nothing to record.
        if verdict is None and isinstance(getattr(fn, "__self__", None), Gate):
            return
        self._interrupted(pending, nested, error, verdict)

    def _interrupted(
        self, pending: _Pending, nested: int, error: BaseException,
        verdict: Verdict | None,
    ) -> None:
        """A cancellation or an interrupt ended a body that had started."""
        if isinstance(error, GeneratorExit):
            return  # an unfinished coroutine being closed, not how a call ended
        pending.later = INTERRUPTED_REASON
        self._finish(pending, nested, error=error, verdict=verdict)

    def _finish_future(
        self, pending: _Pending, verdict: Verdict | None, done: Callable[[], bool],
        future: asyncio.Future[Any] | concurrent.futures.Future[Any],
    ) -> None:
        try:
            if future.cancelled():
                # The function ran before it returned this: the call is not lost.
                pending.later = CANCELLED_REASON
                self._finish(
                    pending, pending.boundary.nested,
                    error=asyncio.CancelledError(), verdict=verdict,
                )
                return
            error = _error_of(future)
            self._finish(
                pending, pending.boundary.nested,
                value=None if error is not None else future.result(),
                error=error, verdict=verdict,
            )
        finally:
            done()

    # ── recording ───────────────────────────────────────────────────────────

    @staticmethod
    def _start(
        spec: ToolSpec, args: tuple[Any, ...], kwargs: dict[str, Any]
    ) -> _Pending | None:
        """``None`` when no record is to be made; the call still runs."""
        bound = True
        try:
            call = codec.canonical_call(spec.signature, spec.ignore, args, kwargs)
        except TypeError:
            if not spec.may_be_completed:
                return None  # Python refuses such a call before the function's code runs
            bound = False
            call = codec.CanonicalCall(arguments=None, not_canonical=UNBOUND_REASON)
        except Exception:  # noqa: BLE001 -- capture must never block the workload
            call = codec.CanonicalCall(arguments=None, not_canonical="arguments could not be bound")
        if call.arguments is not None:
            # A list or dict argument is the caller's own object, and the record is
            # written after the body, which may change it: keep what it was called with.
            try:
                call = dataclasses.replace(call, arguments=copy.deepcopy(call.arguments))
            except Exception:  # noqa: BLE001 -- capture must never block the workload
                call = codec.CanonicalCall(
                    arguments=None, not_canonical="arguments could not be copied"
                )
        try:
            return _Pending(spec, call, bound=bound)
        except Exception as exc:  # noqa: BLE001 -- counted, never raised into the workload
            note_capture_failure("record.tool", TOOL_CALLS_STREAM, exc)
            return None

    def _finish(
        self, pending: _Pending, nested: int, *,
        value: Any = None, error: BaseException | None = None,
        verdict: Verdict | None = None,
    ) -> None:
        # Recording never raises into the workload; a failure is logged and
        # counted in capture-health.json rather than silently dropped.
        with fail_open("record.tool", TOOL_CALLS_STREAM):
            record = self.build_record(
                pending, nested, value=value, error=error, verdict=verdict
            )
            get_current_writer(self._writer).append_tool_call(record)

    def build_record(
        self, pending: _Pending, nested: int, *,
        value: Any = None, error: BaseException | None = None,
        verdict: Verdict | None = None,
    ) -> dict[str, Any]:
        from novafabric.capture.record import _payloads_enabled

        spec = pending.spec
        payloads = _payloads_enabled()
        ext: dict[str, Any] = {
            codec.TOOL_SURFACE_EXT: codec.TOOL_SURFACE_PYTHON_FUNCTION,
            codec.QUALNAME_EXT: f"{spec.module}:{spec.qualname}",
        }
        if spec.ignore:
            ext[codec.IGNORED_ARGUMENTS_EXT] = sorted(spec.ignore)
        if nested:
            ext[codec.NESTED_RECORDS_EXT] = nested

        reasons: list[str] = []
        call = pending.call
        arguments: dict[str, Any] = {}
        if call.not_canonical is not None:
            reasons.append(call.not_canonical)
        elif payloads:
            arguments = call.arguments or {}
        else:
            ext[codec.ARGUMENTS_DIGEST_EXT] = call.digest
        if not pending.bound and isinstance(error, TypeError):
            reasons.append(UNKNOWN_BODY_REASON)
        if pending.later is not None:
            reasons.append(pending.later)
        if not payloads:
            reasons.append(PAYLOADS_OFF_REASON)
        # Nesting is not a reason (ADR-0306 slice 4): replay serves the boundary
        # and consumes the records marked `within_tool_call_id` as covered.

        finished = _now()
        record: dict[str, Any] = {
            "schema_version": "0.1.0",
            "tool_call_id": pending.tool_call_id,
            "parent_span_id": self._parent_span_id,
            "started_at": pending.started,
            "finished_at": finished,
            "duration_ms": max(0, int((time.monotonic() - pending.t0) * 1000)),
            "tool_name": spec.name,
            "tool_version": spec.version,
            "tool_provider": f"python://{spec.module}",
            "transport": "python",
            "mutates": spec.mutation_class not in ("none", "read-only"),
            "mutation_class": spec.mutation_class,
            "arguments": arguments,
            "arguments_schema_ref": None,
            "result": None,
            "result_schema_ref": None,
            "status": "success",
            "agent_call_id": None,
        }
        if error is not None:
            record["status"] = "error"
            record["error"] = {
                "type": type(error).__name__,
                "message": (
                    exception_text(error) if payloads
                    else NOT_RECORDED_TEXT
                ),
                "traceback_ref": None,
            }
            if type(error).__module__ == "builtins":
                ext[codec.EXCEPTION_BUILTIN_EXT] = True
        else:
            encoded = codec.encode_result(value, keep_value=payloads)
            if encoded.reason:
                reasons.append(encoded.reason)
            if encoded.digest:
                ext[codec.RESULT_DIGEST_EXT] = encoded.digest
            # Kept whenever capture may keep it -- even on a record that is not
            # servable for another reason -- so the value is evidence either way.
            record["result"] = encoded.result
        if verdict is not None:
            ext.update(verdict.extensions())
            if not verdict.executed:
                # Nothing ran, so there is no outcome a replay could serve.
                record["status"] = "denied"
                reasons.append("the call was held and not run")
        if reasons:
            ext[codec.RESULT_CODEC_EXT] = codec.CODEC_NOT_SERVABLE
            ext[codec.NOT_SERVABLE_REASON_EXT] = "; ".join(reasons)
        else:
            ext[codec.RESULT_CODEC_EXT] = codec.CODEC_JSON
        record["extensions"] = ext
        return record
