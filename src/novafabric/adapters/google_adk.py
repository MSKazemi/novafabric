"""NovaFabric plugin for Google ADK.

Implements the ADK ``BasePlugin`` interface to capture every Runner
invocation as a nova capsule (:func:`make_plugin`), and -- experimental,
ADR-0306 slice 3 -- a tool plugin (:func:`make_tool_plugin`) that records each
ADK tool call under ``nova capture`` and serves it from the capsule under a
mocked ``nova replay``, before the tool body runs.

``google-adk`` is an **optional** dependency.  :func:`make_plugin` and
:func:`make_tool_plugin` raise :class:`ImportError` at call time if the package
is missing.
"""
from __future__ import annotations

import asyncio
import logging
import sys
import time
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml

from novafabric._capsule_fs import count_capsule_lines as _count_jsonl
from novafabric._capsule_version import CAPSULE_SCHEMA_VERSION
from novafabric._paths import current_dir, recorded_working_directory
from novafabric.adapters._streaming import ABANDONED, CANCELLED
from novafabric.capture._locks import CaptureLock
from novafabric.capture.env import capture_environment, host_info
from novafabric.capture.finalize import finalize_in_process_capsule
from novafabric.capture.hooks import ConcurrentCaptureRefused
from novafabric.capture.hooks._fail_open import exception_text, note_capture_failure
from novafabric.capture.hooks._lifecycle import finaliser_safe
from novafabric.capture.process_invocation import attach_facet, begin_adapter_run
from novafabric.capture.record import _error_message
from novafabric.capture.record_roles import count_logical_model_calls_in_file
from novafabric.capture.secrets import cut_after_redaction
from novafabric.capture.teardown import TeardownSteps, novafabric_version, open_capsule_writer

_log = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


#: Upper bound on invocations in flight through one plugin. A Runner serves
#: every invocation through a single plugin instance; a caller whose runs never
#: finish (or never reach a callback) must not grow this without bound. Past the
#: cap an invocation is simply not captured — fail-open, the run is unaffected.
_MAX_LIVE_INVOCATIONS = 64

#: ADK's cancel message when the synchronous ``Runner.run`` caller stops reading:
#: a close, not a cancellation (``after_run`` follows).
_CALLER_CLOSED_EARLY = "adk-runner-caller-closed-early"

#: Code of the event ADK itself writes to seal a cancelled or aborted run.
_ABORT_EVENT_CODE = "INVOCATION_ABORTED"


class InvocationLimitReached(RuntimeError):
    """An invocation ran uncaptured: too many were already in flight."""


class _Run:
    """State of ONE in-flight invocation (never shared between invocations)."""

    __slots__ = (
        "writer", "run_id", "span_id", "created_at", "t0", "hook_token", "invocation",
        "task", "on_task_done", "cwd", "event_errors", "context", "caller",
        "caller_cancels", "outer_error", "cut_off",
    )

    def __init__(
        self, writer: Any, run_id: str, span_id: str, created_at: str, t0: float, hook_token: str,
        invocation: dict[str, Any] | None = None,
    ) -> None:
        #: ADR-0306 Q7: the process_invocation facet, so replay can re-run it.
        self.invocation = invocation
        self.cwd = current_dir()  # read at start: the run may remove it
        self.writer = writer
        self.run_id = run_id
        self.span_id = span_id
        self.created_at = created_at
        self.t0 = t0
        self.hook_token = hook_token
        #: The task that drives the invocation, watched for a run ADK never ends.
        self.task: asyncio.Task[Any] | None = None
        self.on_task_done: Any = None
        #: author -> (error_code, error_message) of its last error event, until
        #: that author answers. Per author: parallel agents interleave events.
        self.event_errors: dict[str, tuple[str, str]] = {}
        #: ADK's InvocationContext, the task that started the run, and what that
        #: task was already unwinding from, to tell how the run ends.
        self.context: Any = None
        self.caller: asyncio.Task[Any] | None = None
        self.caller_cancels = 0
        self.outer_error: BaseException | None = None
        #: One per agent cancelled from inside itself: (session events seen by
        #: then, the names that can still answer for it -- its own and every
        #: agent's above it).
        self.cut_off: list[tuple[int, frozenset[str]]] = []


def _pick(ctx: Any, invocation_context: Any) -> Any:
    return invocation_context if invocation_context is not None else ctx


def _invocation_key(ctx: Any) -> str:
    inv = getattr(ctx, "invocation_id", None)
    return str(inv) if inv is not None else f"ctx-{id(ctx)}"


