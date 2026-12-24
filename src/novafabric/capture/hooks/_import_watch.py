"""Watches the workload's imports, to patch an SDK once it is loaded (``--fast-emit``).

The default capture path (:func:`novafabric.capture.hooks.install_all`) does not use
this module and leaves ``importlib`` alone: at interpreter startup (via the sitecustomize
loader) it imports every present target SDK in order to patch it. Measured (``-X
importtime``, this repo): ~700 ms for ``openai`` and ~340 ms for ``mcp``, paid even if
the workload never calls those SDKs. The older, simpler ``_deferred`` stays for the tool
seams of the adapters, which the default path installs too.

The fix is a **post-import hook**: a callback that runs *when the workload itself
has loaded the SDK* — and never runs (so the SDK is never imported) if the workload
does not use it.

Where it watches: the return of the two functions of ``importlib`` that every load goes
through. ``sys.monitoring`` (PEP 669) reports it for the code of these two functions only.
Nothing is replaced and no stack frame is added to an import, so a chain of nested
imports can be as deep as without us, and a traceback or a walk over the frames shows
what it shows without us.

* ``_LoaderBasics.exec_module`` runs the code of every module loaded from a file or a
  zip archive, whoever found it: another finder, a ``LazyLoader`` at first use, or a
  program that calls ``spec.loader.exec_module`` itself.
* ``_load_unlocked`` loads every module the import system finds, also a namespace
  package and one from a loader with its own ``exec_module`` or only ``load_module``.

A finder on ``sys.meta_path`` sees less: one in front of it answers first, a workload
may replace the list, and wrapping the loader it returns breaks the unusual ones.
Both names are private to ``importlib`` (the same in Python 3.12 to 3.15), and a process
has six monitoring tool ids, of which we take one of the two that no kind of tool is
meant to use. :func:`can_watch` says whether all this is there; if not, the caller must
import the SDKs at startup instead. Stdlib only (ADR-0024).

Safety invariants (never violated):

* **Never block the workload.** A callback that raises is swallowed — a broken
  hook must not break the workload's own import of its SDK.
* **Never lose the workload's signal.** What the workload's signal handler raises, such as
  its time limit, must reach the workload, also if the signal arrives during a callback:
  see :func:`_signals_held`.
* **Used up only by success.** A callback that returns ``False`` or raises has not done
  its work: it runs again at the next load after the SDK's module gained a name.
* **Once per module.** By default a callback is used up by the first load. With
  ``once=False`` it stays, and runs again when the module's code runs again: a reload,
  or a *new* module object (``mock.patch.dict(sys.modules)`` forgets the first one).
* **Loaded unseen.** A target that is in ``sys.modules`` without its load having been
  seen (executed by hand with a loader of its own) is noticed after the next load of
  any module.
* **Already-imported is honored.** If the target is already in ``sys.modules``
  when registered (rare at sitecustomize time, but possible), the callback
  runs immediately so no import is missed.
"""
from __future__ import annotations

import contextlib
import importlib
import logging
import os
import signal
import sys
import threading
import weakref
from types import CodeType, FrameType, FunctionType, ModuleType
from typing import Any, Callable

_log = logging.getLogger(__name__)

#: Returns ``False`` when it could not do its work yet; anything else is success.
PostImportCallback = Callable[["ModuleType"], "bool | None"]


class _Target:
    """One callback waiting for one module, and the module objects it has handled."""

    def __init__(
        self, name: str, callback: PostImportCallback, once: bool, late: Callable[[], None] | None
    ) -> None:
        self.name = name
        self.once = once
        self.late = late
        self._callback = callback
        #: The modules the callback had, each with how many names it had when the callback
        #: failed on it, or None if it succeeded. Not a set: a module may not be hashable.
        self._handled: list[tuple[weakref.ref[ModuleType], int | None]] = []
        #: Who runs the callback now, by process: a forked child inherits no claim.
        self._running: dict[int, object] = {}

    def waits_for(self, module: ModuleType) -> bool:
        for handled, names in self._handled:
            if handled() is module:
                return names is not None and names != len(_names(module))
        return True

    def run(self, module: ModuleType) -> bool:
        """Run the callback; True if it is done. False too if another thread runs it now."""
        claim, pid = object(), os.getpid()
        if self._running.setdefault(pid, claim) is not claim:
            return False
        try:
            done = _fail_open(self._callback, module) is not False
            self._handled = [
                *(old for old in self._handled
                  if (alive := old[0]()) is not None and alive is not module),
                (weakref.ref(module), None if done else len(_names(module))),
            ]
            if done and self.once and self in _targets.get(self.name, ()):
                _targets[self.name].remove(self)
        finally:
            self._running.pop(pid, None)
        return done


