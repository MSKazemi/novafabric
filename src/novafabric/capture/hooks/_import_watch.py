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

Where it watches: the two functions of ``importlib`` that every load goes through,
replaced by :func:`_watch` with a version that calls the original first.

* ``_LoaderBasics.exec_module`` runs the code of every module loaded from a file or a
  zip archive, whoever found it: another finder, a ``LazyLoader`` at first use, or a
  program that calls ``spec.loader.exec_module`` itself.
* ``_load_unlocked`` loads every module the import system finds, also a namespace
  package and one from a loader with its own ``exec_module`` or only ``load_module``.

A finder on ``sys.meta_path`` sees less: one in front of it answers first, a workload
may replace the list, and wrapping the loader it returns breaks the unusual ones.
Both names are private to ``importlib`` (the same in Python 3.12 to 3.14), so
:func:`can_watch` says whether they are there; if not, the caller must import the SDKs
at startup instead. Stdlib only (ADR-0024).

Each load takes two more stack frames, so the longest possible chain of nested imports
is shorter: 124 modules instead of 165 at the default recursion limit (measured, 3.12).

Safety invariants (never violated):

* **Never block the workload.** A callback that raises is swallowed — a broken
  hook must not break the workload's own import of its SDK. What the original raises
  is raised unchanged; the added frames carry importlib's file name, so the interpreter
  leaves them out of a traceback and of a warning's ``stacklevel`` as it does its own.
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

import functools
import importlib
import logging
import os
import sys
import threading
import weakref
from types import FunctionType, ModuleType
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
        self._done: weakref.WeakSet[ModuleType] = weakref.WeakSet()
        #: How many names a module had when the callback last failed on it.
        self._failed: weakref.WeakKeyDictionary[ModuleType, int] = weakref.WeakKeyDictionary()
        #: Who runs the callback now, by process: a forked child inherits no claim.
        self._running: dict[int, object] = {}

    def waits_for(self, module: ModuleType) -> bool:
        return module not in self._done and self._failed.get(module) != len(_names(module))

    def run(self, module: ModuleType) -> bool:
        """Run the callback; True if it is done.

        A callback imports modules itself. What that loads waits until it has returned:
        the hook of ``urllib.request`` cannot be made while its own module is importing it.
        """
        nested: list[tuple[_Target, ModuleType]] | None = getattr(_thread, "nested", None)
        if nested is not None:
            nested.append((self, module))
            return False
        claim, pid = object(), os.getpid()
        if self._running.setdefault(pid, claim) is not claim:
            return False
        nested = _thread.nested = []
        try:
            done = _fail_open(self._callback, module) is not False
            if done:
                self._done.add(module)
                if self.once and self in _targets.get(self.name, ()):
                    _targets[self.name].remove(self)
            else:
                self._failed[module] = len(_names(module))
        finally:
            _thread.nested = None
            self._running.pop(pid, None)
        for target, loaded in nested:
            if target.waits_for(loaded):
                target.run(loaded)
        return done


_targets: dict[str, list[_Target]] = {}
#: Targets whose code is running now, once per load: they are not ready to be patched.
_loading: list[str] = []
#: ``nested``: what was loaded while a callback runs on this thread, None if none does.
_thread = threading.local()
#: What :func:`_watch` replaced: owner, attribute, original, replacement.
_watched: list[tuple[Any, str, Any, Any]] = []


def _names(module: ModuleType) -> dict[str, Any]:
    """The module's namespace, without triggering a lazy module's load."""
    names: dict[str, Any] = object.__getattribute__(module, "__dict__")
    return names


def _fail_open(callback: PostImportCallback, module: ModuleType) -> bool | None:
    try:
        return callback(module)
    except Exception:  # noqa: BLE001 — never block the workload's import
        return False


def loaded_module(name: str) -> ModuleType | None:
    """*name* from ``sys.modules`` if it is a module that has finished loading.

    Not a stand-in a test put there (it has no spec), nor a lazy module still unused.
    """
    module = sys.modules.get(name)
    if not isinstance(module, ModuleType) or type(module).__name__ == "_LazyModule":
        return None
    spec = _names(module).get("__spec__")
    if spec is None or name in _loading or getattr(spec, "_initializing", False):
        return None
    return module


def _after_exec(name: str) -> None:
    """The code of target *name* has run: run its callbacks, before anyone can use it."""
    module = sys.modules.get(name)
    if isinstance(module, ModuleType):
        parent, _, child = name.rpartition(".")
        spec = _names(module).get("__spec__")
        if parent in sys.modules and getattr(spec, "_initializing", False):
            # The import system does this next: too late for a hook that imports ``a.b``.
            setattr(sys.modules[parent], child, module)
        for target in tuple(_targets.get(name, ())):
            target.run(module)


def _after_load(name: str) -> None:
    """Target *name* was imported: run the callbacks that :func:`_after_exec` did not."""
    module = sys.modules.get(name)
    if isinstance(module, ModuleType) and type(module).__name__ != "_LazyModule":
        for target in tuple(_targets.get(name, ())):
            if target.waits_for(module):
                target.run(module)


def _sweep() -> None:
    """Run the callback of every target that is loaded and still waits."""
    for name, waiting in tuple(_targets.items()):
        if name not in sys.modules or not waiting:
            continue
        module = loaded_module(name)
        if module is not None:
            for target in tuple(waiting):
                if target.waits_for(module) and target.run(module) and target.late is not None:
                    target.late()


def _seen(step: Callable[..., None], *args: Any) -> None:
    try:
        step(*args)
    except Exception:  # noqa: BLE001 — never block the workload's import
        pass


def _watch(owner: Any, attribute: str, make: Callable[[Any], Any]) -> None:
    original = getattr(owner, attribute)
    replacement: Any = functools.wraps(original)(make(original))
    replacement.__code__ = replacement.__code__.replace(
        co_filename=original.__code__.co_filename
    )
    setattr(owner, attribute, replacement)
    _watched.append((owner, attribute, original, replacement))


def _watching_exec(original: Any) -> Any:
    def exec_module(self: Any, module: Any) -> None:
        name = module.__name__
        if name not in _targets:
            original(self, module)
            return
        _loading.append(name)
        try:
            original(self, module)
            _seen(_after_exec, name)
        finally:
            _loading.remove(name)

    return exec_module


def _watching_load(original: Any) -> Any:
    def _load_unlocked(spec: Any) -> Any:
        name = spec.name
        if name not in _targets:
            module = original(spec)
            _seen(_sweep)
            return module
        _loading.append(name)
        try:
            module = original(spec)
            _seen(_after_load, name)
            return module
        finally:
            _loading.remove(name)

    return _load_unlocked


def can_watch() -> bool:
    """Start watching imports; False if this interpreter's ``importlib`` is not the known one."""
    if _watched:
        return True
    bootstrap = getattr(importlib, "_bootstrap", None)
    basics = getattr(getattr(importlib, "_bootstrap_external", None), "_LoaderBasics", None)
    if not (
        isinstance(getattr(bootstrap, "_load_unlocked", None), FunctionType)
        and isinstance(getattr(basics, "exec_module", None), FunctionType)
    ):
        return False
    _watch(basics, "exec_module", _watching_exec)
    _watch(bootstrap, "_load_unlocked", _watching_load)
    return True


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
        target.run(module)


def _reset_for_testing() -> None:
    """Forget every callback and stop watching, unless someone replaced us (test isolation)."""
    _targets.clear()
    for owner, attribute, original, replacement in _watched:
        if getattr(owner, attribute) is replacement:
            setattr(owner, attribute, original)
    _watched.clear()
