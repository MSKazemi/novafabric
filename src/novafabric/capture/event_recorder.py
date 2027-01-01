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
- ``gateway_receipts.jsonl``   (GatewayReceipt, one per line, no ``event_type``)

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
from contextlib import contextmanager, suppress
from contextvars import ContextVar, Token
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, ParamSpec, TypeVar

from novafabric._capsule_fs import open_capsule_file_for_write, replace_capsule_file
from novafabric._capsule_incomplete import health_unwritten_value
from novafabric.capture._line_append import append_line
from novafabric.capture._locks import CaptureBusy, CaptureLock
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
    url_without_parameters,
)

if TYPE_CHECKING:
    from novafabric.capture._content_policy import RunContentPolicy

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Known AI API host fragments — used by _is_ai_api()
# ---------------------------------------------------------------------------
_AI_API_HOSTS: tuple[str, ...] = (
    "bedrock-runtime.",
    "bedrock.",
    "generativelanguage.googleapis.com",
    "api.deepmind.com",
    "inference.azure.com",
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
    *(
        re.compile(rf"^https?://(?:[^/?#@]*@)?{host}\.?(:443)?(/|\?|$)", re.IGNORECASE)
        for host in (
            r"api\.groq\.com",
            r"(eu\.)?openrouter\.ai",
            r"api\.perplexity\.ai",
            r"[a-z0-9][a-z0-9-]*\.openai\.azure\.com",
            r"[a-z0-9][a-z0-9-]*\.services\.ai\.azure\.com",
        )
    ),
    # The six providers the URL registry anchors (278070566): the host itself, not a
    # look-alike that merely contains it. Same rule as the registry entries.
    re.compile(
        r"^https?://(?:[^/?#@]*@)?((us|eu|au|ca|jp|in|sg|kr|gb|ae)\.)?api\.openai\.com\.?"
        r"(:443)?(/|\?|$)",
        re.IGNORECASE,
    ),
    re.compile(
        r"^https?://(?:[^/?#@]*@)?bedrock-runtime-fips\.[a-z0-9-]+\.amazonaws\.com\.?"
        r"(:443)?(/|\?|$)",
        re.IGNORECASE,
    ),
    re.compile(
        r"^https?://(?:[^/?#@]*@)?bedrock-mantle\.[a-z0-9-]+\.api\.aws\.?(:443)?(/|\?|$)",
        re.IGNORECASE,
    ),
    re.compile(r"^https?://(?:[^/?#@]*@)?api\.anthropic\.com\.?(:443)?(/|\?|$)", re.IGNORECASE),
    re.compile(r"^https?://(?:[^/?#@]*@)?api\.cohere\.(com|ai)\.?(:443)?(/|\?|$)", re.IGNORECASE),
    re.compile(r"^https?://(?:[^/?#@]*@)?(api\.together\.(ai|xyz)|us-api\.together\.ai)\.?(:443)?(/|\?|$)",
               re.IGNORECASE),
    re.compile(r"^https?://(?:[^/?#@]*@)?api\.mistral\.ai\.?(:443)?(/|\?|$)", re.IGNORECASE),
    re.compile(r"^https?://(?:[^/?#@]*@)?api\.replicate\.com\.?(:443)?(/|\?|$)", re.IGNORECASE),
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
_singleton_lock = CaptureLock()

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

#: The scope this context holds only because its thread was started inside it. A
#: context holds its scope *explicitly* -- bound there, copied there, or handed over
#: with a pool item -- whenever this is not the very same object.
_inherited_var: ContextVar[_CaptureScope | None] = ContextVar(
    "novafabric_inherited_scope", default=None
)

#: Live scopes by handle. Exists so a binding can be released from a task
#: *other* than the one that created it — see :func:`unbind_capture`. Bounded
#: by the number of concurrent captures in the process (single digits), and
#: every entry is removed by the release that pairs with its bind.
_bindings: dict[str, _CaptureScope] = {}
_binding_lock = CaptureLock()

#: The handle of the scope of NovaFabric's own work (capsule finalisation): nothing done
#: under it is evidence of any run. No capture's handle can be this short.
_SUPPRESSED = "suppressed"

#: Set by ``capture.hooks`` (ADR-0224): the recorder for a context with no live scope while
#: hook-installing captures are live, or None when there are none.
_unbound_recorder_provider: Callable[[], EventRecorder | None] | None = None


def set_unbound_recorder_provider(provider: Callable[[], EventRecorder | None]) -> None:
    global _unbound_recorder_provider
    _unbound_recorder_provider = provider


#: Set by ``capture.hooks``: asked, when a recorder is about to write through a thread scope
#: that was only inherited, whether the write is ambiguous (another capture is live) and so
#: must be discarded. It counts what it discards. True means: write nothing.
_ambiguous_write_guard: Callable[[EventRecorder, str], bool] | None = None


def set_ambiguous_write_guard(guard: Callable[[EventRecorder, str], bool]) -> None:
    global _ambiguous_write_guard
    _ambiguous_write_guard = guard


def reinit_locks_after_fork() -> None:
    """A forked child has none of the threads that may have held these."""
    global _singleton_lock, _binding_lock
    _singleton_lock = CaptureLock()
    _binding_lock = CaptureLock()
    for recorder in (_current_recorder, _discard):
        if recorder is not None:
            recorder.reinit_lock_after_fork()


class _Collection(threading.local):
    """A garbage collection running on this thread, and the scope it interrupted."""

    interrupted: _CaptureScope | None = None
    #: What puts this context's scope back when the collection ends; None if not changed.
    token: Token[_CaptureScope | None] | None = None
    #: The interrupted scope was live when the collection began.
    was_live = False


_collection = _Collection()
#: What code started by the collector holds: a capture that has ended, so nobody's.
_COLLECTED = _CaptureScope("collected", None, None, None)
_COLLECTED.live = False


def collection_started() -> None:
    """Called by ``capture.hooks`` when the collector starts on this thread.

    While it runs, this context holds a scope that has ended. A finaliser's own calls are
    then nobody's, and so is whatever it schedules for later (a task, a callback, a thread
    handoff): that work copies this context, so it carries the ended scope with it. A
    collection started inside a block that records nothing leaves that block as it is.
    """
    interrupted = _scope_var.get()
    _collection.interrupted = interrupted
    _collection.token = None
    _collection.was_live = interrupted is not None and interrupted.live
    if interrupted is None or interrupted.handle != _SUPPRESSED:
        try:
            _collection.token = _scope_var.set(_COLLECTED)
        except Exception:  # noqa: BLE001 - fail open; lookups still catch the finaliser
            _collection.token = None


def collection_ended() -> None:
    interrupted, token = _collection.interrupted, _collection.token
    was_live = _collection.was_live
    _collection.interrupted = None
    _collection.token = None
    if token is None:
        return
    try:
        # Whatever a finaliser did to this variable is undone with it.
        _scope_var.reset(token)
    except (ValueError, RuntimeError):
        _scope_var.set(interrupted)
    if (
        was_live
        and interrupted is not None
        and not interrupted.live
        and _scope_var.get() is interrupted
    ):
        # Released while the collector ran: tidy the slot as a release does.
        _scope_var.set(_first_live(interrupted))


def current_scope() -> _CaptureScope | None:
    """The scope this context can be taken to work for, or None.

    A thread started inside a capture holds that capture's scope by inheritance, as a task
    created inside one does, and its work is that capture's for as long as the capture is
    live and no other run overlaps it (while one does, a record it writes is discarded: see
    :meth:`EventRecorder._refuse_ambiguous`). Once the capture has ended the scope says
    nothing, and what the thread does is treated like the work of a thread with no scope at
    all. A thread that was never given a scope (started before the capture, or a pool
    worker) resolves nothing either.
    """
    scope = _scope_var.get()
    if scope is not None and _inherited_var.get() is scope and not scope.live:
        return None
    return scope


def scope_is_inherited() -> bool:
    """True when this context's scope came only from having been started inside it."""
    scope = _scope_var.get()
    return scope is not None and _inherited_var.get() is scope


def context_is_orphaned() -> bool:
    """True when this context's capture has ended: what it does now is no other run's."""
    scope = current_scope()
    return scope is not None and not scope.live


def context_is_suppressed() -> bool:
    scope = current_scope()
    return scope is not None and scope.handle == _SUPPRESSED


@contextmanager
def suppressed_capture() -> Iterator[None]:
    """Record nothing done in the block, in any capsule."""
    scope = _CaptureScope(_SUPPRESSED, None, None, None)
    token = _scope_var.set(scope)
    try:
        yield
    finally:
        # Ends what threads started in the block hold: see current_scope().
        scope.live = False
        _scope_var.reset(token)


def _first_live(scope: _CaptureScope | None) -> _CaptureScope | None:
    depth = 0
    while scope is not None and depth < _MAX_SCOPE_DEPTH:
        if scope.live:
            return scope
        scope = scope.parent
        depth += 1
    return None


def _resolve(attr: str) -> Any | None:
    """The innermost scope's non-None *attr*, walking outwards through live scopes.

    A context whose innermost capture has ended resolves nothing: it never falls back to
    an enclosing capture, whose run it may not belong to.
    """
    scope = current_scope()
    if scope is None or not scope.live:
        return None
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

    A recorder bound to this task wins. With none bound, the capture layer answers
    while any capture that records events is live: its recorder places each event,
    which means a ``nova capture`` child records it and otherwise it is counted
    as missing and written nowhere (ADR-0224). The process-wide singleton answers
    only when the layer has nothing to say, as in the orchestrator, and never in
    a context whose capture has ended.

    **Threads do not inherit context** (ADR-0224 D3). While a capture's hooks are
    installed, threads and ``ThreadPoolExecutor`` items started inside a capture
    carry its scope (:mod:`novafabric.capture.hooks._threads`).
    """
    if context_is_suppressed():
        return _discarding_recorder()
    bound: EventRecorder | None = _resolve("recorder")
    if bound is not None:
        return bound
    if _unbound_recorder_provider is not None:
        routed = _unbound_recorder_provider()
        if routed is not None:
            return routed
    # An ended capture's record goes to no other capsule, whoever set the singleton.
    scope = _scope_var.get()
    ended = scope is not None and not scope.live
    if _current_recorder is not None and ended:
        return _discarding_recorder()
    return _current_recorder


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

    A recorder follows the content policy of the writer it is bound with. Bound again with
    another writer, it keeps the stricter of the two policies, also after a release: its
    events go to one capsule, whose reader must be able to rely on one policy.
    """
    from novafabric.capture._content_policy import stricter_policy

    policy = getattr(writer, "content_policy", None)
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
        if recorder is not None:
            recorder.content_policy = stricter_policy(recorder.content_policy, policy)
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
    # context keeps the dead scope, which resolves nothing (context_is_orphaned).
    current = _scope_var.get()
    if current is scope:
        _scope_var.set(_first_live(scope.parent))
    elif current is not None and _first_live(current) is None and _encloses(scope, current):
        _scope_var.set(None)
    return True


def _encloses(outer: _CaptureScope, inner: _CaptureScope) -> bool:
    scope: _CaptureScope | None = inner
    depth = 0
    while scope is not None and depth < _MAX_SCOPE_DEPTH:
        if scope is outer:
            return True
        scope = scope.parent
        depth += 1
    return False


def enter_capture(handle: str) -> bool:
    """Make *handle*'s live scope this context's capture scope. True when it did.

    For an integration that is told which run a call belongs to just before the call is
    made, in a context that another run may have bound since.
    """
    with _binding_lock:
        scope = _bindings.get(handle)
    if scope is None or not scope.live:
        return False
    _scope_var.set(scope)
    _inherited_var.set(None)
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
    """This context's capture scope, or None. It may have ended since it was bound.

    An opaque handle for carrying a capture across a thread boundary (see
    :mod:`novafabric.capture.hooks._threads`). It is the scope object itself,
    not a copy, so a release made anywhere still takes effect for a thread that
    carries it: a thread that outlives its capture resolves nothing, neither the
    finished capture nor another one (ADR-0224).
    """
    return _scope_var.get()


def run_with_scope(snapshot: _CaptureScope | None, fn: Any, /, *args: Any, **kwargs: Any) -> Any:
    """Call ``fn(*args, **kwargs)`` with *snapshot* as this context's capture scope.

    The previous scope is restored afterwards, so a pooled worker thread that
    runs items for several captures resolves each item's own capture and keeps
    none of them. *snapshot* may be None, which is the point for pooled work:
    an item submitted from outside any capture must not inherit the scope of
    whichever capture happened to start the worker.

    Exceptions from *fn* propagate unchanged — they belong to the workload.
    """
    return _run_in(snapshot, None, fn, args, kwargs)


def run_inherited(snapshot: _CaptureScope | None, fn: Any, /, *args: Any, **kwargs: Any) -> Any:
    """:func:`run_with_scope` for work that has *snapshot* only by where it was started."""
    return _run_in(snapshot, snapshot, fn, args, kwargs)


def _run_in(
    snapshot: _CaptureScope | None,
    inherited: _CaptureScope | None,
    fn: Any,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> Any:
    token = _scope_var.set(snapshot)
    marker = _inherited_var.set(inherited)
    try:
        return fn(*args, **kwargs)
    finally:
        _inherited_var.reset(marker)
        _scope_var.reset(token)


def detach_capture(handle: str) -> _CaptureScope | None:
    """Take *handle*'s scope out of this context **without releasing it**.

    For a lifetime that returns to its caller while still running: a streamed
    run. Its binding must not stay in the caller's context, where it would claim
    calls the stream never made. Returns the scope, to be entered for each step
    with :func:`entered_scope`, or None when *handle* is not live.
    """
    with _binding_lock:
        scope = _bindings.get(handle)
    if scope is None:
        return None
    if _scope_var.get() is scope:
        _scope_var.set(_first_live(scope.parent))
    return scope


@contextmanager
def entered_scope(scope: _CaptureScope | None) -> Iterator[None]:
    """Make *scope* this context's capture scope for the block; None changes nothing."""
    if scope is None:
        yield
        return
    token = _scope_var.set(scope)
    marker = _inherited_var.set(None)
    try:
        yield
    finally:
        # A coroutine closed by the collector leaves from another context, which cannot
        # reset these and never saw them set.
        with suppress(ValueError):
            _inherited_var.reset(marker)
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
    recorder alone leaves model calls with no writer of this capture to go to.
    """
    return bind_capture(recorder=recorder)


def unbind_recorder(handle: str) -> bool:
    """Release a binding made by :func:`bind_recorder` or :func:`bind_capture`."""
    return unbind_capture(handle)


_discard: EventRecorder | None = None


def _discarding_recorder() -> EventRecorder:
    """A closed recorder: every record_* call on it writes nothing."""
    global _discard
    if _discard is None:
        _discard = EventRecorder(capsule_dir=Path("."), run_id="", capsule_id="")
        _discard.close()
    return _discard


# ---------------------------------------------------------------------------
# EventRecorder
# ---------------------------------------------------------------------------


class EventRecorder:
    """Thread-safe recorder for capsule event JSONL files.

    Each public ``record_*`` method is fail-open: any exception is silently
    swallowed so a bookkeeping failure can never block the agent workflow.
    """

    def __init__(
        self, capsule_dir: Path, run_id: str, capsule_id: str,
        *, content_policy: RunContentPolicy | None = None,
    ) -> None:
        #: What of an event's content is stored: the policy of the capsule's writer, which
        #: :func:`bind_capture` fills in, or a stricter one. Without one, all of it.
        self.content_policy = content_policy
        self._capsule_dir = capsule_dir
        self._run_id = run_id
        self._capsule_id = capsule_id
        # Reentrant: the collector can run a capture's release, which reads these
        # counts, on a thread that is already appending.
        self._lock = CaptureLock()
        # Fail-open observability: swallowed failures are counted per stream
        # (bounded: one key per JSONL stream) so capture loss is visible in
        # logs and, via finalize_health(), in the capsule itself.
        self._drops: dict[str, int] = {}
        # Drops counted by *another* process's recorder and merged in (M14:
        # the ``nova capture`` workload's own recorder), keyed by source.
        # Bounded: one key per source, one per stream within it.
        self._merged: dict[str, dict[str, int]] = {}
        self._warned: set[str] = set()
        self._late_streams: set[str] = set()  # those a late event was reported for
        # Capsule paths the workload replaced with a link or special file
        # (capture.tamper); written to capture-health.json as evidence.
        self._tampered: list[dict[str, str]] = []
        # Emitters that could not be set up, stream -> exception type name.
        self._disabled: dict[str, str] = {}
        # Records that could not be given to one capture, per stream (ADR-0224).
        self._unattributed: dict[str, int] = {}
        # Records discarded because they came through a thread scope inherited at thread start
        # while another capture was live, per stream: the thread may have been serving another
        # run, and nothing says which. Counts only, never content.
        self._discarded_ambiguous: dict[str, int] = {}
        self._uncertain: dict[str, int] = {}
        # Set when the capture is released: nothing is appended afterwards.
        self._closed = False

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
        except Exception:  # pragma: no cover — last-resort guard
            pass
        self.warn_dropped(stream)

    def warn_dropped(self, stream: str) -> None:
        """Log, once per stream, that events for *stream* are being lost. Never raises."""
        try:
            with self._lock:
                first = stream not in self._warned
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

    def _note_late(self, stream: str) -> None:
        """Say, once per stream, that an event came after the capsule was finished.

        capture-health.json is written by then, so the log is the only place left.
        """
        if stream not in self._late_streams:
            self._late_streams.add(stream)
            logger.warning(
                "capture: an event for %s arrived after run %s was finished; it is not in the "
                "capsule, and further ones are dropped without a message",
                stream,
                self._run_id,
            )

    def _refuse_ambiguous(self, stream: str) -> bool:
        """True when this write comes through a thread scope that was only inherited while
        another capture is live: it is discarded, and the capture layer has counted it.

        The counterpart of what the capsule writer does for model and tool calls. When the
        guard itself fails the write is refused too, and counted as a drop: nothing is filed
        on a guess, and the capsule does not read complete.
        """
        guard = _ambiguous_write_guard
        if guard is None:
            return False
        try:
            if not scope_is_inherited() or _resolve("recorder") is not self:
                return False
            return bool(guard(self, stream))
        except Exception:  # pragma: no cover — last-resort guard
            self._note_drop(stream)
            return True

    def _append(self, filename: str, data: dict) -> None:  # type: ignore[type-arg]
        """Append a JSON record to a JSONL file. Never raises."""
        if self._refuse_ambiguous(filename):
            return
        try:
            if self.content_policy is not None and not self.content_policy.is_legacy:
                from novafabric.capture._event_content_projection import (
                    apply_event_content_policy,
                )

                data = apply_event_content_policy(filename, data, self.content_policy)
            line = json.dumps(data, separators=(",", ":")) + "\n"
            with self._lock as held:
                if not held:
                    raise CaptureBusy("the event recorder was busy")
                late = self._closed
                if not late:
                    # O_NOFOLLOW | O_NONBLOCK: a link or FIFO planted at the stream
                    # is refused (counted as a drop), never written through.
                    with open_capsule_file_for_write(
                        self._capsule_dir, filename, mode="a", operation="the event recorder"
                    ) as f:
                        # A failed write (disk full) leaves no partial line behind.
                        append_line(f, line.encode("utf-8"))
            if late:
                self._note_late(filename)
        except Exception:
            # fail-open: never block the agent workflow — but never lose
            # the fact that an event was lost, either.
            self._note_drop(filename)

    def close(self) -> None:
        """Append nothing more; waits, briefly, for an append already in progress."""
        self._closed = True
        if self._lock.acquire():
            self._lock.release()

    def note_unattributed(self, stream: str, count: int = 1) -> None:
        """Count one record that may have been this run's and was not written to it.

        Raised where no single capture owns the context. It counts as a dropped event,
        so what reads ``dropped_events`` sees it.
        """
        try:
            with self._lock:
                self._drops[stream] = self._drops.get(stream, 0) + 1
                self._unattributed[stream] = self._unattributed.get(stream, 0) + 1
        except Exception:  # pragma: no cover — last-resort guard
            pass

    def note_discarded_ambiguous(self, stream: str, count: int = 1) -> None:
        """Count one record that came through a thread scope that was only inherited, while
        another capture was live, and was written nowhere.

        A worker started inside one run that serves another's job cannot be told from the
        first run's own thread, so the record may be either run's. It counts as a dropped,
        unattributed event (so the capsule reads as having a gap) and under its own key, so a
        reader can tell why. Counts only: nothing of the record is kept.
        """
        try:
            with self._lock:
                self._drops[stream] = self._drops.get(stream, 0) + count
                self._unattributed[stream] = self._unattributed.get(stream, 0) + count
                self._discarded_ambiguous[stream] = self._discarded_ambiguous.get(stream, 0) + count
        except Exception:  # pragma: no cover — last-resort guard
            pass

    def reinit_lock_after_fork(self) -> None:
        self._lock = CaptureLock()

    def note_drop(self, stream: str) -> None:
        """Count one record that a capture hook failed to persist to *stream*.

        For hooks that write through the capsule writer rather than this
        recorder (e.g. the MCP hook's ``tool-calls.jsonl`` records): the loss
        joins :attr:`drop_counts` and is written by :meth:`finalize_health`
        like the recorder's own drops — when this recorder is the one
        finalized. Never raises; warns once per stream.
        """
        self._note_drop(stream)

    def hold_drop(self, stream: str) -> EventRecorder | None:
        """Count one record that is lost unless :meth:`take_back_drop` follows.

        Counted first, so that a call still under way when the process ends is not
        forgotten. Returns the recorder that counted it, on which the caller takes it
        back or logs the loss (:meth:`warn_dropped`). Never raises.
        """
        try:
            with self._lock:
                self._drops[stream] = self._drops.get(stream, 0) + 1
        except Exception:  # pragma: no cover — last-resort guard
            return None
        return self

    def take_back_drop(self, stream: str) -> None:
        """Undo one :meth:`hold_drop`: the record was written after all. Never raises."""
        try:
            with self._lock:
                left = self._drops.get(stream, 0) - 1
                if left > 0:
                    self._drops[stream] = left
                else:
                    self._drops.pop(stream, None)
        except Exception:  # pragma: no cover — last-resort guard
            pass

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

    def merge_drops(
        self, counts: Mapping[str, int], *, source: str,
        uncertain: Mapping[str, int] | None = None,
    ) -> None:
        """Add drops another recorder counted, e.g. the workload process's (M14).

        The counts join :attr:`drop_counts`, and :meth:`finalize_health` then
        breaks the total down by source in the optional ``sources`` block. A
        non-positive or non-integer count is ignored. *uncertain* is the share of
        *counts* that may have been recorded after all. Never raises.
        """
        try:
            with self._lock:
                bucket = self._merged.setdefault(source, {})
                for stream, n in counts.items():
                    if type(n) is not int or n <= 0:
                        continue
                    self._drops[stream] = self._drops.get(stream, 0) + n
                    bucket[stream] = bucket.get(stream, 0) + n
                for stream, n in (uncertain or {}).items():
                    self._uncertain[stream] = self._uncertain.get(stream, 0) + n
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
    def lock(self) -> Any:
        """The lock an append holds (see capture.hooks: finalisers)."""
        return self._lock

    def move_to(self, capsule_dir: Path) -> None:
        """Write to *capsule_dir* from now on: the capsule's directory was renamed."""
        self._capsule_dir = capsule_dir

    @property
    def capsule_dir(self) -> Path:
        """The capsule this recorder writes to."""
        return self._capsule_dir

    @property
    def drop_counts(self) -> dict[str, int]:
        """Events dropped by fail-open handling, keyed by JSONL stream."""
        with self._lock:
            return dict(self._drops)

    def finalize_health(self, capsule_dir: Path | None = None) -> str | None:
        """Write ``capture-health.json`` if any events were dropped.

        Clean runs write nothing, so capsules without capture loss are
        byte-identical to earlier versions. A run whose workload tampered with
        capsule paths writes a report even with no drops. The file is replaced
        by an atomic rename, never written through a planted link. Fail-open
        like everything else.

        Returns None, or -- when a report was due and could not be written -- the
        ``metadata`` value the caller records in ``capsule.yaml`` instead
        (:data:`~novafabric._capsule_incomplete.HEALTH_UNWRITTEN_KEY`).
        """
        try:
            drops = self.drop_counts
            with self._lock:
                tampered = [dict(e) for e in self._tampered]
                disabled = dict(self._disabled)
                unattributed = dict(self._unattributed)
                discarded = dict(self._discarded_ambiguous)
                uncertain = dict(self._uncertain)
            if not drops and not tampered:
                return None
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
            # Additive, optional: the share of dropped_events that no capture's
            # scope owned, or that was still on its way at release (ADR-0224).
            if unattributed:
                report["unattributed_events"] = unattributed
            # Additive, optional: records discarded because they came through a thread scope
            # that was only inherited while another capture was live (a part of
            # unattributed_events, with the same counts as dropped_events). Counts only.
            if discarded:
                report["discarded_ambiguous_events"] = discarded
            # Additive, optional: the share of dropped_events of which it is not known
            # whether they were lost (an api-proxy had to forget what it recorded).
            if uncertain:
                report["uncertain_events"] = uncertain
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
        except Exception as exc:  # noqa: BLE001 -- fail-open, never silent
            # The absence of the report reads as a clean run, so say what it would
            # have held. The type only: a message can quote a path.
            lost = self.drop_counts
            logger.warning(
                "capture: could not write capture-health.json for run %s (%s); the capsule "
                "manifest will say so instead; lost: %s",
                self._run_id, type(exc).__name__, lost,
            )
            return health_unwritten_value(type(exc).__name__, lost)
        return None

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

    def record_asset(self, record: dict[str, Any]) -> None:
        """Append an asset resolution to ``assets.jsonl``. Fail-open."""
        self._append("assets.jsonl", record)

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
        """Append a NetworkEvent to ``network_events.jsonl``. Fail-open.

        Below ``forensic`` the URL is recorded without its query, fragment and path
        parameters.
        """
        try:
            from novafabric.capture.record import _payloads_enabled

            if not _payloads_enabled():
                url = url_without_parameters(url)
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

    def record_gateway_receipt(self, receipt: Mapping[str, Any]) -> None:
        """Append one gateway receipt to ``gateway_receipts.jsonl``. Fail-open.

        The run id is this run's: a receipt naming another run is refused. A refused
        receipt is counted as a drop. Each line is a receipt as its schema has it.
        """
        stream = "gateway_receipts.jsonl"
        try:
            # Imported here: this module is on the workload's start-up path.
            from novafabric.provenance.gateway_receipt import (
                SCHEMA_VERSION,
                GatewayReceiptError,
                parse_gateway_receipt,
            )

            if receipt.get("run_id") not in (None, self._run_id):
                logger.warning("novafabric: gateway receipt names another run; not recorded")
                self._note_drop(stream)
                return
            try:
                parsed = parse_gateway_receipt(
                    {**receipt, "schema_version": SCHEMA_VERSION, "run_id": self._run_id}
                )
            except GatewayReceiptError as exc:
                # The message names fields and rules, never values.
                logger.warning("novafabric: gateway receipt not recorded: %s", exc)
                self._note_drop(stream)
                return
            # exclude_unset: what nobody reported stays absent, not null or empty.
            self._append(stream, parsed.model_dump(mode="json", exclude_unset=True))
        except Exception:
            self._note_drop(stream)