_targets: dict[str, list[_Target]] = {}
#: ``busy``: whether this thread is running callbacks.
_thread = threading.local()
#: The monitoring tool id we hold, and the code we watch.
_tool: int | None = None
_watched: tuple[CodeType, ...] = ()
#: How often to look for what the callbacks loaded; each may load what another waits for.
_ROUNDS = 8
#: 0, 1, 2 and 5 are meant for debuggers, coverage, profilers and optimizers.
_TOOL_IDS = (4, 3)


def _names(module: ModuleType) -> dict[str, Any]:
    """The module's namespace, without triggering a lazy module's load."""
    names: dict[str, Any] = object.__getattribute__(module, "__dict__")
    return names


def _fail_open(callback: PostImportCallback, module: ModuleType) -> bool | None:
    try:
        return callback(module)
    except Exception:  # noqa: BLE001 — never block the workload's import
        return False


def _signals_held(step: Callable[[], None]) -> None:
    """Run *step*; the workload's signal handlers run after it instead of inside it.

    A handler can raise (a time limit does), and a callback, its hook, and the SDK that
    the hook touches all have ``except Exception``. Blocking the signals is no way out:
    the kernel then gives them to another thread, Python still runs the handler here, and
    a process or thread started meanwhile would keep them blocked. So each Python handler
    is replaced for the time of *step*. As with a blocked signal, one that arrives again
    is handled once; but the second is let through at once, so that Ctrl-C pressed twice
    still ends a step that hangs.

    ``signal.signal`` undoes the workload's ``signal.siginterrupt(number, False)``.
    """
    if threading.current_thread() is not threading.main_thread():
        step()  # Python runs handlers on the main thread only
        return
    handlers: dict[int, Any] = {}
    arrived: dict[int, None] = {}
    holding = True

    def hold(number: int, frame: Any) -> None:
        if holding and number not in arrived:
            arrived[number] = None
        else:  # also when an exception kept us from giving the handler back
            handlers[number](number, frame)

    def give_back(number: int) -> None:
        if signal.getsignal(number) is hold:
            signal.signal(number, handlers[number])

    def deliver(number: int) -> None:
        handlers[number](number, sys._getframe())

    raised: BaseException | None = None
    try:
        if _handlers_can_be_set():
            for number in range(1, signal.NSIG):
                handler = signal.getsignal(number)
                if callable(handler):
                    handlers[number] = handler
                    signal.signal(number, hold)
        step()
    finally:
        holding = False
        # Any of these can raise what a handler raises; the others must still be done.
        for finish, numbers in ((give_back, handlers), (deliver, arrived)):
            for number in tuple(numbers):
                try:
                    finish(number)
                except BaseException as exc:  # noqa: BLE001 -- raised again below
                    raised = raised or exc
        if raised is not None:
            raise raised


def _handlers_can_be_set() -> bool:
    """False in a subinterpreter, where no signal handler runs either."""
    try:
        signal.signal(signal.SIGINT, None)  # changes nothing: not a handler
    except TypeError:
        return True
    except ValueError:
        return False
    return True


def _is_loading(name: str, module: ModuleType, ended: FrameType | None) -> bool:
    """Whether a thread is in one of the two functions for it: their return is to come.

    Not in *ended*, the call that returns right now.
    """
    for frame in sys._current_frames().values():
        at: FrameType | None = frame
        while at is not None:
            if at is not ended and any(at.f_code is code for code in _watched):
                loads = at.f_locals
                if loads.get("module") is module or getattr(loads.get("spec"), "name", "") == name:
                    return True
            at = at.f_back
    return False


def loaded_module(name: str, ended: FrameType | None = None) -> ModuleType | None:
    """*name* from ``sys.modules`` if it is a module that has finished loading.

    Not a stand-in a test put there (it has no spec), nor a lazy module still unused.
    """
    module = sys.modules.get(name)
    if not isinstance(module, ModuleType) or type(module).__name__ == "_LazyModule":
        return None
    spec = _names(module).get("__spec__")
    if spec is None or getattr(spec, "_initializing", False) or _is_loading(
        name, module, ended
    ):
        return None
    return module


def _waiting(ended: FrameType | None) -> list[tuple[_Target, ModuleType]]:
    """Every target that has been loaded and still waits, with its module."""
    ready = []
    for name, targets in tuple(_targets.items()):
        there = sys.modules.get(name) if targets else None
        if isinstance(there, ModuleType) and any(t.waits_for(there) for t in targets):
            module = loaded_module(name, ended)
            if module is not None:
                ready += [(t, module) for t in tuple(targets) if t.waits_for(module)]
    return ready