def _is_cancellation(unwinding: BaseException | None) -> bool:
    return (
        isinstance(unwinding, asyncio.CancelledError)
        and unwinding.args[:1] != (_CALLER_CLOSED_EARLY,)
    )


def _is_sync_run(task: asyncio.Task[Any]) -> bool:
    """True for the task ``Runner.run`` drives the invocation in.

    Only ADK can cancel it, and does when the caller stops reading. That cancel's
    message is gone by the time ADK's root task, where the agents run, unwinds, so
    the task is told by its coroutine's name. Were ADK to rename it, such a run
    would read as cancelled.
    """
    return getattr(task.get_coro(), "__name__", None) == "_invoke_run_async"


def _concludes(event: Any) -> bool | None:
    """Whether *event* leaves its author nothing to do; ``None`` if it says neither.

    ADK's ``is_final_response`` is not enough: it holds for an event whose code
    has not run yet, and for a tool result that transfers to another agent.
    """
    if event.error_code:
        return False
    if event.actions.transfer_to_agent:
        return False
    if event.actions.escalate:
        return True
    parts = getattr(event.content, "parts", None)
    if not parts:  # a workflow node's output, or only state
        return True if getattr(event, "output", None) is not None else None
    code_to_run = False
    for part in parts:
        if part.executable_code is not None:
            code_to_run = True
        elif part.code_execution_result is not None:
            code_to_run = False
    return not code_to_run and bool(event.is_final_response())


def _nothing_can_follow(context: Any, event: Any) -> bool:
    """True when ADK has nothing left to run after the concluding *event*.

    In a sequential, loop, parallel or custom agent, and for a task or
    single-turn sub-agent, work can follow one agent's answer, and so can an
    ``after_agent_callback``. Only an ``LlmAgent`` under nothing but ``LlmAgent``,
    none with such a callback, ends the run with it.
    """
    from google.adk.agents import LlmAgent

    if event.long_running_tool_ids:  # the call may not even have run
        return False
    agent = context.agent.root_agent.find_agent(event.author) if context.agent else None
    if agent is None:
        return False
    while agent is not None:
        if (
            not isinstance(agent, LlmAgent)
            or agent.mode in ("task", "single_turn")
            or agent.after_agent_callback
        ):
            return False
        agent = agent.parent_agent
    return True


def _session_events(context: Any) -> list[Any]:
    return list(getattr(getattr(context, "session", None), "events", None) or ())


def _shortfall(run: _Run, context: Any) -> str | None:
    """Why a run ADK reports as ended is not a success, or ``None`` when it is.

    ADK reports the end of a finished run, but also of one the caller stopped
    reading, one that was aborted, and one where it swallowed a cancellation from
    a model or a tool. So success is what must have been observed:

    * the last of the run's session events to say anything concludes it: an
      answer, an escalation, a node's output or a pause for a long-running tool,
      with no call, code or transfer still to run; and
    * if the run was read to its end, every agent cancelled from inside itself
      was answered for afterwards, by itself or by an agent above it;
    * if instead the caller closed it early, nothing could have followed that
      event. ADK's own clean-up cancels agents then, so that says nothing.

    A live run read to its end needs no concluding event: audio is not kept in
    the session, so a finished turn may leave nothing there to observe.
    """
    if getattr(context, "is_aborted", False) is True:
        return CANCELLED
    unwinding = sys.exception()
    # A close, not the caller's own ``except`` block the run is read in.
    early = unwinding is not run.outer_error and isinstance(
        unwinding, (GeneratorExit, asyncio.CancelledError)
    )
    if early and _is_cancellation(unwinding):
        return CANCELLED

    events = _session_events(context)
    mine = [
        (at, event) for at, event in enumerate(events)
        if event.invocation_id == context.invocation_id and event.author != "user"
    ]
    for cut_at, answerers in () if early else run.cut_off:
        if not any(
            at >= cut_at and event.author in answerers and _concludes(event)
            for at, event in mine
        ):
            return CANCELLED
    if not early and getattr(context, "live_request_queue", None) is not None:
        return None
    last, concluded = None, False
    for _, event in reversed(mine):
        verdict = _concludes(event)
        if verdict is not None:
            last, concluded = event, verdict
            break
    if not concluded:
        return ABANDONED if early else "no_final_response"
    if early and not _nothing_can_follow(context, last):
        return ABANDONED
    return None


