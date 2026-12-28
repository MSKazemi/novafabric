"""NovaFabric tracing processor for OpenAI Agents SDK.

Registers a ``TracingProcessor`` that captures every agent run as a nova
capsule.  Wire-level HTTP hooks record raw model call bytes alongside the
structured span data the SDK emits.

``openai-agents`` is an **optional** dependency — this module is importable
even when not installed.  :func:`register` raises :class:`ImportError` at
call time if the package is missing.
"""
from __future__ import annotations

import asyncio
import logging
import sys
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from novafabric._capsule_fs import count_capsule_lines as _count_jsonl
from novafabric._capsule_version import CAPSULE_SCHEMA_VERSION
from novafabric._paths import current_dir, recorded_working_directory
from novafabric.adapters._streaming import ABANDONED, CANCELLED
from novafabric.capture.env import capture_environment, host_info
from novafabric.capture.finalize import finalize_in_process_capsule
from novafabric.capture.hooks._fail_open import exception_text
from novafabric.capture.hooks._lifecycle import finaliser_safe
from novafabric.capture.process_invocation import attach_facet, begin_adapter_run
from novafabric.capture.record import _error_message
from novafabric.capture.record_roles import count_logical_model_calls_in_file
from novafabric.capture.secrets import cut_after_redaction
from novafabric.capture.teardown import TeardownSteps, novafabric_version, open_capsule_writer

try:
    from agents.tracing import TracingProcessor as _TracingProcessor
except ImportError:
    _TracingProcessor = object  # type: ignore[assignment, misc]

_log = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


#: An error the SDK records on the agent span (max turns, say) ends the run. One
#: on any other span can be fed back or retried and the run go on; whether it did
#: end the run shows in an exception instead (:class:`_Ending`).
_RUN_ENDING_SPAN_TYPE = "agent"
_ERROR_MESSAGE_MAX = 500
#: Spans that close as one run of an agent does; an exception unwinding through
#: them is that run raising.
_RUN_SPAN_TYPES = ("task", _RUN_ENDING_SPAN_TYPE)
#: A run under one of these is a nested one: its caller can absorb the failure.
_NESTING_SPAN_TYPES = ("function", "guardrail")


@dataclass
class _Ending:
    """How one trace's runs have ended so far."""

    #: ``(exception type, message)`` of the first run or block that raised.
    error: tuple[str, str] | None = None
    #: Why a run stopped without failing: cancelled or abandoned.
    stopped: str | None = None
    #: Ids of tool and guardrail spans, and of everything under them.
    nested: set[str] = field(default_factory=set)
    #: span_id -> exception already being handled when that run span began.
    outer: dict[str, BaseException | None] = field(default_factory=dict)

    def note(self, unwinding: BaseException | None, writer: Any) -> None:
        """Record *unwinding*, the exception leaving a run or a trace block."""
        if unwinding is None:
            return
        if isinstance(unwinding, (asyncio.CancelledError, KeyboardInterrupt)):
            self.stopped = self.stopped or CANCELLED
        elif isinstance(unwinding, GeneratorExit):
            self.stopped = self.stopped or ABANDONED
        elif self.error is None:
            text = cut_after_redaction(exception_text(unwinding), _ERROR_MESSAGE_MAX)
            self.error = (type(unwinding).__name__, _error_message(text, writer))


