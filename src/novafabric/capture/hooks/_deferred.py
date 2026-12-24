"""Deferred, import-triggered hook installation.

Used in the ``nova capture`` child, where the hooks are set up at interpreter
startup (via the sitecustomize loader), and by ``--fast-emit``. Patching an SDK
needs it imported: measured (``-X importtime``, this repo) ~700 ms for ``openai``
and ~340 ms for ``mcp``, which every captured run used to pay at startup even if
the workload never called those SDKs. That is "startup cost #2" in the
warm-capture-daemon design (slice A removed cost #1, the orchestrator cold-start;
this module removes cost #2).

The fix is a **post-import hook**: instead of importing the SDK to patch it, we
register a one-shot callback on ``sys.meta_path`` that fires *the moment the
workload itself imports the SDK* — and never fires (so the SDK is never
imported) if the workload doesn't use it. When it does fire, the SDK import is
the workload's own, which it would have paid anyway; patching adds ~nothing.

This is the ``sys.meta_path``-based deferred install flagged as future work in
:func:`novafabric.capture.hooks._is_sdk_available`. Stdlib only (ADR-0024).

Safety invariants (never violated):

* **Never block the workload.** A callback that raises is swallowed — a broken
  hook must not break the workload's own import of its SDK.
* **Once per module.** A callback runs when the module has executed, not when its
  spec is found: a probe such as ``importlib.util.find_spec`` imports nothing. By
  default it runs for the first import only. With ``once=False`` it runs again for
  a *new* module object (the workload removed the SDK from ``sys.modules`` and
  imported it again, as ``mock.patch.dict(sys.modules)`` does), never for a reload.
* **Loaded past the finder.** With ``once=False``, a target that is in
  ``sys.modules`` without having come through here (a namespace package has nothing
  to execute; another finder answered first; a thread was already importing it) is
  noticed at the next import of any module, and its callback runs after that one.
* **Leaves no trace.** The module's ``__loader__`` and ``__spec__.loader`` are the
  real ones by the time its code runs.
* **Already-imported is honored.** If the target is already in ``sys.modules``
  when registered (rare at sitecustomize time, but possible), the callback
  fires immediately so no import is missed.
* **No recursion.** A finder asks the others for the spec, so it must not answer
  again while it is asking: two finders that delegate would otherwise call each
  other until ``RecursionError``. A second one appears when this module is
  imported anew (evicted from ``sys.modules``, or reloaded) while the finder of
  the first copy is still on ``sys.meta_path``.
"""
from __future__ import annotations

import functools
import sys
import threading
import weakref
from types import ModuleType
from typing import TYPE_CHECKING, Callable

if TYPE_CHECKING:
    from importlib.machinery import ModuleSpec

PostImportCallback = Callable[["ModuleType"], None]


class _PostImportLoader:
    """Wrap a real module loader and run ``callback`` after the module executes.

    Delegates every loader responsibility to the wrapped real loader; the only
    added behavior is the post-``exec_module`` callback. The callback is
    fail-open: an exception in it never propagates into the workload's import.
    """

    def __init__(self, real_loader: object, callback: PostImportCallback) -> None:
        self._real = real_loader
        self._callback = callback

    def create_module(self, spec: "ModuleSpec") -> "ModuleType | None":
        create = getattr(self._real, "create_module", None)
        if create is not None:
            return create(spec)  # type: ignore[no-any-return]
        return None

    def exec_module(self, module: "ModuleType") -> None:
        self._step_aside(module)
        self._real.exec_module(module)  # type: ignore[attr-defined]
        try:
            self._callback(module)
        except Exception:
            # Fail-open: a hook-install failure must never break the workload's
            # own import of its SDK. The default eager path is equally defensive.
            pass

    def _step_aside(self, module: "ModuleType") -> None:
        """Give *module* its real loader back: some code asks for its type."""
        try:
            # Not getattr: on a module of importlib.util.LazyLoader that would load it.
            names = object.__getattribute__(module, "__dict__")
            if names.get("__loader__") is self:
                names["__loader__"] = self._real
            spec = names.get("__spec__")
            if getattr(spec, "loader", None) is self:
                spec.loader = self._real
        except Exception:  # noqa: BLE001 -- cosmetic: never fail the import for it
            pass

    def __getattr__(self, item: str) -> object:
        # Forward any other loader protocol method (get_filename, is_package,
        # get_source, …) to the wrapped real loader for full compatibility.
        return getattr(self._real, item)


