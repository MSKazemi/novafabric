"""Which captures are live in this process, and whose a record is (ADR-0224).

One patch layer serves every live capture. A record raised inside a capture's scope is that
capture's. A record raised where no live scope is bound is never given to a capture because
it happens to be the only one:

* a capture that declared it covers the whole process (the ``nova capture`` child) takes a
  record raised with no scope at all;
* otherwise it is written nowhere, and every live capture counts it in
  ``capture-health.json``. So does a record raised in the scope of a capture that has ended.

A call that will produce a record is noted when it starts, so that a capture released
while it is still open says so. Writers and recorders handed out here stop writing when
their capture is released.
"""

from __future__ import annotations

import atexit
import functools
import gc
import inspect
import logging
import os
import shutil
import tempfile
import threading
import types
from collections.abc import (
    Awaitable,
    Callable,
    Collection,
    Coroutine,
    Generator,
    Iterator,
)
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from typing import Any, TypeVar

from novafabric.capture import _locks
from novafabric.capture import event_recorder as _er
from novafabric.capture._locks import CaptureBusy, CaptureLock, run_unblocked
from novafabric.capture.streams import CAPSULE_STREAMS

_log = logging.getLogger(__name__)

MODEL_CALLS = "model-calls.jsonl"
TOOL_CALLS = "tool-calls.jsonl"

#: How long a release waits for a record being written before it gives up: a bound on
#: any lock cycle the garbage collector could close by running a release mid-write.
CLOSE_WAIT_S = 5.0

#: Guards the registry. Reentrant: the garbage collector can run an abandoned stream's
#: release on a thread that is already inside it.
LOCK = CaptureLock()

_captures: dict[str, LiveCapture] = {}


#: Set on the thread that is writing the records of a capture's unread replies.
_ENDING = threading.local()


@contextmanager
def ending_unread_replies() -> Iterator[None]:
    """The model-call records written meanwhile are of replies nothing read to their
    end; they are stored without text unless the run opted in."""
    _ENDING.unread = True
    try:
        yield
    finally:
        _ENDING.unread = False


class LiveCapture:
    """One capture between its ``install_all()`` and its release."""

    def __init__(
        self, token: str, writer: Any, span_id: str, *, layer_span_id: str,
        process_wide: bool = False,
    ) -> None:
        self.token = token
        self.writer = writer
        self.span_id = span_id
        #: The span id the shared hooks were built with; replaced by :attr:`span_id`.
        self.layer_span_id = layer_span_id
        self.process_wide = process_wide
        self.recorder: _er.EventRecorder | None = None
        #: True when the recorder was made for this capture, so release closes it.
        self.owns_recorder = False
        #: A record that may have been this run's is not in its capsule.
        self.gap = False
        #: Losses the recorder had already counted before this capture took it.
        self.drops_before = 0
        #: Calls still open that this capture may be owed a record of, per stream.
        self.pending: dict[str, int] = {}
        self._settled = False
        self.live = True
        self.lock = CaptureLock()
        self.sink = CaptureWriter(self)

    def write(self, method: str, *args: Any, **kwargs: Any) -> None:
        """Call the writer's *method* while this capture is live; drop it afterwards."""
        with self.lock as held:
            if not held:
                self.gap = True
                raise CaptureBusy("the capsule was busy; the record was not written")
            if not self.live:
                _log.debug("capture: a record arrived after its capsule closed; dropped")
                return
            record = args[-1] if args else None
            if (
                isinstance(record, dict)
                and record.get("parent_span_id") == self.layer_span_id
                and self.span_id != self.layer_span_id
            ):
                record["parent_span_id"] = self.span_id
            if method == "append_model_call" and getattr(_ENDING, "unread", False):
                from novafabric.capture._content_opt_in import without_text

                args = (without_text(args[0], self.writer),)
            getattr(self.writer, method)(*args, **kwargs)

    @property
    def has_gap(self) -> bool:
        """True when this capture's capsule may be missing records."""
        if self.gap:
            return True
        recorder = self.recorder
        # A whole-process capture's losses are merged by the orchestrator.
        if recorder is None or self.process_wide:
            return False
        return sum(recorder.drop_counts.values()) > self.drops_before

    def close(self) -> None:
        """Stop writing to the capsule, after any record being written now.

        Call it without the layer lock held (see :data:`CLOSE_WAIT_S`).
        """
        owed = self._refuse_writes()
        # Then wait out a write already under way. Never the other way round: a thread
        # that holds the registry can be made to wait for this lock by the collector.
        if self.lock.acquire(timeout=CLOSE_WAIT_S):
            self.lock.release()
        else:
            self.gap = True
            _log.warning("capture: closing a capsule without waiting for a slow write")
        self._declare(owed)

    def _refuse_writes(self) -> dict[str, int]:
        """Stop taking records, and answer which calls are still open, per stream.

        One step under the registry lock, so that a call whose record will be refused
        cannot have left the count. Empty on every call after the first.
        """
        with LOCK:
            self.live = False
            owed = {} if self._settled else dict(self.pending)
            self._settled = True
        return owed

    def _declare(self, owed: dict[str, int]) -> None:
        for stream, count in owed.items():
            self.gap = True
            if self.recorder is not None:
                self.recorder.note_unattributed(stream, count)


