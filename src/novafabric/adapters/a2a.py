"""NovaFabric interceptor for the A2A (Agent-to-Agent) SDK.

Implements ``ClientCallInterceptor`` to capture every ``send_message`` /
``send_message_streaming`` call as a nova capsule.  The A2A task envelope
(task id, sessionId, input message parts, status) is written to
``a2a-tasks.jsonl`` inside the capsule.  The input and the result are stored
only at a payload capture level (``forensic``/``air_gapped``); below it the
stream holds their digests and the task state (ADR-0066 Amendment 1).

Per RFC-0002 §Q4, full A2A protocol-aware capture was deferred until the
spec stabilised.  This adapter is the implementation of that deferred work
against A2A SDK 1.0.x.

In a process a replay re-ran, the interceptor refuses every call instead of
letting it reach the remote agent (:mod:`novafabric.replay._deployed_agent`).

The SDK calls no interceptor hook when a call raises, so the interceptor also
passes ``BaseClient``'s two execute methods through (:func:`_watch_client_errors`)
to record the call as a ``failure`` when it happens.

``a2a-sdk`` is an **optional** dependency.  :func:`make_interceptor` raises
:class:`ImportError` at call time if not installed.
"""
from __future__ import annotations

import asyncio
import contextvars
import functools
import json
import os
import time
from collections.abc import AsyncIterator, Callable
from contextlib import aclosing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from novafabric._capsule_fs import count_capsule_lines as _count_jsonl
from novafabric._capsule_version import CAPSULE_SCHEMA_VERSION
from novafabric._paths import current_dir, recorded_working_directory
from novafabric.adapters._capsule import bounded_error_text
from novafabric.capture import _tool_codec as codec
from novafabric.capture._content_policy import allows_unkeyed_digests, withholds_content
from novafabric.capture._content_projection import NOT_RECORDED_TEXT, WITHHELD_TEXT
from novafabric.capture.env import capture_environment, host_info
from novafabric.capture.finalize import finalize_in_process_capsule
from novafabric.capture.hooks._lifecycle import finaliser_safe
from novafabric.capture.process_invocation import attach_facet, begin_adapter_run
from novafabric.capture.record import _payloads_enabled
from novafabric.capture.record_roles import count_logical_model_calls_in_file
from novafabric.capture.teardown import TeardownSteps, novafabric_version, open_capsule_writer
from novafabric.replay._deployed_agent import refuse_deployed_agent_call

_CAPTURE_METHODS = frozenset({"send_message", "send_message_streaming"})
#: The capsule-root stream the A2A task envelopes are appended to.
_TASKS_FILE = "a2a-tasks.jsonl"

#: ``TaskState`` names that end a ``send_message_streaming`` call: the terminal
#: states and the two in which the agent stops and waits for the caller.
_FINAL_STATES = frozenset({
    "TASK_STATE_COMPLETED", "TASK_STATE_FAILED", "TASK_STATE_CANCELED",
    "TASK_STATE_REJECTED", "TASK_STATE_INPUT_REQUIRED", "TASK_STATE_AUTH_REQUIRED",
})
_FAILED_STATES = frozenset({"TASK_STATE_FAILED", "TASK_STATE_REJECTED"})
#: ``partial_reason`` of a call whose task ended without a final response.
_NO_FINAL_RESPONSE = "no_final_response"
#: ``metadata.partial_reason`` by the last state of a task that has not completed: it
#: was canceled, it waits for the caller, or the agent had not finished when the
#: call's response arrived. A ``send_message`` response is the call's last whatever
#: its state, so the state, not the end of the call, says whether the run succeeded.
_PARTIAL_REASONS = {
    "TASK_STATE_CANCELED": "cancelled",
    "TASK_STATE_INPUT_REQUIRED": "interrupted",
    "TASK_STATE_AUTH_REQUIRED": "interrupted",
    "TASK_STATE_SUBMITTED": _NO_FINAL_RESPONSE,
    "TASK_STATE_WORKING": _NO_FINAL_RESPONSE,
    "TASK_STATE_UNSPECIFIED": _NO_FINAL_RESPONSE,
}

