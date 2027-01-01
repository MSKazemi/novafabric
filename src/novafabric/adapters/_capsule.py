"""Shared capsule-writing core for framework adapters.

Every adapter does the same thing around a framework's call path: open a
capsule, claim the wire hooks, run the framework, then write the manifest and
supporting files. The four adapters that predate this module each carry their
own copy of that body: ``a2a``, ``google_adk``, ``langgraph`` and
``openai_agents``.

New adapters use this instead (``autogen``, ``bedrock_agentcore``, ``crewai``,
``dspy``, ``haystack``, ``llamaindex``, ``pydantic_ai``, ``ray_core``, ``ray_serve``,
``ray_train`` and ``smolagents`` do). It is
**additive**: an existing adapter moves onto it only when its own body is broken
— ``bedrock_agentcore`` did for review eval-adapters-query-12 (no capsule for an
abandoned stream), and ``autogen``, ``crewai`` and ``dspy`` for -19 (a changed
call signature, no async twins), through ``_entry_points.wrap_entry_points`` —
because rewriting four working, tested adapters is a blast radius that buys
nothing today. ``tests/adapters/test_capsule_core_adoption.py``
keeps this list in step with the code.

The manifest literal lives here, so
``tests/adapters/test_adapter_manifests_match_the_schema.py`` still checks it:
that guard globs the whole adapters directory, and this file is in it.

ADR-0224: the hook token must be passed to ``wire_capture_state`` *before*
``uninstall_all``, and the resulting state stamped into ``metadata`` — a capsule
has to say whether its wire stream is complete.
"""
from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from novafabric import _fast_yaml
from novafabric._capsule_fs import count_capsule_lines as _count_lines
from novafabric._capsule_version import CAPSULE_SCHEMA_VERSION
from novafabric._paths import current_dir, recorded_working_directory
from novafabric.adapters._context import leave as leave  # re-exported for the adapters on this core
from novafabric.capture._content_policy import withholds_content
from novafabric.capture._content_projection import NOT_RECORDED_TEXT, WITHHELD_TEXT
from novafabric.capture.env import capture_environment, dump_env_lock, host_info
from novafabric.capture.finalize import finalize_in_process_capsule
from novafabric.capture.hooks._fail_open import note_capture_failure
from novafabric.capture.hooks._lifecycle import finaliser_safe
from novafabric.capture.process_invocation import AdapterRun, attach_facet, begin_adapter_run

# Module-level so tests can patch via ``novafabric.adapters._capsule.<name>``.
from novafabric.capture.record_roles import count_logical_model_calls_in_file
from novafabric.capture.run_settings import run_settings
from novafabric.capture.secrets import cut_after_redaction
from novafabric.capture.system_id import resolve_system_id
from novafabric.capture.teardown import TeardownSteps, novafabric_version, open_capsule_writer
from novafabric.policies.capture_level import PAYLOAD_LEVELS


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


#: Characters of an exception message an adapter keeps. An exception can quote a whole
#: response body, and readers refuse a manifest over ``MAX_CAPSULE_MANIFEST_BYTES``, so
#: an unbounded message can leave a capsule that no command opens.
_MAX_ERROR_CHARS = 8_000


def bounded_error_text(text: str) -> str:
    """*text*, or its redacted start when it is too long for a manifest, marked as cut."""
    if len(text) <= _MAX_ERROR_CHARS:
        return text
    return f"{cut_after_redaction(text, _MAX_ERROR_CHARS)} [cut from {len(text)} characters]"


def resolve_data_dir(data_dir: Path | None) -> Path:
    """Where capsules go when the caller does not say.

    The default is :func:`novafabric._paths.adapter_default_runs_dir` — the one
    definition the run-id resolver also searches, so ``nova replay <run-id>``
    finds what an adapter wrote.
    """
    from novafabric._paths import adapter_default_runs_dir

    if data_dir is not None:
        return Path(data_dir)
    return adapter_default_runs_dir()