class _Target:
    """What to call for one module name, and the module objects it was called for."""

    def __init__(self, callback: PostImportCallback, once: bool) -> None:
        self.callback = callback
        self.once = once
        self._seen: weakref.WeakKeyDictionary[ModuleType, object] = weakref.WeakKeyDictionary()

    def claim(self, module: "ModuleType") -> bool:
        """True for the first caller with this module object, whatever the thread."""
        mine = object()
        try:
            return self._seen.setdefault(module, mine) is mine
        except TypeError:  # not a real module (a test double): nothing to remember it by
            return True

    def missed(self, module: object) -> bool:
        """Whether *module*, found in ``sys.modules``, was loaded without a call here."""
        # The exact type: a LazyLoader module is not loaded yet, and a stand-in that a
        # test put there is no SDK.
        if type(module) is not ModuleType or module in self._seen:
            return False
        spec = module.__spec__
        return spec is not None and not getattr(spec, "_initializing", False)


class _PostImportFinder:
    """A ``sys.meta_path`` finder that runs callbacks on import.

    It never *loads* anything itself: for a registered target it asks the other
    finders for the real spec, then wraps that spec's loader so the callback
    runs immediately after the module's own code executes.
    """

    def __init__(self) -> None:
        self._targets: dict[str, _Target] = {}
        # Per thread: another thread's lookup must still be answered.
        self._looking_up = threading.local()

    def register(self, name: str, callback: PostImportCallback, *, once: bool = True) -> None:
        self._targets[name] = _Target(callback, once)

    def find_spec(
        self,
        fullname: str,
        path: object = None,
        target: object = None,
    ) -> "ModuleSpec | None":
        if fullname not in self._targets and not self._missed():
            return None
        busy: set[str] = self._looking_up.__dict__.setdefault("names", set())
        if fullname in busy:
            return None
        busy.add(fullname)
        try:
            return self._wrapped_spec(fullname, path, target)
        finally:
            busy.discard(fullname)

    def _wrapped_spec(
        self,
        fullname: str,
        path: object,
        target: object,
    ) -> "ModuleSpec | None":
        for finder in sys.meta_path:
            if finder is self:
                continue
            find = getattr(finder, "find_spec", None)
            if find is None:
                continue
            spec: "ModuleSpec | None" = find(fullname, path, target)
            if spec is not None and spec.loader is not None:
                fire = functools.partial(self._executed, fullname)
                spec.loader = _PostImportLoader(spec.loader, fire)  # type: ignore[assignment]
                return spec
        return None

    def _missed(self) -> list[tuple[str, "ModuleType"]]:
        """Targets that are loaded and were never announced. Runs on every import."""
        return [
            (name, module)
            # A copy: another thread may be registering.
            for name, target in list(self._targets.items())
            if not target.once
            and (module := sys.modules.get(name)) is not None
            and target.missed(module)
        ]

    def _executed(self, fullname: str, module: "ModuleType") -> None:
        # After the module that was being imported, never while its spec is looked up:
        # a callback imports, and could load that very module a second time.
        for name, loaded in [(fullname, module), *self._missed()]:
            try:
                self._fire(name, loaded)
            except Exception:  # noqa: BLE001 -- see _PostImportLoader; the others still run
                pass

    def _fire(self, fullname: str, module: "ModuleType") -> None:
        target = self._targets.get(fullname)
        if target is None:
            return
        if target.once:
            # Popped before the call, so the callback (which may import the SDK's
            # submodules, or the SDK again) cannot fire a second time.
            target = self._targets.pop(fullname, None)
            if target is None:
                return
        elif not target.claim(module):
            return
        target.callback(module)


_finder: _PostImportFinder | None = None


def register_post_import_hook(
    name: str, callback: PostImportCallback, *, once: bool = True
) -> None:
    """Run ``callback(module)`` when ``name`` is imported.

    If ``name`` is already imported, ``callback`` fires immediately. Otherwise a
    single shared finder is installed at the front of ``sys.meta_path`` and the
    callback fires on the workload's own import of ``name``: the first one, or with
    ``once=False`` each one that makes a new module object. The target is never
    imported by this function — that is the whole point.
    """
    global _finder
    if _finder is None:
        _finder = _PostImportFinder()
        sys.meta_path.insert(0, _finder)
    # Registered before looking: an import on another thread is then seen by one or
    # the other, and _fire() lets only one of them through.
    _finder.register(name, callback, once=once)
    existing = sys.modules.get(name)
    if existing is not None:
        try:
            _finder._fire(name, existing)
        except Exception:
            pass


def _reset_for_testing() -> None:
    """Remove the shared finder from ``sys.meta_path`` and clear callbacks.

    Test-only: keeps meta_path clean between tests. Not part of the public API.
    """
    global _finder
    if _finder is not None:
        try:
            sys.meta_path.remove(_finder)
        except ValueError:
            pass
        _finder = None