# What finalisers may do (capture/_locks.py states the whole invariant)
#
# A finaliser is any code a garbage collection can start. It never needs to wait: a release
# is decorated finaliser_safe, so that a thread holding any capture lock hands it on, and a
# call that was closed instead of finished records nothing (abandonment_safe). Should one be
# reached some other way, every wait below it is bounded all the same.
#
# Lock order: the layer lock, then the hook-owner lock, then LOCK (the registry). LOCK, each
# capture's lock and each recorder's lock are leaves: nothing waits for another capture lock
# while holding one. A capture's lock in particular is never held while waiting for LOCK
# (close() takes them one after the other).


def finaliser_safe(function: _F) -> _F:
    """Decorate a release a finaliser can reach. It must return nothing: see run_unblocked()."""

    @functools.wraps(function)
    def run(*args: Any, **kwargs: Any) -> None:
        run_unblocked(functools.partial(function, *args, **kwargs))

    return run  # type: ignore[return-value]


def _on_collection(phase: str, _info: dict[str, int]) -> None:
    """Code the collector runs belongs to no capture that merely happens to be current.

    A capture covering a whole process (``nova capture``) is the exception while it is
    alone: there is nobody else to mistake the work for.
    """
    if phase == "stop":
        _er.collection_ended()
    elif any(not capture.process_wide for capture in list(_captures.values())):
        _er.collection_started()


def register(capture: LiveCapture, *, limit: int) -> bool:
    """Add *capture*; False, leaving nothing behind, when *limit* captures are live."""
    _locks.start_worker()
    if _on_collection not in gc.callbacks:
        gc.callbacks.append(_on_collection)
    with LOCK:
        if len(_captures) >= limit:
            return False
        _captures[capture.token] = capture
        return True


def get(token: str) -> LiveCapture | None:
    with LOCK:
        return _captures.get(token)


def remove(token: str) -> LiveCapture | None:
    with LOCK:
        return _captures.pop(token, None)


def live_captures() -> list[LiveCapture]:
    with LOCK:
        return list(_captures.values())


def peek_captures() -> list[LiveCapture]:
    """The captures as of now, read without the registry lock.

    For what a finaliser can reach: a record written as a call is collected must
    not wait for LOCK. Copying the values is one step under the interpreter lock.
    """
    return list(_captures.values())


def reset() -> None:
    """Forget every capture (process reset and test isolation)."""
    with LOCK:
        for capture in _captures.values():
            capture.live = False
        _captures.clear()