#: Correlates :meth:`NovaA2AInterceptor.before` with its matching ``after``.
#:
#: The SDK does *not* hand the same object to both hooks: ``BaseClient.
#: _execute_with_interceptors`` builds a ``BeforeArgs``, and then builds a
#: **separate** ``AfterArgs`` from the transport result. Anything stashed on
#: the ``before`` args is therefore invisible to ``after``.
#:
#: A ContextVar is the correct carrier because both hooks are awaited inline
#: within the *same* asyncio task, while two concurrent calls run in two tasks
#: with independent contexts — so the pairing survives interleaving, which a
#: single module-level slot would not.
_CALL_KEY: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "novafabric_a2a_call_key", default=None
)

#: The calls ``before()`` opened under the ``BaseClient`` execute method now running,
#: so that an error closes those and never another call's capsule.
_OPENED: contextvars.ContextVar[list[tuple[NovaA2AInterceptor, str]] | None] = (
    contextvars.ContextVar("novafabric_a2a_opened", default=None)
)
#: Marks a ``BaseClient`` method that is already passed through.
_WATCHED = "_novafabric_a2a_watched"

#: Hook ownership now lives in `capture.hooks` itself (ADR-0224): install_all()
#: returns a token, and uninstall_all(token) releases that capture only. This
#: adapter used to carry its own copy of that guard; keeping a second, parallel
#: ownership lock would mean two answers to one question.


def _jsonable(value: Any) -> Any:
    """*value* as plain JSON data: a2a-sdk >= 1.1 passes protobuf messages, not dicts.

    Protobuf → ``MessageToDict`` (field names as in the proto), pydantic → its JSON
    dump, anything else not JSON-native → ``str``. ``json.dumps`` of the raw
    ``SendMessageRequest`` raised, and the SDK awaits interceptors unguarded, so
    every ``send_message`` through the interceptor failed (eval-adapters-query-01).
    """
    try:
        from google.protobuf.json_format import MessageToDict
        from google.protobuf.message import Message
    except ImportError:  # pragma: no cover - protobuf ships with a2a-sdk
        pass
    else:
        if isinstance(value, Message):
            return MessageToDict(value, preserving_proto_field_name=True)
    dump = getattr(value, "model_dump", None)
    if callable(dump):
        return dump(mode="json")
    return json.loads(json.dumps(value, default=str))


def _content(writer: Any, key: str, value: Any) -> dict[str, Any]:
    """The part of a task-stream entry that holds *value*, at the run's capture level.

    At a payload level ``{key: value}``. Below it ``{key}_digest``, taken as the tool
    records take theirs (over the secret-redacted value; none over the size cap).
    ``key`` itself is then absent, so a digest cannot be read as the content. A run under
    a content policy gets the value at every level: the writer stores what it allows.
    """
    plain = _jsonable(value)
    if _payloads_enabled(writer) or not allows_unkeyed_digests(writer):
        return {key: plain}
    digest = codec.encode_result(plain, keep_value=False).digest
    return {f"{key}_digest": digest} if digest else {}


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _task_state(result: Any) -> str | None:
    """The ``TaskState`` name a response carries, or ``None`` when it has none."""
    for field in ("status_update", "task"):
        try:
            if result.HasField(field):
                status = getattr(result, field).status
                enum = status.DESCRIPTOR.fields_by_name["state"].enum_type
                return str(enum.values_by_number[status.state].name)
        except (AttributeError, KeyError, ValueError):  # not that message type
            continue
    return None


def _is_final(method: str, result: Any) -> bool:
    """Whether *result* is the last response of the call.

    ``BaseClient`` calls ``after`` once for every streamed event, so only a
    message or a final task state ends a streaming call. A result that is not a
    protobuf message cannot be told apart and is treated as final.
    """
    if method != "send_message_streaming" or not hasattr(result, "HasField"):
        return True
    try:
        if result.HasField("message"):
            return True
    except ValueError:
        return True
    return _task_state(result) in _FINAL_STATES


@dataclass
class _Call:
    """One in-flight A2A call and the capsule it is being written into."""

    writer: Any
    run_id: str
    span_id: str
    created_at: str
    t0: float
    method: str
    agent_card: Any
    agent_name: str
    hook_token: str
    invocation: dict[str, Any] | None
    steps: TeardownSteps
    previous_key: str | None
    #: Read at ``before()``: the call may remove its working directory.
    cwd: Path | None
    task: asyncio.Task[Any] | None = None
    on_task_done: Callable[[asyncio.Task[Any]], None] | None = None