@dataclass
class AdapterCapture:
    """One in-flight adapter capture.

    Split into ``begin`` / ``finish`` rather than a context manager because the
    async adapters need to await the framework call between the two halves.
    """

    framework: str
    run_name: str
    cap_dir: Path
    run_id: str
    root_span_id: str
    writer: Any
    hook_token: str
    created_at: str
    t0: float
    tags: dict[str, str] = field(default_factory=dict)
    error: dict[str, Any] | None = None
    exit_code: int = 0
    #: Why the run stopped before it finished, when it did — a stream the caller
    #: abandoned, or a run cancelled mid-flight. Sets ``status: partial``.
    partial_reason: str | None = None
    #: Vendor-specific manifest ``extensions``, keyed by reverse DNS (e.g. a
    #: pointer to a framework's own trace stream). Omitted when empty.
    extensions: dict[str, Any] = field(default_factory=dict)
    #: ADR-0306 Q7: how this process was started (the ``process_invocation``
    #: facet), so replay can re-run it; ``None`` when it could not be taken.
    invocation: dict[str, Any] | None = None
    #: Read at start: the workload may remove it before :meth:`finish`.
    cwd: Path | None = field(default_factory=current_dir)
    #: ``(finished_at, duration_ms)`` when the run ended before it is written.
    finished: tuple[str, int] | None = None

    def fail(self, exc: BaseException) -> None:
        """Record *exc* as the run's failure. Never swallows it.

        The message can quote prompts or tool data, so it is kept only at a
        payload capture level, and never under a content policy that withholds
        content; the type alone then says what failed.
        """
        self.exit_code = 1
        message = NOT_RECORDED_TEXT
        if withholds_content(self.writer):
            message = WITHHELD_TEXT
        elif run_settings(self.writer).level in PAYLOAD_LEVELS:
            try:
                message = bounded_error_text(str(exc))
            except Exception:  # noqa: BLE001 -- must not replace the caller's exception
                message = "(could not be read)"
        self.error = {
            "type": type(exc).__name__,
            "message": message,
            "traceback_ref": None,
        }

    def mark_partial(self, reason: str) -> None:
        """Record that the run was interrupted before it finished.

        The schema's ``partial`` status exists for exactly this: a streaming
        run the caller stopped reading, or one cancelled before it completed.
        A recorded failure wins — an error is the stronger, truer statement.
        """
        if self.error is None:
            self.partial_reason = reason

    @finaliser_safe
    def finish(self) -> None:
        """Release the hooks and write the capsule. Never raises (eval-adapters-query-04).

        Safe to call in ``finally``: a failed teardown step is logged, counted and
        recorded in the capsule (left unsealed) — it never replaces the
        framework call's own result or exception.
        """
        from novafabric.capture.hooks import uninstall_all, wire_capture_state

        steps = TeardownSteps(f"adapter-{self.framework}")
        # The wire state is read *before* the hooks are released (ADR-0224).
        wire_state = steps.run(
            "wire-state",
            lambda: wire_capture_state(self.hook_token, final=True),
            "unknown",
        )
        steps.do("hooks", lambda: uninstall_all(self.hook_token))
        self._write(wire_state, steps)

    def write_unhooked(self, finished_at: str, duration_ms: int) -> None:
        """Write a capsule that never claimed the wire hooks, for a run already over."""
        self.finished = (finished_at, duration_ms)
        self._write("skipped-concurrent", TeardownSteps(f"adapter-{self.framework}"))

    def _write(self, wire_state: str, steps: TeardownSteps) -> None:
        from novafabric.capture.replay import minimal_replay_policy

        finished_at, duration_ms = self.finished or (
            _now(), int((time.monotonic() - self.t0) * 1000)
        )
        if self.exit_code != 0:
            status = "failure"
        elif self.partial_reason is not None:
            status = "partial"
        else:
            status = "success"
        tags = {**self.tags, "framework": self.framework, "wire_capture": wire_state}
        if status == "partial" and self.partial_reason is not None:
            tags["partial_reason"] = self.partial_reason

        steps.do("trace", lambda: self.writer.append_trace_span({
            "span_id": self.root_span_id,
            "parent_span_id": None,
            "name": f"novafabric.adapter.{self.framework}.{self.run_name}",
            "started_at": self.created_at,
            "finished_at": finished_at,
            "duration_ms": duration_ms,
            "status": "ok" if self.exit_code == 0 else "error",
            "attributes": {"run_name": self.run_name, **tags},
        }))
        steps.do("env.lock", lambda: self.writer.write_text("env.lock", dump_env_lock(
            capture_environment(created_at=self.created_at, run_id=self.run_id, cwd=self.cwd),
        )))
        steps.do("replay.yaml", lambda: self.writer.write_text(
            "replay.yaml", _fast_yaml.dump(minimal_replay_policy())
        ))
        model_call_count = steps.run(
            "model-calls",
            lambda: count_logical_model_calls_in_file(self.cap_dir / "model-calls.jsonl"),
            0,
        )
        tool_call_count = steps.run(
            "tool-calls", lambda: _count_lines(self.cap_dir / "tool-calls.jsonl"), 0
        )
        host: dict[str, Any] = steps.run("host", host_info, {})

        manifest: dict[str, Any] = {
            "schema_version": CAPSULE_SCHEMA_VERSION,
            "run_id": self.run_id,
            "created_at": self.created_at,
            "finished_at": finished_at,
            "duration_ms": duration_ms,
            "status": status,
            "command": [f"@{self.framework}:{self.run_name}"],
            "capture_mode": "sdk-decorator",
            "novafabric_version": novafabric_version(),
            "working_directory": recorded_working_directory(self.cwd),
            "host": host,
            "environment_ref": "env.lock",
            "replay_policy_ref": "replay.yaml",
            "redaction_proof_ref": "redaction-proof.json",
            "trace_ref": "trace.jsonl",
            "trace_root_span_id": self.root_span_id,
            "model_calls_ref": "model-calls.jsonl",
            "tool_calls_ref": "tool-calls.jsonl",
            "assets_ref": "assets.jsonl",
            "inputs": [],
            "outputs": [],
            "model_call_count": model_call_count,
            "tool_call_count": tool_call_count,
            "mutating_tool_count": 0,
            "exit_code": self.exit_code,
            "metadata": tags,
        }
        if self.error:
            manifest["error"] = self.error
        if self.extensions:
            manifest["extensions"] = self.extensions
        attach_facet(manifest, self.invocation)
        system = steps.run("system-id", resolve_system_id, None)
        if system is not None:
            manifest["system_id"] = system

        # Main scan (after replay.yaml), manifest redaction, lineage, residual pass,
        # evidence_digests, gate and opt-in seal: the path `nova capture` uses.
        # Never raises; a failure — or a failed step above — leaves the capsule
        # unsealed and says why in metadata.finalization_error.
        finalize_in_process_capsule(
            self.cap_dir, manifest, run_id=self.run_id, writer=self.writer,
            incomplete_reason=steps.incomplete_reason,
        )