def reinit_locks_after_fork() -> None:
    """A forked child has none of the threads that may have held these."""
    global LOCK
    LOCK = CaptureLock()
    for capture in _captures.values():
        capture.lock = CaptureLock()
        if capture.recorder is not None:
            capture.recorder.reinit_lock_after_fork()
    _unattributed.reinit_lock_after_fork()


def _process_capture(live: list[LiveCapture]) -> LiveCapture | None:
    """The capture covering the whole process, for a context with no scope at all."""
    if _er.context_is_orphaned():
        return None  # an ended capture's record is nobody else's
    return next((c for c in live if c.process_wide), None)


# What is recorded and logged about an unbound record is a name from this table,
# never the caller's string.
_STREAM_NAMES = {name: name for name in CAPSULE_STREAMS}


def place(stream: str) -> LiveCapture | None:
    """The capture an unbound *stream* record goes to, or None.

    Every live capture that does not get it is marked as having a gap.
    """
    stream = _STREAM_NAMES.get(stream, "other")
    with LOCK:
        live = [c for c in _captures.values() if c.live]
        recipient = _process_capture(live)
        missed = [c for c in live if c is not recipient]
        for capture in missed:
            capture.gap = True
    for capture in missed:
        if capture.recorder is not None:
            capture.recorder.note_unattributed(stream)
    if recipient is None and missed:
        _log.debug(
            "capture: a %s record has no capture's scope; not written", stream,
            extra={"nova_event": "capture.unscoped_record_dropped", "stream": stream},
        )
    return recipient


def _pending_targets() -> list[LiveCapture]:
    """Whom a call starting here may owe a record. Call with :data:`LOCK` held."""
    if _er.context_is_suppressed():
        return []
    bound = _er.get_current_writer(None)
    if isinstance(bound, CaptureWriter):
        return [bound.capture]
    return [c for c in _captures.values() if c.live]


def begin_call(stream: str) -> Callable[[], bool]:
    """Note a call that will produce a *stream* record; call the result once, after it.

    The result answers whether a release has already counted the call as missing, so
    that a record arriving too late is not counted a second time.

    Fail-open: the bookkeeping never reaches the workload's call.
    """
    if _abandoned.get():
        return lambda: True
    try:
        with LOCK:
            targets = _pending_targets()
            for capture in targets:
                capture.pending[stream] = capture.pending.get(stream, 0) + 1
    except Exception as exc:  # noqa: BLE001
        _log.debug("capture: could not note a call in flight (%s)", type(exc).__name__)
        return lambda: False

    def done() -> bool:
        if _abandoned.get():
            # No outcome to record: it stays open, and its captures say they are incomplete.
            return True
        with LOCK:
            counted = any(capture._settled for capture in targets)
            for capture in targets:
                left = capture.pending.get(stream, 0) - 1
                if left > 0:
                    capture.pending[stream] = left
                else:
                    capture.pending.pop(stream, None)
        return counted

    return done


_F = TypeVar("_F", bound=Callable[..., Any])
_R = TypeVar("_R")


#: True while a call that was closed instead of finished runs its own cleanup.
_abandoned: ContextVar[bool] = ContextVar("novafabric_abandoned_call", default=False)


@types.coroutine
def _guard_abandonment(coroutine: Coroutine[Any, Any, Any]) -> Generator[Any, Any, Any]:
    """Await *coroutine*; if it is closed instead, let nothing it then does be recorded.

    The collector closes a dropped coroutine in whatever context it happens to run in,
    which can be another run's: a record or a lock taken then would be that run's.
    """
    steps = coroutine.__await__()
    owner = _er.get_current_writer(None)  # asked now: it is closed in somebody's context
    try:
        item = steps.send(None)
        while True:
            thrown: list[BaseException] = []
            try:
                sent = yield item
            except GeneratorExit:
                if isinstance(owner, CaptureWriter):
                    owner.capture.gap = True  # what it does on the way out is not recorded
                token = _abandoned.set(True)
                try:
                    with _er.suppressed_capture():
                        steps.close()
                finally:
                    _abandoned.reset(token)
                raise
            except BaseException as exc:  # noqa: BLE001 -- cancellation included: pass it in
                thrown.append(exc)
            # Thrown in after the handler above has ended. Inside it, whatever the call raises
            # next would get *exc* as its context, and anyio then takes the workload's own
            # cancellation for one of its scopes' and swallows it. Popped: a name that keeps
            # the exception would keep this frame alive with it.
            item = steps.throw(thrown.pop()) if thrown else steps.send(sent)
    except StopIteration as stop:
        return stop.value