def _run(
    ready: list[tuple[_Target, ModuleType]],
    late: list[tuple[_Target, ModuleType]],
    ended: FrameType | None = None,
) -> None:
    """Run the callbacks of *ready*, then of *late*: these were loaded some time ago.

    A callback imports modules itself, and Python does not report what happens during
    one. So the targets that were loaded meanwhile come last. They are not late.
    """
    if not ready and not late:
        return

    def step() -> None:
        seen: list[tuple[_Target, ModuleType]] = []
        more = [*ready, *late]
        for _ in range(_ROUNDS):
            for target, module in more:
                if target.run(module) and (target, module) in late and target.late is not None:
                    with contextlib.suppress(Exception):  # never block the workload's import
                        target.late()
            seen += more
            more = [pair for pair in _waiting(ended) if pair not in seen]

    _thread.busy = True
    try:
        _signals_held(step)
    finally:
        _thread.busy = False


def _on_return(code: CodeType, _offset: int, returned: object) -> None:
    """One of the two functions returns. What this raises, the workload's import raises.

    So nothing here catches: only a signal handler of the workload can raise. The
    callbacks, which can fail, run under :func:`_signals_held`.
    """
    if getattr(_thread, "busy", False):
        return  # _run looks for what its callbacks loaded
    ended = sys._getframe(1)
    if code.co_name != "exec_module":
        if waiting := _waiting(ended):
            ready = [pair for pair in waiting if pair[1] is returned]
            _run(ready, [pair for pair in waiting if pair[1] is not returned], ended)
        return
    # The module's code has run: run its callbacks before anyone can use it.
    name = _names(ended.f_locals["module"]).get("__name__", "")
    if name not in _targets:
        return
    module = sys.modules.get(name)
    if isinstance(module, ModuleType):
        parent = sys.modules.get(name.rpartition(".")[0])
        spec = _names(module).get("__spec__")
        if isinstance(parent, ModuleType) and getattr(spec, "_initializing", False):
            # The import system does this next: too late for a hook that imports ``a.b``.
            # Not with setattr: a package's own ``__setattr__`` must see it once.
            _names(parent)[name.rpartition(".")[2]] = module
        ready = [(target, module) for target in tuple(_targets[name])]
        if ready:
            _run(ready, [pair for pair in _waiting(ended) if pair not in ready], ended)


def can_watch() -> bool:
    """Start watching imports; False if this interpreter's ``importlib`` is not the known one
    or no monitoring tool id is free."""
    global _tool, _watched
    if _tool is not None:
        return True
    monitoring = getattr(sys, "monitoring", None)  # CPython 3.12 or later
    load = getattr(getattr(importlib, "_bootstrap", None), "_load_unlocked", None)
    basics = getattr(getattr(importlib, "_bootstrap_external", None), "_LoaderBasics", None)
    execute = getattr(basics, "exec_module", None)
    if (
        monitoring is None
        or not isinstance(load, FunctionType)
        or not isinstance(execute, FunctionType)
        or load.__code__.co_varnames[:1] != ("spec",)
        or execute.__code__.co_varnames[:2] != ("self", "module")
    ):
        return False
    for tool in _TOOL_IDS:
        try:
            monitoring.use_tool_id(tool, "novafabric")
        except ValueError:  # taken
            continue
        _tool, _watched = tool, (load.__code__, execute.__code__)
        monitoring.register_callback(tool, monitoring.events.PY_RETURN, _on_return)
        for code in _watched:
            monitoring.set_local_events(tool, code, monitoring.events.PY_RETURN)
        return True
    return False


def register_post_import_hook(
    name: str,
    callback: PostImportCallback,
    *,
    once: bool = True,
    late: Callable[[], None] | None = None,
) -> None:
    """Run ``callback(module)`` when the module ``name`` has been imported.

    If ``name`` is already imported, ``callback`` runs immediately. Otherwise it runs
    after the workload first imports ``name``, or never if it does not. *once* says
    whether a later import of a *new* module object runs it again. *late* is called when
    the callback succeeded only some time after the load: what used ``name`` meanwhile
    did so without it.
    """
    if not can_watch():
        _log.warning("capture: imports cannot be watched on this Python; %s is not followed", name)
    target = _Target(name, callback, once, late)
    _targets.setdefault(name, []).append(target)
    # Listed first, then looked for: another thread's import cannot fall between the two.
    module = loaded_module(name)
    if module is not None:
        _run([(target, module)], [])


def _reset_for_testing() -> None:
    """Forget every callback and stop watching (test isolation)."""
    global _tool, _watched
    _targets.clear()
    if _tool is not None:
        for code in _watched:
            sys.monitoring.set_local_events(_tool, code, 0)
        sys.monitoring.register_callback(_tool, sys.monitoring.events.PY_RETURN, None)
        sys.monitoring.free_tool_id(_tool)
    _tool, _watched = None, ()
