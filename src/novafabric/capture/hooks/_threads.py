"""Carry the capture scope across thread boundaries (ADR-0224 D3 ▸ Amendment 4).

A :class:`threading.Thread` starts with an **empty** context, so without help a
thread a capture starts resolves no capture scope, and its records have to be
placed by rule (``_lifecycle``), which gives them to nobody when captures
overlap.

While the patch layer is installed this hook makes two entry points carry the
scope that is bound where the work was *handed off*:

``threading.Thread.start``
    The starting context's innermost scope is bound for the thread's
    ``run``. Covers ``threading.Timer`` and ``Thread`` subclasses, since they
    all go through ``start``.
``concurrent.futures.ThreadPoolExecutor.submit``
    Bound **per work item**, not per worker. A pool's workers outlive the
    capture that started them, so start-time inheritance alone would pin every
    later item — from any capture — to the first one. Each item instead runs
    under its submitter's scope, ``None`` included, and the worker keeps
    nothing. ``Executor.map`` and ``loop.run_in_executor`` go through
    ``submit``; ``asyncio.to_thread`` already copies its context.

Invariants:

- **Fail-open.** Any failure in the propagation path runs the workload exactly
  as it would have run unpatched. Workload exceptions propagate unchanged.
- **Bounded, no cross-run state.** The only thing carried is a reference to the
  scope object. Scopes are revocable (Amendment 3): a thread that outlives its
  capture resolves nothing, neither the finished capture nor another one.
  Nothing is registered globally per thread or per item.
- **No import-time side effects.** Patching happens in :meth:`install` only.

Not covered (stated, not rounded to zero): threads started *before* the capture
bound its scope, threads started by native code, and long-lived workers other
than ``ThreadPoolExecutor``'s that pick work off a queue. Those carry no scope (or
an ended one) and, outside a ``nova capture`` child, their records are not written:
the live captures count them as missing. A worker of your own that was started
inside a capture keeps that capture's scope while it lasts, as a task created inside a
capture does. While no other capture is live its records are that capture's. While another
is live it cannot be told from a thread serving the other run, so what it records is
**discarded**: written to neither capsule, counted (``discarded_ambiguous_events``) and
marked incomplete in every live run. That holds for a plain child thread of a run too. Hand
the sender's context over with each job (``contextvars.copy_context().run``), or use an
executor: either holds the scope explicitly and is never discarded. A pool's own helper threads
(``multiprocessing.pool.ThreadPool``'s handlers, the process pool's manager thread) keep
no scope, since they run the callbacks of every submitter.

Two cases are not detected, because the check then sees one capture and takes it for the
case where a capture is alone: a job that run B queued to a worker started inside run A and
that runs after B has ended is filed into A (A reads only "contended", with no count); and
with a whole-process capture and one run A, a worker started inside A that serves a job of the
workload itself is filed into A and missing from the whole-process capture. When a record is
discarded, a whole-process capture is marked incomplete too, since it may have been its own.
"""

from __future__ import annotations

import concurrent.futures
import sys
import threading
from typing import Any

from novafabric.capture import event_recorder as _er
from novafabric.capture._locks import CaptureLock

#: Process-wide patch state, guarded by ``_lock``. The originals are captured
#: once; ``_active`` gates the wrappers so that a teardown which cannot restore
#: the original (something else patched over ours) leaves an inert wrapper in
#: the chain rather than a re-patch that would recurse.
_lock = CaptureLock()
_orig_start: Any = None
_orig_submit: Any = None
_active = False
_owner: object | None = None
_executor_worker_fn: Any = None


def reinit_lock_after_fork() -> None:
    """A forked child has none of the threads that may have held the lock."""
    global _lock
    _lock = CaptureLock()


def _executor_worker() -> Any:
    try:
        from concurrent.futures import thread as _cft

        return getattr(_cft, "_worker", None)
    except Exception:  # pragma: no cover — defensive
        return None