def guarded(awaitable: Awaitable[_R]) -> Awaitable[_R]:
    """Guard the coroutine of an application's run, as :func:`abandonment_safe` a call's."""
    if not inspect.iscoroutine(awaitable):
        return awaitable
    return _guard_abandonment(awaitable)


def abandonment_safe(function: _F) -> _F:
    """Decorate an async wrapper that records a call: see :func:`_guard_abandonment`."""

    @functools.wraps(function)
    async def run(*args: Any, **kwargs: Any) -> Any:
        return await _guard_abandonment(function(*args, **kwargs))

    return run  # type: ignore[return-value]


def tracked(stream: str) -> Callable[[_F], _F]:
    """Decorate a hook's wrapper: the call and its record count as one open call."""

    def decorate(function: _F) -> _F:
        if inspect.iscoroutinefunction(function):

            @functools.wraps(function)
            async def call(*args: Any, **kwargs: Any) -> Any:
                done = begin_call(stream)
                try:
                    return await function(*args, **kwargs)
                finally:
                    done()

            return abandonment_safe(call)  # type: ignore[return-value]

        @functools.wraps(function)
        def run(*args: Any, **kwargs: Any) -> Any:
            done = begin_call(stream)
            try:
                return function(*args, **kwargs)
            finally:
                done()

        return run  # type: ignore[return-value]

    return decorate


def _note_ambiguous(owner: LiveCapture | None, stream: str) -> bool:
    """Discard-count a *stream* record that came through an inherited thread scope of *owner*,
    on every live run, when another run is live. True when it was counted: the record is
    ambiguous and must be written nowhere.

    Every live run is marked incomplete: the record may be any of theirs, and nothing says
    which. Counts only; nothing of the record is kept. A capture that covers the whole process
    (``nova capture``) is not another run: it takes the records no run's scope reaches, so a
    thread of a run, with that capture the only other, has nobody to be mistaken for. When a
    discard does happen it is marked incomplete and counts the record as well, because the
    record may have been the process's own.
    """
    with LOCK:
        live = [c for c in _captures.values() if c.live]
    runs = [c for c in live if not c.process_wide]
    if owner is None or owner.process_wide or not any(c is not owner for c in runs):
        return False
    for capture in live:  # a whole-process capture too: the record may have been its own
        capture.gap = True
        if capture.recorder is not None:
            capture.recorder.note_discarded_ambiguous(stream)
    return True


def _refuse_ambiguous(writer: CaptureWriter, stream: str) -> bool:
    """True when a record is to be written nowhere: it comes through a thread scope that was
    only inherited, while another capture is live.

    A thread started inside one run that later serves another run's job cannot be told from
    that run's own thread, so its records may belong to the other run. They are discarded,
    never filed into the capture whose scope the thread inherited and never into another, and
    every live capture counts them (``discarded_ambiguous_events``) and reads as incomplete.
    Work that holds its scope explicitly (the capture's own thread, a task, an executor item
    whose submitter held it explicitly, a copied context) is never refused. If the check
    itself fails the record is refused as well: nothing is filed on a guess. It never raises.
    """
    try:
        if not _er.scope_is_inherited() or _er.get_current_writer(None) is not writer:
            return False
        return _note_ambiguous(writer.capture, stream)
    except Exception as exc:  # noqa: BLE001
        _log.debug("capture: could not check an inherited thread scope (%s)", type(exc).__name__)
        writer.capture.gap = True  # nothing was filed, so the capsule must not read complete
        return True