@dataclass
class UncapturedRun:
    """What :func:`begin_capture` returns when the capsule could not be opened.

    The framework call then runs uncaptured (the failure was logged and counted
    by :func:`~novafabric.capture.teardown.open_capsule_writer`); every capture
    method is a no-op, so the adapters drive it exactly like an
    :class:`AdapterCapture`.
    """

    tags: dict[str, str] = field(default_factory=dict)

    def fail(self, exc: BaseException) -> None:
        """Nothing to record."""

    def mark_partial(self, reason: str) -> None:
        """Nothing to record."""

    def finish(self) -> None:
        """Nothing to write."""


@dataclass
class ReplayedRun(UncapturedRun):
    """What :func:`begin_capture` returns in a process re-run by mocked replay.

    Writes no capsule and installs no hooks (the replay's dispatchers serve the
    calls); it reports how the framework call ended to the replay's event log,
    which the replay verdict compares with the capsule's (ADR-0306 Q7).
    """

    run: AdapterRun | None = None
    exit_code: int = 0
    partial_reason: str | None = None

    def fail(self, exc: BaseException) -> None:
        self.exit_code = 1

    def mark_partial(self, reason: str) -> None:
        if self.exit_code == 0:
            self.partial_reason = reason

    def finish(self) -> None:
        if self.run is None:
            return
        status = (
            "failure" if self.exit_code else "partial" if self.partial_reason else "success"
        )
        self.run.replay_finished(self.exit_code, status)


def begin_capture(
    *,
    framework: str,
    run_name: str,
    data_dir: Path | None,
    identity: Mapping[str, str] | None = None,
) -> AdapterCapture | UncapturedRun:
    """Open a capsule and claim the wire hooks for one framework invocation.

    An unusable capsule store returns an :class:`UncapturedRun` instead of
    raising: capture never blocks the framework call. Under mocked replay it
    returns a :class:`ReplayedRun` and writes nothing (ADR-0306 Q7).
    *identity* (``_run_lock.IDENTITY_KEYS``) names the call if this process is killed.
    """
    from novafabric.capture._ulid import new_span_id, new_ulid
    from novafabric.capture.hooks import install_all_or_discard

    run = begin_adapter_run(framework)
    if run.replaying:
        return ReplayedRun(run=run)
    run_id = new_ulid()
    try:
        base_dir = resolve_data_dir(data_dir)
    except OSError as exc:  # the default store is under a working directory that is gone
        note_capture_failure(f"adapter-{framework}", "capsule", exc)
        return UncapturedRun()
    writer = open_capsule_writer(base_dir, run_id, hook=f"adapter-{framework}")
    if writer is None:
        return UncapturedRun()
    writer.record_identity({"framework": framework, **(identity or {})})
    root_span_id = new_span_id()

    return AdapterCapture(
        framework=framework,
        run_name=run_name,
        cap_dir=writer.capsule_dir,
        run_id=run_id,
        root_span_id=root_span_id,
        writer=writer,
        hook_token=install_all_or_discard(writer=writer, parent_span_id=root_span_id),
        created_at=_now(),
        t0=time.monotonic(),
        invocation=run.facet,
    )


def require(module: str, install_hint: str) -> None:
    """Raise a useful ImportError when the target framework is absent."""
    import importlib

    try:
        importlib.import_module(module)
    except ImportError:
        raise ImportError(
            f"{module} is not installed. Install it with: pip install {install_hint}"
        ) from None