def _is_pool_worker(thread: threading.Thread) -> bool:
    """True for a thread that serves items, or runs callbacks, for whoever sends them."""
    process_pool = sys.modules.get("concurrent.futures.process")
    manager = getattr(process_pool, "_ExecutorManagerThread", None)
    if manager is not None and isinstance(thread, manager):
        return True  # runs the done-callbacks of every submitter's futures
    target = getattr(thread, "_target", None)
    if target is None:
        return False
    pool = sys.modules.get("multiprocessing.pool")  # ThreadPool's workers and its handlers
    if target is _executor_worker_fn or target is getattr(pool, "worker", None):
        return True
    pool_class = getattr(pool, "Pool", None)
    return pool_class is not None and any(
        target == getattr(pool_class, name, None)
        for name in ("_handle_workers", "_handle_tasks", "_handle_results")
    )


def _patched_start(self: threading.Thread, *args: Any, **kwargs: Any) -> Any:
    if _active:
        try:
            snapshot = _er.current_scope_snapshot()
            # A pool worker must not keep the scope of whoever happened to start it
            # for the life of the pool. Executor items get theirs from submit.
            if snapshot is not None and not _is_pool_worker(self):
                run = self.run

                def _run_in_scope() -> None:
                    try:
                        _er.run_inherited(snapshot, run)
                    finally:
                        # A finished Thread object must not retain the scope.
                        self.__dict__.pop("run", None)

                self.run = _run_in_scope  # type: ignore[method-assign]
        except Exception:
            pass  # fail-open: start the thread exactly as unpatched
    return _orig_start(self, *args, **kwargs)


def _patched_submit(self: Any, fn: Any, /, *args: Any, **kwargs: Any) -> Any:
    if _active:
        try:
            snapshot = _er.current_scope_snapshot()
            # A submitter that only inherited its scope cannot vouch for the item's.
            run = _er.run_inherited if _er.scope_is_inherited() else _er.run_with_scope
        except Exception:
            pass  # fail-open: submit exactly as unpatched
        else:
            # Wrapped even when *snapshot* is None: the item must run with no
            # scope rather than whatever the worker thread happens to hold.
            return _orig_submit(self, run, snapshot, fn, *args, **kwargs)
    return _orig_submit(self, fn, *args, **kwargs)


class ThreadContextHook:
    """Patch ``Thread.start`` and ``ThreadPoolExecutor.submit`` while installed.

    Same constructor shape as the SDK hooks so ``capture.hooks`` can hold it in
    ``_installed``; it records nothing itself.
    """

    def __init__(self, writer: Any = None, parent_span_id: str = "") -> None:
        self._installed = False

    def install(self) -> None:
        global _orig_start, _orig_submit, _active, _owner, _executor_worker_fn
        with _lock:
            if _owner is not None:
                return  # one patch layer per process, like the other hooks
            if _executor_worker_fn is None:
                _executor_worker_fn = _executor_worker()
            if _orig_start is None:
                _orig_start = threading.Thread.start
                threading.Thread.start = _patched_start  # type: ignore[method-assign]
            if _orig_submit is None:
                _orig_submit = concurrent.futures.ThreadPoolExecutor.submit
                concurrent.futures.ThreadPoolExecutor.submit = _patched_submit  # type: ignore[method-assign]
            _active = True
            _owner = self
            self._installed = True

    def uninstall(self) -> None:
        global _orig_start, _orig_submit, _active, _owner
        with _lock:
            if not self._installed or _owner is not self:
                return
            _active = False
            # Restore only what is still ours on top. If something patched over
            # us, our wrapper stays in its chain, inert, and is reused by the
            # next install instead of being wrapped a second time.
            if threading.Thread.start is _patched_start:
                threading.Thread.start = _orig_start  # type: ignore[method-assign]
                _orig_start = None
            if concurrent.futures.ThreadPoolExecutor.submit is _patched_submit:
                concurrent.futures.ThreadPoolExecutor.submit = _orig_submit  # type: ignore[method-assign]
                _orig_submit = None
            _owner = None
            self._installed = False
