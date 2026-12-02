"""NovaFabric interceptor for the A2A (Agent-to-Agent) SDK.

Implements ``ClientCallInterceptor`` to capture every ``send_message`` /
``send_message_streaming`` call as a nova capsule.  The A2A task envelope
(task id, sessionId, input message parts, status) is written to
``a2a-tasks.jsonl`` inside the capsule.

Per RFC-0002 §Q4, full A2A protocol-aware capture was deferred until the
spec stabilised.  This adapter is the implementation of that deferred work
against A2A SDK 1.0.x.

``a2a-sdk`` is an **optional** dependency.  :func:`make_interceptor` raises
:class:`ImportError` at call time if not installed.
"""
from __future__ import annotations

import contextvars
import json
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from novafabric._capsule_version import CAPSULE_SCHEMA_VERSION
from novafabric.capture.env import capture_environment, host_info
from novafabric.capture.finalize import finalize_in_process_capsule
from novafabric.capture.process_invocation import attach_facet, begin_adapter_run
from novafabric.capture.record_roles import count_logical_model_calls_in_file
from novafabric.capture.teardown import TeardownSteps, novafabric_version, open_capsule_writer

_CAPTURE_METHODS = frozenset({"send_message", "send_message_streaming"})
#: The capsule-root stream the A2A task envelopes are appended to.
_TASKS_FILE = "a2a-tasks.jsonl"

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

#: Hook ownership now lives in `capture.hooks` itself (ADR-0224): install_all()
#: returns a token, and uninstall_all(token) only tears down for the owner. This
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


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _count_jsonl(path: Path) -> int:
    if not path.exists():
        return 0
    return sum(1 for line in path.read_text().splitlines() if line.strip())


class NovaA2AInterceptor:
    """A2A ClientCallInterceptor that captures send_message calls as capsules.

    Not a subclass of ClientCallInterceptor at definition time so the module
    is importable without ``a2a-sdk`` installed.
    """

    def __init__(self, data_dir: Path) -> None:
        self._data_dir = data_dir
        # method_key -> (writer, run_id, span_id, created_at, t0, agent_name,
        #                hook_token)
        self._pending: dict[
            str, tuple[Any, str, str, str, float, str, str]
        ] = {}
        # method_key -> the process_invocation facet (ADR-0306 Q7)
        self._invocations: dict[str, dict[str, Any] | None] = {}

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
        if args.method not in _CAPTURE_METHODS:
            return

        from novafabric.capture._ulid import new_span_id, new_ulid
        from novafabric.capture.hooks import install_all_or_discard

        # ADR-0306 Q7: counted before the store is opened; under mocked replay
        # the call is not captured.
        adapter_run = begin_adapter_run("a2a")
        if adapter_run.replaying:
            return
        run_id = new_ulid()
        span_id = new_span_id()
        key = f"{args.method}:{run_id}"
        writer = open_capsule_writer(self._data_dir, run_id, hook="a2a")
        if writer is None:  # an unusable capsule store: the call runs uncaptured
            return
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
                "agent": agent_name, "input": _jsonable(args.input),
            })
        except Exception as exc:  # noqa: BLE001 — fail-open (I-3)
            from novafabric.capture.hooks import uninstall_all
            from novafabric.capture.hooks._fail_open import note_capture_failure

            uninstall_all(hook_token)
            note_capture_failure("a2a", "a2a-tasks", exc)
            return

        self._pending[key] = (
            writer, run_id, span_id, created_at, t0, agent_name, hook_token,
        )
        self._invocations[key] = adapter_run.facet
        # after() receives a *different* args object, so the key travels in the
        # task-local ContextVar, not on args. Also stamped on args for the
        # benefit of callers that do reuse one object across both hooks.
        _CALL_KEY.set(key)
        args._nova_key = key

    async def _after(self, args: Any) -> None:
        if args.method not in _CAPTURE_METHODS:
            return
        key = getattr(args, "_nova_key", None) or _CALL_KEY.get()
        # Last resort: an interceptor invoked without a matching before() in
        # this task. Pairing is then a guess, so only take it when exactly one
        # capture for this method is outstanding — guessing between several
        # would silently attach a response to the wrong capsule.
        if key is None:
            outstanding = [k for k in self._pending if k.startswith(f"{args.method}:")]
            if len(outstanding) != 1:
                return
            key = outstanding[0]

        entry = self._pending.pop(key, None)
        invocation = self._invocations.pop(key, None)
        if entry is None:
            return
        _CALL_KEY.set(None)
        writer, run_id, span_id, created_at, t0, agent_name, hook_token = entry

        # Only the capture that installed the global hooks may remove them;
        # otherwise the first call to finish would end wire capture for every
        # other call still in flight. uninstall_all() enforces that from the
        # token, so this is safe even for the call that lost the race.
        from novafabric.capture.hooks import uninstall_all, wire_capture_state
        from novafabric.capture.replay import minimal_replay_policy
        # Read before teardown: uninstall_all forgets the contention record.
        # eval-adapters-query-04: teardown never replaces the call's outcome.
        steps = TeardownSteps("adapter-a2a")
        _wire_state = steps.run(
            "wire-state", lambda: wire_capture_state(hook_token), "unknown"
        )
        steps.do("hooks", lambda: uninstall_all(hook_token))

        # Write A2A task output
        def _append_task_response() -> None:
            writer.append_jsonl(_TASKS_FILE, {
                "direction": "response", "method": args.method,
                "agent": agent_name, "result": _jsonable(args.result),
            })

        steps.do("a2a-tasks", _append_task_response)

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
            "status": "ok",
            "attributes": {"framework": "a2a", "agent": agent_name, "method": args.method},
        }))

        steps.do("env.lock", lambda: writer.write_text("env.lock", yaml.dump(
            capture_environment(created_at=created_at, run_id=run_id), allow_unicode=True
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
            "status": "success",
            "command": [f"@a2a:{agent_name}"],
            "capture_mode": "sdk-decorator",
            "novafabric_version": novafabric_version(),
            "working_directory": str(Path.cwd()).replace(str(Path.home()), "~"),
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
            "exit_code": 0,
            "metadata": {
                "framework": "a2a",
                "agent": agent_name,
                # Say so in the capsule when wire-level hooks were not installed
                # for this call, so a short model-calls/tool-calls stream reads
                # as "not captured", never as "did not happen".
                "wire_capture": _wire_state,
            },
        }
        attach_facet(manifest, invocation)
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
