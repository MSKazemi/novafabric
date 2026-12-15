"""Capture's locks, and the thread that finishes what a finaliser could not.

A garbage collection can start between any two instructions, on any thread, whatever that
thread holds, and it runs finalisers: ``__del__``, weakref callbacks, and the cleanup of
every coroutine and generator it closes. Some of those end a capture or write a record,
through capture's own code or through a library that calls it. So no caller can be trusted
to be in a place where waiting is safe. Two rules make that harmless.

**Safety: no capture lock is waited for for ever.** Every lock in the capture, adapter and
SDK packages is a :class:`CaptureLock`, and every acquisition of one gives up after a
bound. A cycle of waiting threads that contains a wait for one of these locks therefore
cannot be permanent, whoever the callers are and whatever other locks are in it. A test
refuses a plain ``threading`` lock in those packages.

The bound covers these locks only. A release also logs, and calls redaction, scanning,
policy and library code, whose locks are waited for as usual. When a finaliser runs a
release on a thread that holds no capture lock, that code can wait on a lock the thread
already holds. Nothing here rules that out.

**No stall in the ordinary case: a thread that holds a capture lock hands work on.**
:class:`CaptureLock` counts what each thread holds, so :func:`run_unblocked` knows without
a list of locks. Work it cannot run goes to one worker thread through a queue whose
``put`` never blocks and is safe to call from a finaliser.

Waiting still happens in two cases, and both end: a finaliser on a thread that holds only
locks capture does not own, and one that runs between a lock being taken and counted. The
thread waits at most the bound. What it could not do is then reported, not done silently:
a write raises :class:`CaptureBusy` like any failed write, a release is queued again.

The order in which locks are taken is still kept (layer, hook owner, registry, then the
leaves); it is what makes giving up something that does not happen.
"""

from __future__ import annotations

import _thread
import atexit
import contextlib
import functools
import logging
import queue
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any

_log = logging.getLogger(__name__)

#: The longest a thread waits for a capture lock before it goes on without it.
WAIT_S = 5.0

#: The longest the interpreter's exit waits for what was handed to the worker.
EXIT_WAIT_S = 60.0


class CaptureBusy(TimeoutError):
    """A capture lock could not be had in time. An ``OSError``, like any failed write."""


class _Held(threading.local):
    depth = 0


_held = _Held()


class CaptureLock:
    """A reentrant lock that is waited for no longer than :data:`WAIT_S`.

    ``with lock as held:`` enters the block either way. A block that must not run without
    the lock checks *held*; one that only touches containers may not need to.
    """

    __slots__ = ("_lock",)

    def __init__(self) -> None:
        self._lock = threading.RLock()

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        if not blocking:
            held = self._lock.acquire(blocking=False)
        else:
            held = self._lock.acquire(timeout=WAIT_S if timeout < 0 else timeout)
        if held:
            _held.depth += 1
        return held

    def release(self) -> None:
        self._lock.release()
        _held.depth -= 1

    @contextlib.contextmanager
    def within(self, wait_s: float) -> Iterator[bool]:
        """``with`` this lock, waiting *wait_s* for it instead."""
        held = self.acquire(timeout=wait_s)
        try:
            yield held
        finally:
            if held:
                self.release()

    # A signal handler that raises between the lock being taken and the ``with`` block
    # being entered leaves it taken, which a ``with`` on a plain lock cannot do. Others
    # then give up after the bound and report it; nothing waits for ever.
    def __enter__(self) -> bool:
        return self.acquire()

    def __exit__(self, *exc: object) -> None:
        # A thread that gave up owns nothing, and could not have given up while it did.
        if self._lock._is_owned():  # type: ignore[attr-defined]
            self.release()

    def _is_owned(self) -> bool:
        return bool(self._lock._is_owned())  # type: ignore[attr-defined]


def holding() -> bool:
    """True when this thread holds any capture lock."""
    return _held.depth > 0


_queue: queue.SimpleQueue[Callable[[], object]] = queue.SimpleQueue()
#: Whoever takes it starts the one worker. It is never waited for.
_worker_token = _thread.allocate_lock()


def _work(jobs: queue.SimpleQueue[Callable[[], object]]) -> None:
    while True:
        job = jobs.get()
        try:
            job()
        except BaseException as exc:  # noqa: BLE001 -- nothing else would run the queue
            with contextlib.suppress(BaseException):
                _log.warning("capture: a deferred finaliser failed (%s)", type(exc).__name__)
        del job


def start_worker() -> None:
    """Start the worker now, so that a finaliser rarely has to."""
    if not _worker_token.acquire(blocking=False):
        return
    try:
        # Not threading.Thread: its start() waits, and takes locks of the threading module.
        _thread.start_new_thread(_work, (_queue,))
    except Exception as exc:  # noqa: BLE001 -- the job stays queued for the next start
        _worker_token.release()
        _log.warning("capture: could not start the deferred worker (%s)", type(exc).__name__)


def defer(function: Callable[..., object], *args: Any) -> None:
    """Call *function* on the worker thread. Never waits."""
    _queue.put(functools.partial(function, *args))
    start_worker()


def run_unblocked(function: Callable[..., object], *args: Any) -> None:
    """Call *function* now, or on the worker when this thread holds a capture lock.

    For what a finaliser can reach.
    """
    if holding():
        defer(function, *args)
    else:
        function(*args)


def _drain(timeout: float) -> tuple[bool, bool]:
    """Wait for what was deferred before this call: whether that finished in time, and
    whether it then left the worker nothing to do."""
    if not _worker_token.locked() and _queue.empty():
        return True, True
    done = _thread.allocate_lock()
    done.acquire()
    idle: list[bool] = []

    def mark() -> None:  # asked by the worker: from here its next job looks finished
        idle.append(_queue.empty())
        done.release()

    defer(mark)
    if not _worker_token.locked():  # no worker could be started: nothing will run it
        return False, False
    finished = done.acquire(timeout=timeout)
    return finished, finished and idle[0]


def drain_deferred(timeout: float = WAIT_S) -> bool:
    """Wait for what was deferred before this call. False when it did not finish in time."""
    return _drain(timeout)[0]


def _drain_at_exit() -> None:
    """Let the worker finish: exiting kills it, and a capsule it was writing with it."""
    deadline = time.monotonic() + EXIT_WAIT_S
    while True:
        finished, idle = _drain(max(0.0, deadline - time.monotonic()))
        if idle:  # else what ran handed on more
            return
        if not finished or time.monotonic() >= deadline:
            break
    _log.warning(
        "capture: exiting before deferred work finished; a capsule may be incomplete"
    )


def reset_after_fork() -> None:
    """A forked child has no worker, none of its queue and no lock anyone else holds."""
    global _queue, _worker_token
    _queue = queue.SimpleQueue()
    _worker_token = _thread.allocate_lock()
    _held.depth = 0


atexit.register(_drain_at_exit)