class NovaAdkPlugin:
    """ADK plugin that captures each runner invocation as a nova capsule.

    One plugin instance serves every invocation of its ``Runner``, concurrently
    when the caller gathers several ``run_async`` calls, so per-run state is
    keyed by ``invocation_id`` and never held on ``self`` as a single slot
    (ADR-0224 D3). Each invocation's hooks scope is bound in the task that runs
    ``before_run_callback``, which is the task that drives the agent.

    ADK calls plugin callbacks by keyword (``invocation_context=``) and
    registers plugins by ``.name``; both are honoured. A positional ``ctx`` is
    still accepted. Not a subclass of BasePlugin at definition time so the
    module is importable without ``google-adk`` installed.
    """

    name = "novafabric"

    def __init__(self, data_dir: Path) -> None:
        self._data_dir = data_dir
        self._runs: dict[str, _Run] = {}
        self._lock = CaptureLock()

    async def before_run_callback(
        self, ctx: Any = None, *, invocation_context: Any = None, **kwargs: Any
    ) -> None:
        from novafabric.replay._errors import ReplayDivergenceError

        try:
            context = _pick(ctx, invocation_context)
            key = _invocation_key(context)
            self._begin(key)
            self._watch_task(key, context)
        except (ConcurrentCaptureRefused, ReplayDivergenceError):
            # strict mode is an explicit operator request to refuse; a replay
            # divergence (ADR-0306 Q7) fails closed like every dispatcher's
            raise
        except Exception as exc:  # noqa: BLE001 -- the run goes on, the loss is counted
            note_capture_failure("google-adk", "capsule", exc)

    def _begin(self, key: str) -> None:
        from novafabric.capture._ulid import new_span_id, new_ulid
        from novafabric.capture.hooks import install_all_or_discard

        with self._lock:
            if key in self._runs:
                return
            if len(self._runs) >= _MAX_LIVE_INVOCATIONS:
                note_capture_failure("google-adk", "capsule", InvocationLimitReached())
                return
            # Reserve the slot so a racing duplicate or the cap check sees it.
            self._runs[key] = None  # type: ignore[assignment]
        try:
            # ADR-0306 Q7: counted before the store is opened; under mocked
            # replay the invocation is not captured.
            adapter_run = begin_adapter_run("google-adk")
            if adapter_run.replaying:
                with self._lock:
                    self._runs.pop(key, None)
                return
            run_id, span_id = new_ulid(), new_span_id()
            writer = open_capsule_writer(self._data_dir, run_id, hook="adapter-google_adk")
            if writer is None:  # an unusable capsule store: this invocation runs uncaptured
                with self._lock:
                    self._runs.pop(key, None)
                return
            writer.record_identity({"framework": "google_adk"})
            created_at, t0 = _now(), time.monotonic()
            token = install_all_or_discard(writer=writer, parent_span_id=span_id)
            run = _Run(writer, run_id, span_id, created_at, t0, token, adapter_run.facet)
        except BaseException:
            with self._lock:
                self._runs.pop(key, None)
            raise
        with self._lock:
            self._runs[key] = run

    def _watch_task(self, key: str, context: Any) -> None:
        """Note who started the run, and close it if that task ends and no callback has.

        ADK calls neither ``after_run`` nor ``on_run_error`` when the task is
        cancelled from outside (a timeout, a dropped request), which would leave
        the wire hooks claimed and no capsule written.
        """
        task = asyncio.current_task()
        with self._lock:
            run = self._runs.get(key)
        if task is None or run is None or run.caller is not None:
            return
        run.context, run.caller = context, task
        run.caller_cancels, run.outer_error = task.cancelling(), sys.exception()
        # A task that only advances the generator by one step ends long before
        # the invocation does.
        if type(task.get_coro()).__name__ == "async_generator_asend":
            return

        def _on_done(done: asyncio.Task[Any]) -> None:
            # Never a success: ADK did not report the run's end. A caller that
            # stopped reading and one that caught a timeout look the same here.
            if done.cancelled():
                reason = ABANDONED if _is_sync_run(done) else CANCELLED
            else:
                reason = "no_final_response"
            self._close(key, None, partial=reason)

        run.task, run.on_task_done = task, _on_done
        task.add_done_callback(_on_done)

    async def before_model_callback(
        self, *, callback_context: Any = None, llm_request: Any = None, **kwargs: Any
    ) -> None:
        self._enter(callback_context)

    async def before_tool_callback(
        self, *, tool: Any = None, tool_args: Any = None, tool_context: Any = None,
        **kwargs: Any,
    ) -> None:
        self._enter(tool_context)

    def _enter(self, ctx: Any) -> None:
        """Bind the calling task to *ctx*'s invocation again (ADR-0224).

        An invocation's generator shares its caller's context, so another one
        stepped in the same task may have bound it since. ADK names the
        invocation just before each model and tool call.
        """
        try:
            with self._lock:
                run = self._runs.get(_invocation_key(ctx))
            if run is None:
                return
            from novafabric.capture.hooks import enter_capture_scope

            enter_capture_scope(run.hook_token)
        except Exception:
            _log.debug("google_adk: could not enter a capture scope", exc_info=True)

    async def after_run_callback(
        self, ctx: Any = None, *, invocation_context: Any = None, **kwargs: Any
    ) -> None:
        context = _pick(ctx, invocation_context)
        reason: str | None = "no_final_response"  # unless success is observed
        try:
            with self._lock:
                run = self._runs.get(_invocation_key(context))
            if run is not None:
                reason = _shortfall(run, context)
        except Exception as exc:  # noqa: BLE001 -- the run goes on, the loss is counted
            note_capture_failure("google-adk", "capsule", exc)
        self._close(_invocation_key(context), None, partial=reason)

    async def after_agent_callback(
        self, *, agent: Any = None, callback_context: Any = None, **kwargs: Any
    ) -> None:
        """Note an agent cancelled from inside, and close a run being cancelled.

        ADK reports no end of run for the latter. :meth:`on_event_callback` sees
        its abort event; this covers an ADK that writes none. A cancellation the
        run survives (a sibling branch, a timeout inside an agent) closes
        nothing: :func:`_shortfall` judges it at the end.
        """
        unwinding = sys.exception()
        if not _is_cancellation(unwinding):
            return
        try:
            key = _invocation_key(callback_context)
            with self._lock:
                run = self._runs.get(key)
            if run is None or unwinding is run.outer_error:  # the caller's, handled
                return
            # Code that cancels an agent's task (a timeout, a first-answer-wins
            # race) means to drop it. An agent nobody cancelled did not finish.
            task = asyncio.current_task()
            if task is None or task.cancelling() <= (
                run.caller_cancels if task is run.caller else 0
            ):
                answerers, above = set(), agent
                while above is not None:
                    answerers.add(str(getattr(above, "name", "")))
                    above = getattr(above, "parent_agent", None)
                run.cut_off.append((len(_session_events(run.context)), frozenset(answerers)))
            if run.caller is None or _is_sync_run(run.caller):
                return  # a caller that stopped reading: ``after_run`` follows
            from google.adk.agents import BaseAgent, LlmAgent

            root = getattr(run.context, "agent", None)
            # An LlmAgent tree runs in a task of ADK's, where only the caller's
            # cancellation reaches the caller's task: any agent will do, such as
            # a transfer target. In the caller's own task, an agent's inner
            # timeout looks the same, so only the run's first agent counts.
            in_adks_task = asyncio.current_task() is not run.caller and isinstance(
                getattr(root, "root_agent", None), LlmAgent
            )
            if (
                not in_adks_task
                and isinstance(root, BaseAgent)
                and getattr(agent, "name", None) != root.name
            ):
                return
            if run.caller.cancelling() > run.caller_cancels:
                self._close(key, None, partial=CANCELLED)
        except Exception as exc:  # noqa: BLE001 -- the run goes on, the loss is counted
            note_capture_failure("google-adk", "capsule", exc)

    async def on_run_error_callback(
        self,
        ctx: Any = None,
        *,
        invocation_context: Any = None,
        error: BaseException | None = None,
        **kwargs: Any,
    ) -> None:
        """ADK runs ``after_run`` only on success; failures arrive here."""
        self._end(_pick(ctx, invocation_context), error or RuntimeError("run failed"))

    def _end(self, ctx: Any, error: BaseException | None) -> None:
        self._close(_invocation_key(ctx), error)

    def _close(self, key: str, error: BaseException | None, partial: str | None = None) -> None:
        with self._lock:
            run = self._runs.pop(key, None)
        if run is None:
            return
        if run.task is not None:
            run.task.remove_done_callback(run.on_task_done)
        try:
            self._finish(run, key, error, partial)
        except Exception as exc:  # noqa: BLE001 -- the run goes on, the loss is counted
            note_capture_failure("google-adk", "capsule", exc)

    @finaliser_safe
    def _finish(
        self, run: _Run, inv_key: str, error: BaseException | None, partial: str | None = None
    ) -> None:
        from novafabric.capture.hooks import uninstall_all, wire_capture_state
        from novafabric.capture.replay import minimal_replay_policy

        writer = run.writer
        # BEFORE teardown: uninstall_all forgets the contention record.
        # eval-adapters-query-04: a failed step is recorded and the capsule still
        # scanned, never abandoned unscanned with only a debug log line.
        steps = TeardownSteps("adapter-google_adk")
        wire_state = steps.run(
            "wire-state",
            lambda: wire_capture_state(run.hook_token, final=True),
            "unknown",
        )
        steps.do("hooks", lambda: uninstall_all(run.hook_token))

        finished_at = _now()
        duration_ms = int((time.monotonic() - run.t0) * 1000)
        cap_dir = writer.capsule_dir
        # ADK ends a run whose model refused or cut the answer as a finished one,
        # and a caller may stop reading right after it.
        event_error = None
        if error is None:
            event_error = next(iter(run.event_errors.values()), None)
        failed = error is not None or event_error is not None

        steps.do("trace", lambda: writer.append_trace_span({
            "span_id": run.span_id,
            "parent_span_id": None,
            "name": "novafabric.adapter.google_adk.run",
            "started_at": run.created_at,
            "finished_at": finished_at,
            "duration_ms": duration_ms,
            "status": "error" if failed else "ok",
            "attributes": {"framework": "google-adk"},
        }))

        run_id, created_at = run.run_id, run.created_at
        steps.do("env.lock", lambda: writer.write_text("env.lock", yaml.dump(
            capture_environment(created_at=created_at, run_id=run_id, cwd=run.cwd),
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
            "status": "failure" if failed else "partial" if partial else "success",
            "command": ["@google-adk:run"],
            "capture_mode": "sdk-decorator",
            "novafabric_version": novafabric_version(),
            "working_directory": recorded_working_directory(run.cwd),
            "host": host,
            "environment_ref": "env.lock",
            "replay_policy_ref": "replay.yaml",
            "redaction_proof_ref": "redaction-proof.json",
            "trace_ref": "trace.jsonl",
            "trace_root_span_id": run.span_id,
            "model_calls_ref": "model-calls.jsonl",
            "tool_calls_ref": "tool-calls.jsonl",
            "assets_ref": "assets.jsonl",
            "inputs": [],
            "outputs": [],
            "model_call_count": model_call_count,
            "tool_call_count": tool_call_count,
            "mutating_tool_count": 0,
            "exit_code": 1 if failed else 0,
            "metadata": {
                "framework": "google-adk",
                "wire_capture": wire_state,
                "adk_invocation_id": inv_key,
            },
        }
        if partial and not failed:
            manifest["metadata"]["partial_reason"] = partial
        if error is not None:
            manifest["error"] = {
                "type": type(error).__name__,
                "message": _error_message(cut_after_redaction(exception_text(error), 500), writer),
                "traceback_ref": None,
            }
        elif event_error is not None:
            code, text = event_error
            detail = _error_message(cut_after_redaction(text, 500), writer)
            manifest["error"] = {
                "type": "AdkEventError",
                "message": f"the run ended with error_code {code}: {detail}",
                "traceback_ref": None,
            }
        attach_facet(manifest, run.invocation)
        # Main scan (after replay.yaml), manifest redaction, lineage, residual
        # pass, evidence_digests, gate and opt-in seal: the path `nova capture`
        # uses. Never raises; a failure — or a failed step above — leaves the capsule
        # unsealed and says why in metadata.finalization_error.
        finalize_in_process_capsule(
            cap_dir, manifest, run_id=run_id, writer=writer,
            incomplete_reason=steps.incomplete_reason,
        )

    async def on_event_callback(
        self, ctx: Any = None, event: Any = None, *, invocation_context: Any = None,
        **kwargs: Any,
    ) -> None:
        """Note an error event; wire hooks capture model/tool events themselves.

        ADK's abort event is not an error of the run. It arrives here while the
        cancellation is still unwinding, before the caller sees it, wherever the
        run was: closing on it releases the wire hooks even when the caller's
        task goes on, as it does after ``asyncio.timeout``. A run stopped with
        ``abort_signal`` unwinds nothing and ends in ``after_run``.
        """
        try:
            key = _invocation_key(_pick(ctx, invocation_context))
            with self._lock:
                run = self._runs.get(key)
            if run is None:
                return
            author = str(getattr(event, "author", "") or "")
            code = getattr(event, "error_code", None)
            if str(getattr(code, "value", code)) == _ABORT_EVENT_CODE:
                if _is_cancellation(sys.exception()):
                    self._close(key, None, partial=CANCELLED)
                return
            if code:
                run.event_errors[author] = (
                    str(getattr(code, "value", code))[:64],
                    str(getattr(event, "error_message", "") or ""),
                )
            elif getattr(event, "content", None) is not None:
                run.event_errors.pop(author, None)
        except Exception as exc:  # noqa: BLE001 -- the run goes on, the loss is counted
            note_capture_failure("google-adk", "capsule", exc)


def make_plugin(data_dir: Path | None = None) -> NovaAdkPlugin:
    """Create a NovaFabric plugin for Google ADK Runner.

    Pass the returned plugin to ``Runner(plugins=[plugin])``.

    Args:
        data_dir: Base directory for capsules.

    Raises:
        ImportError: If ``google-adk`` is not installed.

    Usage::

        from novafabric.adapters.google_adk import make_plugin
        from google.adk.runners import Runner
        runner = Runner(agent=my_agent, session_service=svc, plugins=[make_plugin()])
    """
    try:
        from google.adk.plugins.base_plugin import BasePlugin
    except ImportError:
        raise ImportError(
            "google-adk is not installed. "
            "Install it with: pip install 'novafabric[google-adk]'"
        )

    from novafabric._paths import adapter_default_runs_dir

    resolved = data_dir or adapter_default_runs_dir()

    class _AdkPlugin(NovaAdkPlugin, BasePlugin):
        """NovaAdkPlugin on ADK's BasePlugin, so every callback ADK looks up by
        name exists (the base supplies the no-op defaults we do not override)."""

        def __init__(self, data_dir: Path) -> None:
            BasePlugin.__init__(self, name=NovaAdkPlugin.name)
            NovaAdkPlugin.__init__(self, data_dir)

    return _AdkPlugin(resolved)


def make_tool_plugin(
    mutation_classes: Mapping[str, str] | None = None,
    *,
    default_mutation_class: str = "unknown",
) -> Any:
    """Create the NovaFabric ADK **tool** plugin (ADR-0306 slice 3, experimental).

    Pass it **first** in ``Runner(plugins=[...])`` -- ADK stops at the first
    plugin that answers a callback. It does nothing on its own: under
    ``nova capture python …`` each ADK tool call becomes one
    ``tool-calls.jsonl`` record; under a mocked ``nova replay`` of that capsule
    the recorded result is returned through ADK's documented
    ``before_tool_callback`` short-circuit and the tool body never runs (an
    unmatched or unservable call is refused, fail closed). Outside capture and
    replay every callback returns ``None``.

    Only capsules with a re-runnable command (``nova capture python …``) can be
    replayed: capsules written by :func:`make_plugin` carry a pseudo-command and
    are refused by ``nova replay`` (ADR-0306 open question 7).

    Args:
        mutation_classes: ADR-0012 mutation class per tool name. It gates
            ``--permissive`` and ``replay.yaml`` ``allow: true`` at replay, and
            is declared here, in the workload's code -- never read from a capsule.
        default_mutation_class: Class of every tool not named above.

    Raises:
        ImportError: If ``google-adk`` is not installed.
        ValueError: If a mutation class is not an ADR-0012 class.

    Usage::

        from novafabric.adapters.google_adk import make_tool_plugin
        runner = Runner(agent=agent, session_service=svc, plugins=[
            make_tool_plugin({"lookup_order": "read-only"}),
        ])
    """
    try:
        from google.adk.plugins.base_plugin import BasePlugin
    except ImportError:
        raise ImportError(
            "google-adk is not installed. "
            "Install it with: pip install 'novafabric[google-adk]'"
        )

    from novafabric.adapters._adk_tool_seam import AdkToolSeamPlugin

    class _AdkToolPlugin(AdkToolSeamPlugin, BasePlugin):
        """The tool seam on ADK's BasePlugin (its no-op defaults fill the rest)."""

        def __init__(
            self, classes: Mapping[str, str] | None, default_class: str
        ) -> None:
            BasePlugin.__init__(self, name=AdkToolSeamPlugin.name)
            AdkToolSeamPlugin.__init__(self, classes, default_class)

    return _AdkToolPlugin(mutation_classes, default_mutation_class)