class NovaCapsuleTracingProcessor(_TracingProcessor):
    """OpenAI Agents SDK TracingProcessor that writes a Nova capsule per trace."""

    def __init__(self, data_dir: Path) -> None:
        self._data_dir = data_dir
        # trace_id -> (writer, run_id, span_id, created_at, t0)
        self._active: dict[str, tuple[Any, str, str, str, float, str]] = {}
        # trace_id -> span type -> errored spans; trace_id -> first run-ending error
        self._span_errors: dict[str, dict[str, int]] = {}
        self._run_error: dict[str, str] = {}
        # trace_id -> how its runs ended, for what no span records as an error
        self._endings: dict[str, _Ending] = {}
        # run_id -> the process_invocation facet (ADR-0306 Q7)
        self._invocations: dict[str, dict[str, Any] | None] = {}
        # run_id -> working directory at trace start; the run may remove it
        self._cwds: dict[str, Path | None] = {}
        # run_id -> exception the caller was already handling when the trace began
        self._outer_errors: dict[str, BaseException | None] = {}

    def on_trace_start(self, trace: Any) -> None:
        from novafabric.capture._ulid import new_span_id, new_ulid
        from novafabric.capture.hooks import install_all_or_discard

        # ADR-0306 Q7: counted before the store is opened; under mocked replay
        # the trace is not captured (the replay's dispatchers serve its calls).
        adapter_run = begin_adapter_run("openai-agents")
        if adapter_run.replaying:
            return
        run_id = new_ulid()
        span_id = new_span_id()
        writer = open_capsule_writer(self._data_dir, run_id, hook="adapter-openai_agents")
        if writer is None:  # an unusable capsule store: this trace runs uncaptured
            return
        writer.record_identity({"framework": "openai_agents"})
        self._invocations[run_id] = adapter_run.facet
        self._cwds[run_id] = current_dir()
        self._outer_errors[run_id] = sys.exception()
        created_at = _now()
        t0 = time.monotonic()
        hook_token = install_all_or_discard(writer=writer, parent_span_id=span_id)
        # Keyed per trace: this processor handles concurrent traces, so the
        # ownership token must travel with the trace, not with the processor.
        self._active[trace.trace_id] = (writer, run_id, span_id, created_at, t0, hook_token)
        self._endings[trace.trace_id] = _Ending()

    @finaliser_safe
    def on_trace_end(self, trace: Any) -> None:
        from novafabric.capture.hooks import uninstall_all, wire_capture_state
        from novafabric.capture.replay import minimal_replay_policy

        entry = self._active.pop(trace.trace_id, None)
        span_errors = self._span_errors.pop(trace.trace_id, {})
        run_error = self._run_error.pop(trace.trace_id, None)
        ending = self._endings.pop(trace.trace_id, None) or _Ending()
        if entry is None:
            return
        writer, run_id, span_id, created_at, t0, hook_token = entry
        # A cancelled run, a ``ModelBehaviorError`` or an exception of the caller's
        # own inside ``with trace(...)`` puts no error on the agent span: the
        # exception still unwinding through the trace's end is the sign of it.
        unwinding = sys.exception()
        if unwinding is not self._outer_errors.pop(run_id, None):
            ending.note(unwinding, writer)
        failed = run_error is not None or ending.error is not None
        stopped = None if failed else ending.stopped
        # eval-adapters-query-04: teardown never replaces the call's outcome.
        steps = TeardownSteps("adapter-openai_agents")
        cwd = self._cwds.pop(run_id, None)
        _wire_state = steps.run(
            "wire-state", lambda: wire_capture_state(hook_token, final=True), "unknown"
        )
        steps.do("hooks", lambda: uninstall_all(hook_token))

        finished_at = _now()
        duration_ms = int((time.monotonic() - t0) * 1000)
        cap_dir = writer.capsule_dir
        # The SDK's Trace carries RunConfig.workflow_name as ``name``.
        workflow_name = (
            getattr(trace, "workflow_name", None) or getattr(trace, "name", None) or "run"
        )

        steps.do("trace", lambda: writer.append_trace_span({
            "span_id": span_id,
            "parent_span_id": None,
            "name": f"novafabric.adapter.openai_agents.{workflow_name}",
            "started_at": created_at,
            "finished_at": finished_at,
            "duration_ms": duration_ms,
            "status": "error" if failed else "ok",
            "attributes": {"framework": "openai-agents", "trace_id": trace.trace_id},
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
            "status": "failure" if failed else "partial" if stopped else "success",
            "command": [f"@openai-agents:{workflow_name}"],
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
            "inputs": [],
            "outputs": [],
            "model_call_count": model_call_count,
            "tool_call_count": tool_call_count,
            "mutating_tool_count": 0,
            "exit_code": 1 if failed else 0,
            "metadata": {"framework": "openai-agents", "wire_capture": _wire_state},
        }
        if stopped:
            manifest["metadata"]["partial_reason"] = stopped
        if span_errors:
            manifest["metadata"]["span_errors"] = span_errors
        if run_error is not None:
            manifest["error"] = {
                "type": "AgentRunError",
                "message": _error_message(run_error, writer),
                "traceback_ref": None,
            }
        elif ending.error is not None:
            error_type, message = ending.error
            manifest["error"] = {
                "type": error_type,
                "message": message,
                "traceback_ref": None,
            }
        attach_facet(manifest, self._invocations.pop(run_id, None))
        # Main scan (after replay.yaml), manifest redaction, lineage, residual
        # pass, evidence_digests, gate and opt-in seal: the path `nova capture`
        # uses. Never raises; a failure — or a failed step above — leaves the capsule
        # unsealed and says why in metadata.finalization_error.
        finalize_in_process_capsule(
            cap_dir, manifest, run_id=run_id, writer=writer,
            incomplete_reason=steps.incomplete_reason,
        )

    def on_span_start(self, span: Any) -> None:
        # Wire hooks capture HTTP bytes; only where a span sits is noted here.
        try:
            ending = self._endings.get(span.trace_id)
            if ending is None:
                return
            span_type = getattr(span.span_data, "type", None)
            if span_type in _NESTING_SPAN_TYPES or span.parent_id in ending.nested:
                ending.nested.add(span.span_id)
            elif span_type in _RUN_SPAN_TYPES:
                ending.outer[span.span_id] = sys.exception()
        except Exception:
            _log.debug("openai_agents: could not read a span", exc_info=True)

    def _note_raised_run(self, span: Any) -> None:
        """Note the exception a run's span is closing under, if any.

        A caller that catches it inside its own ``with trace(...)`` leaves nothing
        unwinding when the trace ends, and the SDK records only some exceptions on
        a span.
        """
        try:
            ending = self._endings.get(span.trace_id)
            if ending is None or span.span_id not in ending.outer:
                return
            unwinding = sys.exception()
            if unwinding is not ending.outer.pop(span.span_id):
                ending.note(unwinding, self._active[span.trace_id][0])
        except Exception:
            _log.debug("openai_agents: could not read how a run ended", exc_info=True)

    def on_span_end(self, span: Any) -> None:
        self._note_span_error(span)
        self._note_raised_run(span)
        # ADR-0209 D2.1 (experimental): the SDK emits typed guardrail span
        # data natively — map it onto the capsule's guardrail_events.jsonl
        # stream via the record façade. Duck-typed and fail-open: any
        # attribute error means no event, never an exception into the SDK.
        # No other span types are consumed in v0.
        try:
            span_data = getattr(span, "span_data", None)
            if span_data is None or getattr(span_data, "type", None) != "guardrail":
                return
            from novafabric.capture import record

            name = getattr(span_data, "name", None)
            triggered = bool(getattr(span_data, "triggered", False))
            record.guardrail(
                guardrail_name=name if isinstance(name, str) and name else "guardrail",
                outcome="blocked" if triggered else "passed",
            )
        except Exception:
            pass  # fail-open (ADR-0021: never block the workload)

    def _note_span_error(self, span: Any) -> None:
        """Count an errored span against its trace; remember a run-ending one.

        Duck-typed and fail-open like the guardrail mapping: a span that does
        not look like an SDK span records nothing.
        """
        try:
            trace_id = getattr(span, "trace_id", None)
            error = getattr(span, "error", None)
            if not isinstance(trace_id, str) or trace_id not in self._active or not error:
                return
            span_type = getattr(getattr(span, "span_data", None), "type", None)
            span_type = span_type if isinstance(span_type, str) and span_type else "unknown"
            counts = self._span_errors.setdefault(trace_id, {})
            counts[span_type] = counts.get(span_type, 0) + 1
            if span_type == _RUN_ENDING_SPAN_TYPE and trace_id not in self._run_error:
                message = error.get("message") if isinstance(error, Mapping) else None
                text = message if isinstance(message, str) and message else "agent run error"
                self._run_error[trace_id] = cut_after_redaction(text, _ERROR_MESSAGE_MAX)
        except Exception:
            pass  # fail-open (ADR-0021: never block the workload)

    def shutdown(self) -> None:
        pass

    def force_flush(self) -> None:
        pass


def register(data_dir: Path | None = None) -> NovaCapsuleTracingProcessor:
    """Register a NovaFabric tracing processor with the OpenAI Agents SDK.

    Call once at application startup before any agent runs.

    Args:
        data_dir: Base directory for capsules.  Defaults to
            ``$NOVAFABRIC_HOME/runs`` or ``.novafabric/runs`` under CWD.

    Returns:
        The registered processor (keep reference to deregister if needed).

    Raises:
        ImportError: If ``openai-agents`` is not installed.

    Usage::

        from novafabric.adapters.openai_agents import register
        register()
        result = await Runner.run(agent, "hello")
    """
    try:
        from agents.tracing import add_trace_processor
    except ImportError:
        raise ImportError(
            "openai-agents is not installed. "
            "Install it with: pip install 'novafabric[openai-agents]'"
        )

    from novafabric._paths import adapter_default_runs_dir

    resolved = data_dir or adapter_default_runs_dir()
    processor = NovaCapsuleTracingProcessor(resolved)
    add_trace_processor(processor)
    return processor


def wrap_tools(
    tools: Iterable[Any],
    mutation_classes: Mapping[str, str] | None = None,
    default_mutation_class: str = "unknown",
) -> list[Any]:
    """Route OpenAI Agents SDK function tools through NovaFabric's tool seam.

    **Experimental** (ADR-0306 slice 3). Returns *tools* with every
    ``FunctionTool`` replaced by a copy whose ``on_invoke_tool`` consults the
    NovaFabric handler first. Under ``nova capture python …`` each call becomes
    one ``tool-calls.jsonl`` record; under a mocked ``nova replay`` of that
    capsule the recorded result is returned and the tool body never runs (an
    unmatched or unservable call is refused, fail closed). Outside capture and
    replay the copies behave exactly like the originals.

    The seam replaces ``FunctionTool.on_invoke_tool``, which the SDK does not
    document as an extension point; it was verified against ``openai-agents``
    0.17.x for ``Runner.run`` and ``run_streamed``, parallel calls,
    ``Agent.clone`` and ``Agent.as_tool``, and a different SDK release may
    break it. Hosted tools and MCP servers pass through unchanged.

    Only capsules with a re-runnable command (``nova capture python …``) can be
    replayed: capsules written by :func:`register` carry a pseudo-command and
    are refused by ``nova replay`` (ADR-0306 open question 7).

    Args:
        tools: The agent's tools.
        mutation_classes: ADR-0012 mutation class per tool name. It gates
            ``--permissive`` and ``replay.yaml`` ``allow: true`` at replay, and
            is declared here, in the workload's code -- never read from a capsule.
        default_mutation_class: Class of every tool not named above.

    Raises:
        ValueError: If a mutation class is not an ADR-0012 class.

    Usage::

        from novafabric.adapters.openai_agents import wrap_tools
        agent = Agent(name="a", tools=wrap_tools([lookup_order], {"lookup_order": "read-only"}))
    """
    from novafabric.adapters._oai_tool_seam import wrap_tools as _wrap_tools

    return _wrap_tools(tools, mutation_classes, default_mutation_class)
