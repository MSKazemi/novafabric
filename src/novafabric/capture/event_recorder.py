"""Thread-safe recorder for the extended capsule event JSONL streams.

Writes to:
- ``file_events.jsonl``        (FileEvent)
- ``network_events.jsonl``     (NetworkEvent)
- ``human_approvals.jsonl``    (HumanApprovalEvent)
- ``state_transitions.jsonl``  (StateTransition)
- ``memory_operations.jsonl``  (MemoryOperation)
- ``guardrail_events.jsonl``   (GuardrailEvaluated)
- ``evaluator_events.jsonl``   (EvaluatorScored)
- ``reranker_events.jsonl``    (RerankerApplied)
- ``vector_retrievals.jsonl``  (VectorRetrieval{Started,Completed,Failed})

Design principle: every public method is fail-open. A bookkeeping failure
must never surface to the agent workflow. All exceptions are swallowed inside
``_append()``. This mirrors the pattern used by ``CapsuleWriter._append``.

Module-level singleton (``_current_recorder``) is set by the orchestrator at
run start / run end so that wire-level hooks (which do not receive the writer
as a constructor argument) can record network events without coupling to the
orchestrator or the hook installation sequence.

Since ADR-0224 D3 the singleton is a **fallback**, not the only answer: a
capture may bind a recorder to its own task with :func:`bind_recorder`, and
:func:`get_current_recorder` prefers that. Because the hooks resolve the
recorder when an event *fires* rather than when they are installed, one
installed set of hooks can serve several concurrent in-process captures, each
filing into its own capsule — and no hook's signature changes to allow it.
"""
from __future__ import annotations

import functools
import json
import logging
import re
import secrets
import threading
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, ParamSpec, TypeVar