def _refuse_ambiguous_recorder(recorder: _er.EventRecorder, stream: str) -> bool:
    """:func:`_refuse_ambiguous` for a record the capture's recorder writes itself (file,
    network and approval events)."""
    with LOCK:
        owner = next((c for c in _captures.values() if c.live and c.recorder is recorder), None)
    return _note_ambiguous(owner, stream)


_er.set_ambiguous_write_guard(_refuse_ambiguous_recorder)


class CaptureWriter:
    """The writer a capture's scope holds: its capsule writer, closed on release."""

    def __init__(self, capture: LiveCapture) -> None:
        self._capture = capture

    @property
    def capture(self) -> LiveCapture:
        return self._capture

    def _file(self, stream: str, method: str, *args: Any, **kwargs: Any) -> None:
        if _refuse_ambiguous(self, stream):
            return
        self._capture.write(method, *args, **kwargs)

    def append_model_call(self, record: dict[str, Any]) -> None:
        self._file(MODEL_CALLS, "append_model_call", record)

    def append_tool_call(self, record: dict[str, Any]) -> None:
        self._file(TOOL_CALLS, "append_tool_call", record)

    def append_trace_span(self, record: dict[str, Any]) -> None:
        self._file("trace.jsonl", "append_trace_span", record)

    def append_jsonl(
        self, filename: str, record: dict[str, Any], *, content: Collection[str] = ()
    ) -> None:
        self._file(filename, "append_jsonl", filename, record, content=content)

    def append_tool_permission_event(self, event_dict: dict[str, Any]) -> None:
        self._file("tool-permission-events.jsonl", "append_tool_permission_event", event_dict)

    def write_text(self, filename: str, content: str) -> None:
        self._file(filename, "write_text", filename, content)

    def write_bytes(self, filename: str, content: bytes) -> None:
        self._file(filename, "write_bytes", filename, content)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._capture.writer, name)


#: The private directory below and the process that made it.
_nowhere_dir: tuple[int, Path] | None = None


def _nowhere() -> Path:
    """A private directory no capsule includes, for a path nothing can be meant by.

    It goes with the patch layer, and at the latest when the process exits: whatever
    a plugin wrote there may be captured content.
    """
    global _nowhere_dir
    with LOCK:
        pid = os.getpid()
        if _nowhere_dir is None or _nowhere_dir[0] != pid or not _nowhere_dir[1].is_dir():
            _nowhere_dir = (pid, Path(tempfile.mkdtemp(prefix="nova-unattributed-")))
        return _nowhere_dir[1]


def discard_private_directory() -> None:
    """Remove that directory, unless a parent process made it. Never raises."""
    global _nowhere_dir
    with LOCK:
        held = _nowhere_dir
        if held is None or held[0] != os.getpid():
            return
        _nowhere_dir = None
    shutil.rmtree(held[1], ignore_errors=True)


atexit.register(discard_private_directory)