def _close_raised(
    opened: list[tuple[NovaA2AInterceptor, str]], exc: BaseException
) -> None:
    """Close the calls of an execute method that raised *exc*. Never raises."""
    for interceptor, key in opened:
        try:
            interceptor._close_raised(key, exc)
        except Exception as failure:  # noqa: BLE001 — fail-open (I-3)
            from novafabric.capture.hooks._fail_open import note_capture_failure

            note_capture_failure("a2a", "capsule", failure)


def _watched_call(original: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(original)
    async def call(*args: Any, **kwargs: Any) -> Any:
        opened: list[tuple[NovaA2AInterceptor, str]] = []
        token = _OPENED.set(opened)
        try:
            return await original(*args, **kwargs)
        except (Exception, asyncio.CancelledError) as exc:
            _close_raised(opened, exc)
            raise
        finally:
            _OPENED.reset(token)

    return call


def _watched_stream(original: Callable[..., Any]) -> Callable[..., Any]:
    @functools.wraps(original)
    async def stream(*args: Any, **kwargs: Any) -> AsyncIterator[Any]:
        opened: list[tuple[NovaA2AInterceptor, str]] = []
        async with aclosing(original(*args, **kwargs)) as events:
            while True:
                # Set for this step only: between steps the caller's own calls run.
                token = _OPENED.set(opened)
                try:
                    event = await anext(events)
                except StopAsyncIteration:
                    return
                except (Exception, asyncio.CancelledError) as exc:
                    _close_raised(opened, exc)
                    raise
                finally:
                    _OPENED.reset(token)
                yield event

    return stream


def _watch_client_errors() -> None:
    """Pass ``BaseClient``'s execute methods through, to see a call that raises.

    Both are private SDK methods: where one is absent there is nothing to pass
    through, and the capsule of a raising call closes when its task ends.
    """
    try:
        from a2a.client.base_client import BaseClient
    except ImportError:
        return
    for name, wrap in (
        ("_execute_with_interceptors", _watched_call),
        ("_execute_stream_with_interceptors", _watched_stream),
    ):
        original = getattr(BaseClient, name, None)
        if original is None or getattr(original, _WATCHED, False):
            continue
        wrapper = wrap(original)
        setattr(wrapper, _WATCHED, True)
        setattr(BaseClient, name, wrapper)


def _refused_in_replay(method: str) -> Exception:
    """The error for an A2A call a replay must not send, reported to the replay."""
    # Counted as the capture counted it, so the run numbers stay the same.
    run = begin_adapter_run("a2a") if method in _CAPTURE_METHODS else None
    error = refuse_deployed_agent_call(f"A2A {method}", provider="a2a")
    if run is not None:
        run.replay_finished(1, "failure")
    return error


class NovaA2AInterceptor:
    """A2A ClientCallInterceptor that captures send_message calls as capsules.

    Not a subclass of ClientCallInterceptor at definition time so the module
    is importable without ``a2a-sdk`` installed.
    """

    def __init__(self, data_dir: Path) -> None:
        self._data_dir = data_dir
        # method_key -> the call still awaiting its final response
        self._pending: dict[str, _Call] = {}
        _watch_client_errors()

    async def before(self, args: Any) -> None:
        """A2A ``before`` hook. Never raises: capture must not break the user's call.

        The one exception is strict mode's :class:`ConcurrentCaptureRefused`: an
        operator who asked for strict capture asked for that refusal to be an
        error, and it is raised before anything is written or installed.
        """
        from novafabric.capture.hooks import ConcurrentCaptureRefused
        from novafabric.replay._errors import ReplayDivergenceError

        try:
            await self._before(args)
        except (ConcurrentCaptureRefused, ReplayDivergenceError):
            # A replay divergence (ADR-0306 Q7) fails closed like every
            # dispatcher's: only a mocked replay raises it.
            raise
        except Exception as exc:  # noqa: BLE001 — fail-open (I-3)
            from novafabric.capture.hooks._fail_open import note_capture_failure

            note_capture_failure("a2a", "capsule", exc)

    async def after(self, args: Any) -> None:
        """A2A ``after`` hook. Never raises: capture must not break the user's call."""
        try:
            await self._after(args)
        except Exception as exc:  # noqa: BLE001 — fail-open (I-3)
            from novafabric.capture.hooks._fail_open import note_capture_failure

            note_capture_failure("a2a", "capsule", exc)

    async def _before(self, args: Any) -> None:
        # Before the method filter: cancel_task and the push notification calls
        # change the remote agent's state too.
        if os.environ.get("NOVAFABRIC_REPLAY_MODE"):
            raise _refused_in_replay(args.method)
        if args.method not in _CAPTURE_METHODS:
            return

        from novafabric.capture._ulid import new_span_id, new_ulid
        from novafabric.capture.hooks import install_all_or_discard

        # ADR-0306 Q7: counted before the store is opened.
        adapter_run = begin_adapter_run("a2a")
        run_id = new_ulid()
        span_id = new_span_id()
        key = f"{args.method}:{run_id}"
        writer = open_capsule_writer(self._data_dir, run_id, hook="a2a")
        if writer is None:  # an unusable capsule store: the call runs uncaptured
            return
        writer.record_identity({"framework": "a2a"})
        created_at = _now()
        t0 = time.monotonic()
        agent_name = getattr(args.agent_card, "name", "unknown-agent")
        # Ownership now lives in capture.hooks itself (ADR-0224), so every
        # in-process caller gets the same guarantee rather than each adapter
        # reimplementing it. An empty token means another capture owns the
        # hooks; it is safe to hand straight back to uninstall_all().
        hook_token = install_all_or_discard(writer=writer, parent_span_id=span_id)

        # Write A2A task input. Capture never breaks the call: on any failure the
        # hooks just installed are released and the call proceeds uncaptured.
        # Through the capsule writer: locked, never via a link, and a failed
        # write (disk full) leaves no partial line behind.
        try:
            writer.append_jsonl(_TASKS_FILE, {
                "direction": "request", "method": args.method,
                "agent": agent_name, **_content(writer, "input", args.input),
            }, content=("input",))
        except Exception as exc:  # noqa: BLE001 — fail-open (I-3)
            from novafabric.capture.hooks import uninstall_all
            from novafabric.capture.hooks._fail_open import note_capture_failure

            uninstall_all(hook_token)
            note_capture_failure("a2a", "a2a-tasks", exc)
            return

        call = _Call(
            writer=writer, run_id=run_id, span_id=span_id, created_at=created_at,
            t0=t0, method=args.method, agent_card=args.agent_card,
            agent_name=agent_name, hook_token=hook_token,
            invocation=adapter_run.facet, steps=TeardownSteps("adapter-a2a"),
            previous_key=_CALL_KEY.get(), cwd=current_dir(),
        )
        self._pending[key] = call
        opened = _OPENED.get()
        if opened is not None:
            opened.append((self, key))
        # The SDK calls no hook when the caller stops reading a stream (or, through
        # a client that is not passed through, when the call raises), so the end
        # of the calling task closes what is left.
        # A task that only advances the stream by one event is not that end.
        task = asyncio.current_task()
        if task is not None and type(task.get_coro()).__name__ != "async_generator_asend":
            call.task = task
            call.on_task_done = lambda task: self._close_unfinished(key, task)
            call.task.add_done_callback(call.on_task_done)
        # after() receives a *different* args object, so the key travels in the
        # task-local ContextVar, not on args. Also stamped on args for the
        # benefit of callers that do reuse one object across both hooks.
        _CALL_KEY.set(key)
        args._nova_key = key

    def _find(self, args: Any) -> str | None:
        """The key of the pending call *args* answers."""
        key = getattr(args, "_nova_key", None) or _CALL_KEY.get()
        same_method = [k for k, c in self._pending.items() if c.method == args.method]
        # Last resort: an interceptor invoked without a matching before() in
        # this task. Pairing is then a guess, so only take it when exactly one
        # capture for this method is outstanding — guessing between several
        # would silently attach a response to the wrong capsule.
        if key is None:
            return same_method[0] if len(same_method) == 1 else None
        # Two streams read in turn by one task share the ContextVar; the agent
        # card then tells them apart.
        call = self._pending.get(key)
        if call is not None and call.agent_card is not args.agent_card:
            same_card = [
                k for k in same_method if self._pending[k].agent_card is args.agent_card
            ]
            if len(same_card) == 1:
                return same_card[0]
        return str(key)

    async def _after(self, args: Any) -> None:
        if args.method not in _CAPTURE_METHODS:
            return
        key = self._find(args)
        call = None if key is None else self._pending.get(key)
        if key is None or call is None:
            return

        # Write A2A task output
        def _append_task_response() -> None:
            entry = {
                "direction": "response", "method": args.method,
                "agent": call.agent_name,
                **_content(call.writer, "result", args.result),
            }
            # Without the result a reader could not tell how the task stood.
            state = _task_state(args.result)
            if state and ("result" not in entry or withholds_content(call.writer)):
                entry["state"] = state
            call.writer.append_jsonl(_TASKS_FILE, entry, content=("result",))

        call.steps.do("a2a-tasks", _append_task_response)
        if not _is_final(args.method, args.result):
            # Events arrive between the caller's own work, so the call's scope must
            # not stay in the caller's context (ADR-0224). Its request is already out.
            from novafabric.capture.hooks import detach_capture_scope

            detach_capture_scope(call.hook_token)
            return
        state = _task_state(args.result)
        self._close(
            key,
            failed_state=state if state in _FAILED_STATES else None,
            partial_reason=_PARTIAL_REASONS.get(state or ""),
        )

    def _close_unfinished(self, key: str, task: asyncio.Task[Any]) -> None:
        """Done-callback of the calling task: no final response ever arrived."""
        try:
            self._close(
                key,
                partial_reason="cancelled" if task.cancelled() else _NO_FINAL_RESPONSE,
            )
        except Exception as exc:  # noqa: BLE001 — fail-open (I-3)
            from novafabric.capture.hooks._fail_open import note_capture_failure

            note_capture_failure("a2a", "capsule", exc)

    def _close_raised(self, key: str, exc: BaseException) -> None:
        """The call *key* raised *exc*: a failure, or partial when it was cancelled."""
        call = self._pending.get(key)
        if call is None:
            return
        if isinstance(exc, asyncio.CancelledError):
            self._close(key, partial_reason="cancelled")
            return
        # The message can quote payloads, so only a payload level keeps it.
        message = NOT_RECORDED_TEXT
        if withholds_content(call.writer):
            message = WITHHELD_TEXT
        elif _payloads_enabled(call.writer):
            try:
                message = bounded_error_text(str(exc))
            except Exception:  # noqa: BLE001 — must not replace the caller's exception
                message = "(could not be read)"
        self._close(
            key,
            error={"type": type(exc).__name__, "message": message, "traceback_ref": None},
        )

    @finaliser_safe
    def _close(
        self,
        key: str,
        *,
        failed_state: str | None = None,
        partial_reason: str | None = None,
        error: dict[str, Any] | None = None,
    ) -> None:
        """Release the hooks and write the capsule of call *key*, once."""
        call = self._pending.pop(key, None)
        if call is None:
            return
        if call.task is not None and call.on_task_done is not None:
            call.task.remove_done_callback(call.on_task_done)
        if _CALL_KEY.get() == key:
            # A call made while reading another's stream: hand the slot back.
            _CALL_KEY.set(call.previous_key)
        writer, run_id, span_id = call.writer, call.run_id, call.span_id
        created_at, t0, agent_name = call.created_at, call.t0, call.agent_name
        cwd = call.cwd
        hook_token, steps = call.hook_token, call.steps
        if failed_state is not None:
            error = {
                "type": "A2ATaskError",
                "message": f"the remote task ended in {failed_state}",
                "traceback_ref": None,
            }
        failed = error is not None
        status = "failure" if failed else "partial" if partial_reason else "success"

        # Only the capture that installed the global hooks may remove them;
        # otherwise the first call to finish would end wire capture for every
        # other call still in flight. uninstall_all() enforces that from the
        # token, so this is safe even for the call that lost the race.
        from novafabric.capture.hooks import uninstall_all, wire_capture_state
        from novafabric.capture.replay import minimal_replay_policy
        # Read before teardown: uninstall_all forgets the contention record.
        # eval-adapters-query-04: teardown never replaces the call's outcome.
        _wire_state = steps.run(
            "wire-state", lambda: wire_capture_state(hook_token, final=True), "unknown"
        )
        steps.do("hooks", lambda: uninstall_all(hook_token))

        finished_at = _now()
        duration_ms = int((time.monotonic() - t0) * 1000)
        cap_dir = writer.capsule_dir

        steps.do("trace", lambda: writer.append_trace_span({
            "span_id": span_id,
            "parent_span_id": None,
            "name": f"novafabric.adapter.a2a.{agent_name}",
            "started_at": created_at,
            "finished_at": finished_at,
            "duration_ms": duration_ms,
            "status": "error" if failed else "ok",
            "attributes": {"framework": "a2a", "agent": agent_name, "method": call.method},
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
            "tool-calls", lambda: _count_jsonl(cap_dir / "tool-calls.jsonl"), 0
        )
        host: dict[str, Any] = steps.run("host", host_info, {})

        manifest: dict[str, Any] = {
            "schema_version": CAPSULE_SCHEMA_VERSION,
            "run_id": run_id,
            "created_at": created_at,
            "finished_at": finished_at,
            "duration_ms": duration_ms,
            "status": status,
            "command": [f"@a2a:{agent_name}"],
            "capture_mode": "sdk-decorator",
            "novafabric_version": novafabric_version(),
            "working_directory": recorded_working_directory(cwd),
            "host": host,
            "environment_ref": "env.lock",
            "replay_policy_ref": "replay.yaml",
            "redaction_proof_ref": "redaction-proof.json",
            "trace_ref": "trace.jsonl",
            "trace_root_span_id": span_id,
            "model_calls_ref": "model-calls.jsonl",
            "tool_calls_ref": "tool-calls.jsonl",
            "assets_ref": "assets.jsonl",
            # A bare `a2a_tasks_ref` is not a run-capsule property, and the
            # schema is additionalProperties:false — it made every capsule this
            # adapter wrote fail `nova validate`. The A2A task stream is
            # third-party protocol data, so it belongs under `extensions`,
            # keyed by reverse DNS.
            "extensions": {"io.a2aproject": {"tasks_ref": _TASKS_FILE}},
            "inputs": [],
            "outputs": [],
            "model_call_count": model_call_count,
            "tool_call_count": tool_call_count,
            "mutating_tool_count": 0,
            "exit_code": 1 if failed else 0,
            "metadata": {
                "framework": "a2a",
                "agent": agent_name,
                # Say so in the capsule when wire-level hooks were not installed
                # for this call, so a short model-calls/tool-calls stream reads
                # as "not captured", never as "did not happen".
                "wire_capture": _wire_state,
            },
        }
        if partial_reason:
            manifest["metadata"]["partial_reason"] = partial_reason
        if error is not None:
            manifest["error"] = error
        attach_facet(manifest, call.invocation)
        # Main scan (after replay.yaml), manifest redaction, lineage, residual
        # pass, evidence_digests, gate and opt-in seal: the path `nova capture`
        # uses. Never raises; a failure — or a failed step above — leaves the capsule
        # unsealed and says why in metadata.finalization_error.
        finalize_in_process_capsule(
            cap_dir, manifest, run_id=run_id, writer=writer,
            incomplete_reason=steps.incomplete_reason,
        )


def make_interceptor(data_dir: Path | None = None) -> NovaA2AInterceptor:
    """Create a NovaFabric interceptor for the A2A SDK client.

    Pass the returned interceptor to the ``interceptors=`` argument of
    ``ClientFactory.create`` / ``create_from_url``.

    Args:
        data_dir: Base directory for capsules.

    Raises:
        ImportError: If ``a2a-sdk`` is not installed.

    Usage (a2a-sdk 1.0.x)::

        from a2a.client import ClientConfig, ClientFactory

        from novafabric.adapters.a2a import make_interceptor

        factory = ClientFactory(ClientConfig(httpx_client=httpx_client))
        client = await factory.create_from_url(
            "http://agent:8080", interceptors=[make_interceptor()]
        )
    """
    try:
        import a2a.client.interceptors  # noqa: F401
    except ImportError:
        raise ImportError(
            "a2a-sdk is not installed. "
            "Install it with: pip install 'novafabric[a2a]'"
        )

    from novafabric._paths import adapter_default_runs_dir

    resolved = data_dir or adapter_default_runs_dir()
    return NovaA2AInterceptor(resolved)