from novafabric._capsule_fs import open_capsule_file_for_write, replace_capsule_file
from novafabric.capture._line_append import append_line
from novafabric.capture.events import (
    EvaluatorEvent,
    FileEvent,
    GuardrailEvent,
    HumanApprovalEvent,
    MemoryOperationEvent,
    NetworkEvent,
    RerankerEvent,
    StateTransitionEvent,
    VectorRetrievalEvent,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Known AI API host fragments — used by _is_ai_api()
# ---------------------------------------------------------------------------
_AI_API_HOSTS: tuple[str, ...] = (
    "api.openai.com",
    "api.anthropic.com",
    "api.cohere.ai",
    "api.together.xyz",
    "api.mistral.ai",
    "api.replicate.com",
    "bedrock-runtime.",
    "bedrock.",
    "generativelanguage.googleapis.com",
    "api.deepmind.com",
    "api.groq.com",
    "openrouter.ai",
    "api.perplexity.ai",
    "inference.azure.com",
    "services.ai.azure.com",
    "localhost:11434",
    "127.0.0.1:11434",
)


#: Anchored (``re.match``) like the URL registry's ``match_kind: regex`` entries: never a bare
#: "huggingface.co", which would flag Hub metadata and file downloads as AI traffic.
_AI_API_ANCHORED: tuple[re.Pattern[str], ...] = (
    re.compile(r"^https://router\.huggingface\.co(:443)?/", re.IGNORECASE),
    re.compile(
        r"^https://[a-z0-9][a-z0-9.-]*\.endpoints\.huggingface\.cloud(:443)?/", re.IGNORECASE
    ),
    # Vertex AI, global and regional (the Gemini API host is a substring entry above).
    re.compile(r"^https://([a-z0-9-]+-)?aiplatform\.googleapis\.com(:443)?/", re.IGNORECASE),
)


def _is_ai_api(url: str) -> bool:
    """Return True if *url* matches a known AI API endpoint.

    Uses the same substring-match strategy as the URL registry to avoid
    importing the registry here (which would create a circular dependency); the anchored
    patterns mirror the registry's regex entries.
    """
    url_lower = url.lower()
    return any(fragment in url_lower for fragment in _AI_API_HOSTS) or any(
        pattern.match(url) for pattern in _AI_API_ANCHORED
    )


# ---------------------------------------------------------------------------
# Module-level singleton — set by CaptureOrchestrator
# ---------------------------------------------------------------------------

_current_recorder: EventRecorder | None = None
_singleton_lock = threading.Lock()

_P = ParamSpec("_P")
_R = TypeVar("_R")

#: Upper bound on how far a lookup walks a scope chain. Each link is a capture
#: nested inside another in the same task, so real depth is single digits; the
#: cap exists so a pathological caller cannot turn an event-time lookup into an
#: unbounded walk.
_MAX_SCOPE_DEPTH = 64


class _CaptureScope:
    """One capture's binding: its recorder, its writer, and whether it is live.

    ADR-0224 D3 ▸ Amendment 3 (BL-039, 2026-10-01). The context variable holds
    this object rather than the recorder and writer themselves, because a
    :class:`~contextvars.ContextVar` can only be *changed* in the context that
    holds it. Before this, :func:`unbind_capture` called from any other context —
    the hook owner's teardown sweeping a participant, or ``bedrock_agentcore``
    releasing from a later-consumed generator — removed the registry entry but
    left the variable set in the binding context. The capture was reported as
    released while its writer stayed bound, and the next capture to run in that
    thread filed its events into the finished capture's capsule.

    Flipping ``live`` is visible from every context at once, so a release means
    the same thing wherever it is made. ``parent`` is the live scope that was
    bound when this one was, so releasing a nested capture restores the outer
    one instead of blanking the slot.
    """

    __slots__ = ("handle", "recorder", "writer", "parent", "live")

    def __init__(
        self,
        handle: str,
        recorder: EventRecorder | None,
        writer: Any | None,
        parent: _CaptureScope | None,
    ) -> None:
        self.handle = handle
        self.recorder = recorder
        self.writer = writer
        self.parent = parent
        self.live = True


#: The innermost capture scope bound in this context (ADR-0224 D3). It overrides
#: the process-wide recorder singleton and the hook's own writer for the task
#: that bound it, so concurrent in-process captures each record into their own
#: capsule through **one** installed patch layer — the hooks resolve both when an
#: event fires, not when they are installed, so no hook signature changes.
#:
#: History, kept because each step was a measured correction: the recorder alone
#: was task-scoped on 2026-08-06; the writer joined it on 2026-08-29 when model
#: calls were found to bypass the recorder; both moved behind a revocable scope
#: on 2026-10-01 when a cross-context release was found not to release.
_scope_var: ContextVar[_CaptureScope | None] = ContextVar(
    "novafabric_capture_scope", default=None
)

#: Live scopes by handle. Exists so a binding can be released from a task
#: *other* than the one that created it — see :func:`unbind_capture`. Bounded
#: by the number of concurrent captures in the process (single digits), and
#: every entry is removed by the release that pairs with its bind.
_bindings: dict[str, _CaptureScope] = {}
_binding_lock = threading.Lock()


def _first_live(scope: _CaptureScope | None) -> _CaptureScope | None:
    depth = 0
    while scope is not None and depth < _MAX_SCOPE_DEPTH:
        if scope.live:
            return scope
        scope = scope.parent
        depth += 1
    return None


def _resolve(attr: str) -> Any | None:
    """The innermost live scope's non-None *attr*, walking outwards."""
    scope = _scope_var.get()
    depth = 0
    while scope is not None and depth < _MAX_SCOPE_DEPTH:
        if scope.live:
            value = getattr(scope, attr)
            if value is not None:
                return value
        scope = scope.parent
        depth += 1
    return None


def get_current_recorder() -> EventRecorder | None:
    """Return the recorder active for the current capture run, or None.

    A recorder bound to this task wins; otherwise the process-wide singleton
    answers. That fallback is what keeps single-capture processes — the
    subprocess ``sitecustomize`` loader and the orchestrator — working exactly
    as before, and what makes a capture started on a bare thread still record:
    **threads do not inherit context** (ADR-0224 D3), so a thread that binds
    nothing sees the singleton rather than nothing at all. While a capture's
    hooks are installed, threads and ``ThreadPoolExecutor`` items started inside
    a capture carry its scope (:mod:`novafabric.capture.hooks._threads`).
    """
    bound: EventRecorder | None = _resolve("recorder")
    return bound if bound is not None else _current_recorder


def get_process_recorder() -> EventRecorder | None:
    """The process-wide singleton only, ignoring any task-scoped binding.

    ``capture.hooks`` asks this rather than :func:`get_current_recorder` when it
    decides whether the singleton still needs setting: a binding in the calling
    task says nothing about what a bare thread will resolve.
    """
    return _current_recorder


def set_current_recorder(recorder: EventRecorder | None) -> None:
    """Set (or clear) the module-level recorder singleton.

    Called by ``CaptureOrchestrator.run()`` at run start and run end so that
    wire-level hooks can call ``get_current_recorder()`` without holding a
    reference to the orchestrator.

    Process-wide. For one capture among several in a process, bind a task-local
    recorder with :func:`bind_recorder` instead.
    """
    global _current_recorder
    with _singleton_lock:
        _current_recorder = recorder


def clear_current_recorder(recorder: EventRecorder) -> bool:
    """Clear the singleton, but only if *recorder* is still the one installed.

    Returns True if the slot was cleared. This is the teardown half of
    :func:`set_current_recorder` and exists because an unconditional
    ``set_current_recorder(None)`` is not composable: with two captures
    overlapping in one process, whichever finishes first blanks the slot the
    other is still recording through, and every ``record_*`` path is fail-open,
    so the loser's events vanish without an error, a log line, or a gap marker.

    No shipped path runs two orchestrators in one process — the daemon forks per
    worker, ``run_experiment`` iterates its dataset sequentially, and the CLI
    runs one command. The guard is therefore cheap insurance on a hazard rather
    than a fix for a live outage, and it belongs here because this module's own
    docstring invites callers to run concurrent in-process captures.

    Idempotent and never raises: teardown runs in a ``finally`` beside the
    workload being captured.
    """
    global _current_recorder
    with _singleton_lock:
        if _current_recorder is not recorder:
            return False
        _current_recorder = None
        return True


#: Recorders installed as the process singleton inside the current
#: :func:`process_recorder_scope`; ``None`` outside one.
_scope_installed: ContextVar[list[EventRecorder] | None] = ContextVar(
    "novafabric_scope_installed_recorders", default=None
)


@contextmanager
def process_recorder_scope() -> Iterator[None]:
    """On exit -- normal or by any exception -- release the recorders installed inside.

    A capture installs its recorder as the process singleton
    (:func:`install_process_recorder`) and clears it at the end of a normal run.
    A run that raised part way -- its runner failed, the disk filled while the
    capsule was written, an interruption arrived before the workload stopped --
    used to skip that clear, so the finished run's recorder stayed installed and
    the next in-process capture (or test) filed its events into a dead capsule.
    Each release goes through :func:`clear_current_recorder`, so a recorder some
    other capture installed since is left alone.
    """
    installed: list[EventRecorder] = []
    token = _scope_installed.set(installed)
    try:
        yield
    finally:
        _scope_installed.reset(token)
        for recorder in reversed(installed):
            clear_current_recorder(recorder)


def with_process_recorder_scope(fn: Callable[_P, _R]) -> Callable[_P, _R]:
    """Run *fn* inside its own :func:`process_recorder_scope`."""

    @functools.wraps(fn)
    def wrapper(*args: _P.args, **kwargs: _P.kwargs) -> _R:
        with process_recorder_scope():
            return fn(*args, **kwargs)

    return wrapper


def install_process_recorder(recorder: EventRecorder) -> None:
    """:func:`set_current_recorder`, released when the enclosing scope ends.

    Outside a :func:`process_recorder_scope` this is :func:`set_current_recorder`
    alone, and the caller stays responsible for the clear.
    """
    set_current_recorder(recorder)
    installed = _scope_installed.get()
    if installed is not None:
        installed.append(recorder)


def bind_capture(
    recorder: EventRecorder | None = None,
    writer: Any | None = None,
) -> str:
    """Bind a whole capture — its recorder *and* its writer — to the current task.

    Returns a release handle for :func:`unbind_capture`.

    The handle is deliberately **not** a :class:`contextvars.Token`, which is the
    second constraint ADR-0224 D3 records: ``bedrock_agentcore`` tears down from
    inside a generator that is consumed later, possibly in a different task, and
    a ``Token`` may only be reset in the context that produced it. Releasing with
    one from elsewhere raises ``ValueError`` and would wedge the binding for the
    life of the process.

    The boundary is narrower than it looks: coroutines merely ``await``-ed in
    sequence share one context, so a Token would work there. It takes a separate
    ``Task`` — or a thread — to copy the context and break the reset. Both cases
    are asserted in ``tests/capture/test_task_scoped_recorder.py`` and
    ``tests/capture/test_task_scoped_writer.py``.

    Binding both halves together is the point: a capture whose recorder is
    task-scoped but whose writer is not files its network events correctly and
    its model calls into somebody else's capsule, which is precisely the defect
    this function was added to close. A half passed as ``None`` resolves to the
    enclosing binding's, exactly as if this capture had not bound it.
    """
    handle = secrets.token_urlsafe(16)
    scope = _CaptureScope(
        handle=handle,
        recorder=recorder,
        writer=writer,
        # Link only to a live ancestor, so released scopes are not retained by
        # the chain and its length is bounded by live nesting depth.
        parent=_first_live(_scope_var.get()),
    )
    with _binding_lock:
        _bindings[handle] = scope
    _scope_var.set(scope)
    return handle


def unbind_capture(handle: str) -> bool:
    """Release a binding made by :func:`bind_capture`.

    Returns True if *handle* was live. Safe to call from any task or thread,
    more than once, and after the binding task has finished: an unknown handle
    is a no-op rather than an error, because a teardown path must never raise
    into the workload it is capturing.

    The release takes effect **in every context at once**: the scope is marked
    dead and every lookup skips dead scopes, so releasing from a context other
    than the binding one cannot leave the capture silently bound there
    (ADR-0224 D3 ▸ Amendment 3). A nested capture that bound after this one is
    unaffected, and releasing a nested capture restores the one it was nested in.
    """
    with _binding_lock:
        scope = _bindings.pop(handle, None)
    if scope is None:
        return False
    scope.live = False
    # Tidy the caller's own slot when it is the binding context; any other
    # context skips the dead scope on lookup and drops it with the context.
    if _scope_var.get() is scope:
        _scope_var.set(_first_live(scope.parent))
    return True


def unbind_all_captures() -> int:
    """Release every live binding in the process. Returns how many were live.

    The process-reset form of :func:`unbind_capture`, used by the legacy
    unconditional ``capture.hooks.uninstall_all()`` path and by test isolation.
    """
    with _binding_lock:
        scopes = list(_bindings.values())
        _bindings.clear()
    for scope in scopes:
        scope.live = False
    if _scope_var.get() is not None:
        _scope_var.set(None)
    return len(scopes)


def current_scope_snapshot() -> _CaptureScope | None:
    """The innermost **live** capture scope bound in this context, or None.

    An opaque handle for carrying a capture across a thread boundary (see
    :mod:`novafabric.capture.hooks._threads`). It is the scope object itself,
    not a copy, so a release made anywhere still takes effect for a thread that
    carries it: a thread that outlives its capture resolves the fallback, never
    the finished capture (ADR-0224 D3 ▸ Amendment 4).
    """
    return _first_live(_scope_var.get())


def run_with_scope(snapshot: _CaptureScope | None, fn: Any, /, *args: Any, **kwargs: Any) -> Any:
    """Call ``fn(*args, **kwargs)`` with *snapshot* as this context's capture scope.

    The previous scope is restored afterwards, so a pooled worker thread that
    runs items for several captures resolves each item's own capture and keeps
    none of them. *snapshot* may be None, which is the point for pooled work:
    an item submitted from outside any capture must not inherit the scope of
    whichever capture happened to start the worker.

    Exceptions from *fn* propagate unchanged — they belong to the workload.
    """
    token = _scope_var.set(snapshot)
    try:
        return fn(*args, **kwargs)
    finally:
        _scope_var.reset(token)


def get_current_writer(default: Any = None) -> Any:
    """Return the capsule writer active for the current capture, else *default*.

    The hooks pass their own ``self._writer`` as *default*, so a process running
    a single capture — and any thread, which inherits no context — resolves
    exactly the writer it did before this function existed. Only a task that
    explicitly bound a capture scope is redirected.

    Typed ``Any`` rather than ``CapsuleWriter`` on purpose: this module must not
    import :mod:`novafabric.capture.capsule`, and the return is only ever used to
    call the same ``append_*`` methods the caller's own default supports. The
    narrowing that matters — *never None when the caller passed a writer* — is
    guaranteed by the fallback, not by the annotation.
    """
    bound = _resolve("writer")
    return bound if bound is not None else default


def bind_recorder(recorder: EventRecorder) -> str:
    """Bind *recorder* to the current task and return a release handle.

    Kept as the narrow form of :func:`bind_capture` for callers that have no
    writer to bind. Prefer :func:`bind_capture` for a real capture: binding the
    recorder alone leaves model calls filing into the hook owner's capsule.
    """
    return bind_capture(recorder=recorder)


def unbind_recorder(handle: str) -> bool:
    """Release a binding made by :func:`bind_recorder` or :func:`bind_capture`."""
    return unbind_capture(handle)


# ---------------------------------------------------------------------------
# EventRecorder
# ---------------------------------------------------------------------------


class EventRecorder:
    """Thread-safe recorder for capsule event JSONL files.

    Each public ``record_*`` method is fail-open: any exception is silently
    swallowed so a bookkeeping failure can never block the agent workflow.
    """

    def __init__(self, capsule_dir: Path, run_id: str, capsule_id: str) -> None:
        self._capsule_dir = capsule_dir
        self._run_id = run_id
        self._capsule_id = capsule_id
        self._lock = threading.Lock()
        # Fail-open observability: swallowed failures are counted per stream
        # (bounded: one key per JSONL stream) so capture loss is visible in
        # logs and, via finalize_health(), in the capsule itself.
        self._drops: dict[str, int] = {}
        # Drops counted by *another* process's recorder and merged in (M14:
        # the ``nova capture`` workload's own recorder), keyed by source.
        # Bounded: one key per source, one per stream within it.
        self._merged: dict[str, dict[str, int]] = {}
        self._warned: set[str] = set()
        # Capsule paths the workload replaced with a link or special file
        # (capture.tamper); written to capture-health.json as evidence.
        self._tampered: list[dict[str, str]] = []
        # Emitters that could not be set up, stream -> exception type name.
        self._disabled: dict[str, str] = {}

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _note_drop(self, stream: str) -> None:
        """Count one dropped event for *stream*; warn once per stream.

        Must itself never raise — it runs inside fail-open except blocks.
        """
        try:
            with self._lock:
                self._drops[stream] = self._drops.get(stream, 0) + 1
                first = stream not in self._warned
                if first:
                    self._warned.add(stream)
            if first:
                logger.warning(
                    "capture fail-open: dropping event(s) for %s "
                    "(run %s); further drops for this stream are counted "
                    "silently — see capture-health.json",
                    stream,
                    self._run_id,
                )
        except Exception:  # pragma: no cover — last-resort guard
            pass

    def _append(self, filename: str, data: dict) -> None:  # type: ignore[type-arg]
        """Append a JSON record to a JSONL file. Never raises."""
        try:
            line = json.dumps(data, separators=(",", ":")) + "\n"
            with self._lock:
                # O_NOFOLLOW | O_NONBLOCK: a link or FIFO planted at the stream
                # is refused (counted as a drop), never written through.
                with open_capsule_file_for_write(
                    self._capsule_dir, filename, mode="a", operation="the event recorder"
                ) as f:
                    # A failed write (disk full) leaves no partial line behind.
                    append_line(f, line.encode("utf-8"))
        except Exception:
            # fail-open: never block the agent workflow — but never lose
            # the fact that an event was lost, either.
            self._note_drop(filename)

    def note_drop(self, stream: str) -> None:
        """Count one record that a capture hook failed to persist to *stream*.

        For hooks that write through the capsule writer rather than this
        recorder (e.g. the MCP hook's ``tool-calls.jsonl`` records): the loss
        joins :attr:`drop_counts` and is written by :meth:`finalize_health`
        like the recorder's own drops — when this recorder is the one
        finalized. Never raises; warns once per stream.
        """
        self._note_drop(stream)

    def note_disabled_emitter(self, stream: str, error_type: str) -> None:
        """An emitter could not be set up: nothing more is sent to *stream*.

        Counts the one event already lost and names the emitter in the
        ``disabled_emitters`` block of ``capture-health.json``. *error_type* is
        the exception's type name, never its message. The caller logs the
        warning. Never raises.
        """
        try:
            with self._lock:
                self._drops[stream] = self._drops.get(stream, 0) + 1
                self._disabled[stream] = error_type
        except Exception:  # pragma: no cover — last-resort guard
            pass

    def merge_drops(self, counts: Mapping[str, int], *, source: str) -> None:
        """Add drops another recorder counted, e.g. the workload process's (M14).

        The counts join :attr:`drop_counts`, and :meth:`finalize_health` then
        breaks the total down by source in the optional ``sources`` block. A
        non-positive or non-integer count is ignored. Never raises.
        """
        try:
            with self._lock:
                bucket = self._merged.setdefault(source, {})
                for stream, n in counts.items():
                    if type(n) is not int or n <= 0:
                        continue
                    self._drops[stream] = self._drops.get(stream, 0) + n
                    bucket[stream] = bucket.get(stream, 0) + n
        except Exception:  # pragma: no cover — last-resort guard
            pass

    def record_tampered(self, entries: list[dict[str, str]]) -> None:
        """Record capsule paths the workload tampered with (``capture.tamper``).

        They are written to ``capture-health.json`` as ``tampered_entries`` by
        :meth:`finalize_health`, which then writes a report even with no drops.
        Never raises.
        """
        try:
            with self._lock:
                self._tampered.extend(dict(e) for e in entries)
        except Exception:  # pragma: no cover — last-resort guard
            pass

    def _sources_block(self) -> dict[str, dict[str, int]] | None:
        """``{"orchestrator": own, <source>: merged}``, or None when nothing was merged."""
        with self._lock:
            merged = {k: dict(v) for k, v in self._merged.items() if v}
            if not merged:
                return None
            own = dict(self._drops)
        for counts in merged.values():
            for stream, n in counts.items():
                own[stream] = own.get(stream, 0) - n
        own = {stream: n for stream, n in own.items() if n > 0}
        return {"orchestrator": own, **merged} if own else merged

    @property
    def drop_counts(self) -> dict[str, int]:
        """Events dropped by fail-open handling, keyed by JSONL stream."""
        with self._lock:
            return dict(self._drops)

    def finalize_health(self, capsule_dir: Path | None = None) -> None:
        """Write ``capture-health.json`` if any events were dropped.

        Clean runs write nothing, so capsules without capture loss are
        byte-identical to earlier versions. A run whose workload tampered with
        capsule paths writes a report even with no drops. The file is replaced
        by an atomic rename, never written through a planted link. Fail-open
        like everything else.
        """
        try:
            drops = self.drop_counts
            with self._lock:
                tampered = [dict(e) for e in self._tampered]
                disabled = dict(self._disabled)
            if not drops and not tampered:
                return
            target_dir = capsule_dir or self._capsule_dir
            report: dict[str, Any] = {
                "run_id": self._run_id,
                "capsule_id": self._capsule_id,
                "generated_at": self._utc_now(),
                "dropped_events": drops,
            }
            # Additive, optional: present only when an emitter never started.
            if disabled:
                report["disabled_emitters"] = disabled
            # Additive, optional (M14): present only when another process's
            # drops were merged in, so every earlier report shape is unchanged.
            sources = self._sources_block()
            if sources is not None:
                report["sources"] = sources
                report["sources_note"] = (
                    "Counts under sources other than 'orchestrator' were reported "
                    "by the recorded process itself and are not verified."
                )
            if tampered:
                # Additive, optional: present only when the workload replaced a
                # capsule-managed path with a link or special file.
                report["tampered_entries"] = tampered
            report["note"] = (
                "Counts of events the fail-open capture layer could not "
                "persist; the workload was never blocked (ADR-0021)."
            )
            replace_capsule_file(
                target_dir,
                "capture-health.json",
                (json.dumps(report, indent=2) + "\n").encode("utf-8"),
                operation="the capture-health report",
            )
        except Exception:
            pass  # fail-open

    def _utc_now(self) -> str:
        return datetime.now(timezone.utc).isoformat()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def record_file_event(
        self,
        operation: str,
        path: str,
        size_bytes: int | None = None,
        success: bool = True,
        error: str | None = None,
        agent_id: str | None = None,
    ) -> None:
        """Append a FileEvent to ``file_events.jsonl``. Fail-open."""
        try:
            event = FileEvent(
                run_id=self._run_id,
                capsule_id=self._capsule_id,
                timestamp_utc=self._utc_now(),
                operation=operation,  # type: ignore[arg-type]
                path=path,
                size_bytes=size_bytes,
                success=success,
                error=error,
                agent_id=agent_id,
            )
            self._append("file_events.jsonl", event.model_dump())
        except Exception:
            # Fail-open, never fail-silent: an event its model rejects is
            # counted (review capture-runners-06).
            self._note_drop("file_events.jsonl")

    def record_network_event(
        self,
        method: str,
        url: str,
        host: str,
        status_code: int | None = None,
        response_size_bytes: int | None = None,
        duration_ms: float | None = None,
        library: str = "unknown",
        is_ai_api: bool = False,
        port: int | None = None,
    ) -> None:
        """Append a NetworkEvent to ``network_events.jsonl``. Fail-open."""
        try:
            event = NetworkEvent(
                run_id=self._run_id,
                capsule_id=self._capsule_id,
                timestamp_utc=self._utc_now(),
                method=method,
                url=url,
                host=host,
                port=port,
                status_code=status_code,
                response_size_bytes=response_size_bytes,
                duration_ms=duration_ms,
                library=library,
                is_ai_api=is_ai_api,
            )
            self._append("network_events.jsonl", event.model_dump())
        except Exception:
            # Fail-open, never fail-silent: an event its model rejects is
            # counted (review capture-runners-06).
            self._note_drop("network_events.jsonl")

    def record_human_approval(
        self,
        approver_id: str,
        action: str,
        target_run_id: str,
        rationale: str | None = None,
        policy_version: str | None = None,
        seal_bundle_path: str | None = None,
    ) -> None:
        """Append a HumanApprovalEvent to ``human_approvals.jsonl``. Fail-open."""
        try:
            event = HumanApprovalEvent(
                run_id=self._run_id,
                capsule_id=self._capsule_id,
                timestamp_utc=self._utc_now(),
                approver_id=approver_id,
                action=action,  # type: ignore[arg-type]
                target_run_id=target_run_id,
                rationale=rationale,
                policy_version=policy_version,
                seal_bundle_path=seal_bundle_path,
            )
            self._append("human_approvals.jsonl", event.model_dump())
        except Exception:
            # Fail-open, never fail-silent: an event its model rejects is
            # counted (review capture-runners-06).
            self._note_drop("human_approvals.jsonl")

    # ------------------------------------------------------------------
    # Extended span taxonomy (ADR-0082, gap-011) — capture-side wiring.
    #
    # Each method maps to one of the 8 new CapsuleEventType members and writes
    # to a dedicated JSONL stream, tagging every record with an ``event_type``
    # discriminator so a single reader can distinguish them. Same fail-open
    # contract as the streams above.
    # ------------------------------------------------------------------

    def _append_typed(self, filename: str, event_type: str, data: dict) -> None:  # type: ignore[type-arg]
        data = {"event_type": event_type, **data}
        self._append(filename, data)

    def record_state_transition(
        self,
        step_index: int,
        state_digest_before: str,
        state_digest_after: str,
        agent_id: str | None = None,
        state_before: dict[str, Any] | None = None,
        state_after: dict[str, Any] | None = None,
    ) -> None:
        """Append a StateTransition to ``state_transitions.jsonl``. Fail-open."""
        try:
            event = StateTransitionEvent(
                run_id=self._run_id,
                capsule_id=self._capsule_id,
                timestamp_utc=self._utc_now(),
                step_index=step_index,
                state_digest_before=state_digest_before,
                state_digest_after=state_digest_after,
                agent_id=agent_id,
                state_before=state_before,
                state_after=state_after,
            )
            self._append_typed("state_transitions.jsonl", "StateTransition", event.model_dump())
        except Exception:
            # Fail-open, never fail-silent: an event its model rejects is
            # counted (review capture-runners-06).
            self._note_drop("state_transitions.jsonl")

    def record_memory_operation(
        self,
        operation: str,
        memory_key: str,
        relevance_score: float | None = None,
        freshness_seconds: float | None = None,
        agent_id: str | None = None,
        value: object | None = None,
        origin_run_id: str | None = None,
        origin_memory_key: str | None = None,
        origin_timestamp_utc: str | None = None,
    ) -> None:
        """Append a MemoryOperation to ``memory_operations.jsonl``. Fail-open.

        The ``origin_*`` arguments (ADR-0143 P1) record what the caller
        believed it was reading. They are recorded as a claim, not as fact —
        see ``novafabric.lineage.memory``.
        """
        try:
            event = MemoryOperationEvent(
                run_id=self._run_id,
                capsule_id=self._capsule_id,
                timestamp_utc=self._utc_now(),
                operation=operation,  # type: ignore[arg-type]
                memory_key=memory_key,
                relevance_score=relevance_score,
                freshness_seconds=freshness_seconds,
                agent_id=agent_id,
                value=value,
                origin_run_id=origin_run_id,
                origin_memory_key=origin_memory_key,
                origin_timestamp_utc=origin_timestamp_utc,
            )
            self._append_typed("memory_operations.jsonl", "MemoryOperation", event.model_dump())
        except Exception:
            # Fail-open, never fail-silent: an event its model rejects is
            # counted (review capture-runners-06).
            self._note_drop("memory_operations.jsonl")

    def record_guardrail(
        self,
        guardrail_name: str,
        outcome: str,
        category: str | None = None,
        score: float | None = None,
        agent_id: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        """Append a GuardrailEvaluated to ``guardrail_events.jsonl``. Fail-open."""
        try:
            event = GuardrailEvent(
                run_id=self._run_id,
                capsule_id=self._capsule_id,
                timestamp_utc=self._utc_now(),
                guardrail_name=guardrail_name,
                outcome=outcome,  # type: ignore[arg-type]
                category=category,
                score=score,
                agent_id=agent_id,
                details=details,
            )
            self._append_typed("guardrail_events.jsonl", "GuardrailEvaluated", event.model_dump())
        except Exception:
            # Fail-open, never fail-silent: an event its model rejects is
            # counted (review capture-runners-06).
            self._note_drop("guardrail_events.jsonl")

    def record_evaluator(
        self,
        evaluator_name: str,
        score: float | None = None,
        label: str | None = None,
        passed: bool | None = None,
        dataset_id: str | None = None,
        agent_id: str | None = None,
        rationale: str | None = None,
    ) -> None:
        """Append an EvaluatorScored to ``evaluator_events.jsonl``. Fail-open."""
        try:
            event = EvaluatorEvent(
                run_id=self._run_id,
                capsule_id=self._capsule_id,
                timestamp_utc=self._utc_now(),
                evaluator_name=evaluator_name,
                score=score,
                label=label,
                passed=passed,
                dataset_id=dataset_id,
                agent_id=agent_id,
                rationale=rationale,
            )
            self._append_typed("evaluator_events.jsonl", "EvaluatorScored", event.model_dump())
        except Exception:
            # Fail-open, never fail-silent: an event its model rejects is
            # counted (review capture-runners-06).
            self._note_drop("evaluator_events.jsonl")

    def record_reranker(
        self,
        reranker_model: str,
        input_count: int | None = None,
        output_count: int | None = None,
        documents: list[Any] | None = None,
        agent_id: str | None = None,
    ) -> None:
        """Append a RerankerApplied to ``reranker_events.jsonl``. Fail-open."""
        try:
            event = RerankerEvent(
                run_id=self._run_id,
                capsule_id=self._capsule_id,
                timestamp_utc=self._utc_now(),
                reranker_model=reranker_model,
                input_count=input_count,
                output_count=output_count,
                documents=documents or [],
                agent_id=agent_id,
            )
            self._append_typed("reranker_events.jsonl", "RerankerApplied", event.model_dump())
        except Exception:
            # Fail-open, never fail-silent: an event its model rejects is
            # counted (review capture-runners-06).
            self._note_drop("reranker_events.jsonl")

    def record_vector_retrieval(
        self,
        vector_store: str,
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
        """Append a VectorRetrieval{Started,Completed,Failed} to
        ``vector_retrievals.jsonl``. ``phase`` selects the CapsuleEventType
        member. Fail-open."""
        try:
            phase_to_type = {
                "started": "VectorRetrievalStarted",
                "completed": "VectorRetrievalCompleted",
                "failed": "VectorRetrievalFailed",
            }
            event_type = phase_to_type.get(phase, "VectorRetrievalCompleted")
            event = VectorRetrievalEvent(
                run_id=self._run_id,
                capsule_id=self._capsule_id,
                timestamp_utc=self._utc_now(),
                vector_store=vector_store,
                operation=operation,  # type: ignore[arg-type]
                collection=collection,
                top_k=top_k,
                returned_count=returned_count,
                duration_ms=duration_ms,
                status="error" if phase == "failed" else "ok",
                error=error,
                documents=documents or [],
                agent_id=agent_id,
            )
            self._append_typed("vector_retrievals.jsonl", event_type, event.model_dump())
        except Exception:
            # Fail-open, never fail-silent: an event its model rejects is
            # counted (review capture-runners-06).
            self._note_drop("vector_retrievals.jsonl")