class LayerWriter:
    """The writer the shared hooks are built with: resolves the capsule at each record."""

    #: The capture whose capsule directory was handed out, if any was. Whoever holds
    #: the path can write there without going through this class.
    path_owner: LiveCapture | None = None
    #: True once a directory outside every capsule was handed out instead.
    path_nowhere = False

    @property
    def holds_a_path(self) -> bool:
        """True when this writer's user holds a path that serves one capture only."""
        if self.path_nowhere:
            return True
        return self.path_owner is not None and not self.path_owner.process_wide

    def append_model_call(self, record: dict[str, Any]) -> None:
        self._route(MODEL_CALLS, "append_model_call", record)

    def append_tool_call(self, record: dict[str, Any]) -> None:
        self._route(TOOL_CALLS, "append_tool_call", record)

    def append_trace_span(self, record: dict[str, Any]) -> None:
        self._route("trace.jsonl", "append_trace_span", record)

    def append_jsonl(
        self, filename: str, record: dict[str, Any], *, content: Collection[str] = ()
    ) -> None:
        self._route(filename, "append_jsonl", record, filename, content=content)

    def append_tool_permission_event(self, event_dict: dict[str, Any]) -> None:
        self._route("tool-permission-events.jsonl", "append_tool_permission_event", event_dict)

    def write_text(self, filename: str, content: str) -> None:
        self._route(filename, "write_text", content, filename)

    def write_bytes(self, filename: str, content: bytes) -> None:
        self._route(filename, "write_bytes", content, filename)

    def _route(
        self, stream: str, method: str, value: Any, filename: str | None = None, **kwargs: Any
    ) -> None:
        if _er.context_is_suppressed():
            return
        args = (value,) if filename is None else (filename, value)
        bound = _er.get_current_writer(None)
        if bound is not None and bound is not self:
            getattr(bound, method)(*args, **kwargs)
            return
        target = place(stream)
        if target is not None:
            target.write(method, *args, **kwargs)

    @property
    def capsule_dir(self) -> Path:
        """The capsule directory, while one capture can be meant by it.

        Otherwise a directory that belongs to no capsule: this is read inside the
        workload's own calls, so it does not raise.
        """
        bound = _er.get_current_writer(None)
        with LOCK:
            live = [c for c in _captures.values() if c.live]
            owner = _process_capture(live)
            # Otherwise only the capture whose scope this is, and only while it is alone.
            alone = len(live) == 1 and isinstance(bound, CaptureWriter)
            if owner is None and alone and bound.capture is live[0]:
                owner = live[0]
            if owner is None:
                for capture in live:
                    capture.gap = True
            # Noted under the lock: a capture registering next must see it.
            if owner is None:
                self.path_nowhere = True
            else:
                self.path_owner = owner
        if owner is None:
            return _nowhere()
        directory: Path = owner.writer.capsule_dir
        return directory


class UnattributedRecorder(_er.EventRecorder):
    """What a context with no live scope records through while captures are live."""

    def __init__(self) -> None:
        super().__init__(capsule_dir=Path("."), run_id="", capsule_id="")

    def _append(self, filename: str, data: dict) -> None:  # type: ignore[type-arg]
        try:
            if _er.context_is_suppressed():
                return
            target = place(filename)
            if target is not None and target.recorder is not None:
                ids = {"run_id": target.recorder._run_id,
                       "capsule_id": target.recorder._capsule_id}
                target.recorder._append(filename, {**data, **ids})
        except Exception as exc:  # noqa: BLE001 -- recording never fails the workload
            _log.debug("capture: could not place an unbound event (%s)", type(exc).__name__)

    def note_drop(self, stream: str) -> None:
        if _er.context_is_suppressed():
            return
        target = place(stream)
        if target is not None and target.recorder is not None:
            target.recorder.note_drop(stream)

    _note_drop = note_drop

    def hold_drop(self, stream: str) -> _er.EventRecorder | None:
        if _er.context_is_suppressed():
            return None
        target = place(stream)
        if target is None or target.recorder is None:
            return None  # counted as unattributed, or no capture to count it in
        held: _er.EventRecorder | None = target.recorder.hold_drop(stream)
        return held

    def finalize_health(self, capsule_dir: Path | None = None) -> str | None:
        """Nothing: it has no capsule. Each capture writes its own report."""
        return None

    def note_disabled_emitter(self, stream: str, error_type: str) -> None:
        target = place(stream)
        if target is not None and target.recorder is not None:
            target.recorder.note_disabled_emitter(stream, error_type)


_unattributed = UnattributedRecorder()


def unbound_recorder() -> _er.EventRecorder | None:
    """The recorder for a context with no live scope; None when no capture can record."""
    with LOCK:
        usable = any(c.recorder is not None for c in _captures.values())
        return _unattributed if usable else None


_er.set_unbound_recorder_provider(unbound_recorder)
