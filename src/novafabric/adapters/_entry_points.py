"""Capture a framework object's entry points without changing how they are called.

An adapter that patches methods on the user's object (``crew.kickoff``,
``agent.initiate_chat``, ``program.forward``) must keep three things the framework
promises (review eval-adapters-query-19):

* **the signature** — every wrapper is ``(*args, **kwargs)`` and forwards both, so a
  positional argument the framework accepts is still accepted;
* **the object** — a pydantic ``BaseModel`` (``crewai.Crew``) refuses ``obj.name = fn``
  for a non-field, so the wrapper is set with ``object.__setattr__`` when plain
  assignment is refused, and the same instance is returned;
* **sync and async alike** — a coroutine function gets an ``async`` wrapper, so
  ``kickoff_async`` / ``a_initiate_chat`` / ``aforward`` are captured as their sync
  twins are.

Each call becomes one capsule on the shared :class:`~novafabric.adapters._capsule.AdapterCapture`
core, ``metadata.entry_point`` naming the method. A call made while another captured
call of the same adapter is in flight (``kickoff_async`` running ``kickoff`` in a
thread, ``__call__`` delegating to ``forward``) records into the outer capsule.
"""
from __future__ import annotations

import contextvars
import copy
import copyreg
import functools
import inspect
import logging
from collections.abc import Callable, Iterable
from pathlib import Path
from types import MethodType
from typing import Any

from novafabric.adapters._capsule import begin_capture, leave
from novafabric.adapters._streaming import record_outcome
from novafabric.capture.hooks._lifecycle import guarded

_log = logging.getLogger(__name__)

Bypass = Callable[[tuple[Any, ...], dict[str, Any]], bool]


def set_method(target: Any, name: str, fn: Callable[..., Any]) -> None:
    """``target.name = fn``, also on an object that refuses non-field attributes."""
    try:
        setattr(target, name, fn)
    except (AttributeError, TypeError, ValueError):  # pydantic: no such field
        object.__setattr__(target, name, fn)


#: On a method :func:`bind_to` made: ``(function, make)``, what a copy needs to re-bind it.
_REBIND = "_novafabric_rebind"
#: On the ``__copy__`` that re-binds those methods.
_COPY_HOOKED = "_novafabric_copy_hooked"


def _shallow_copy(obj: Any) -> Any:
    """What ``copy.copy`` does for a class that defines no ``__copy__``."""
    reductor = copyreg.dispatch_table.get(type(obj))
    reduced = reductor(obj) if reductor is not None else obj.__reduce_ex__(4)
    if isinstance(reduced, str):
        return obj
    return copy._reconstruct(obj, None, *reduced)  # type: ignore[attr-defined]


def _next_copy(cls: type, obj: Any, own: Any) -> Any:
    """Copy *obj* as it would have been copied had *cls* not been patched.

    Resolved at call time, so a parent's ``__copy__`` is still found where Python would
    find it, one assigned after the patch included.
    """
    if own is not None:
        return own.__get__(obj, type(obj))()
    mro = type(obj).__mro__
    for klass in mro[mro.index(cls) + 1 :]:
        if "__copy__" in klass.__dict__:
            found = klass.__dict__["__copy__"]
            return _shallow_copy(obj) if found is None else found.__get__(obj, type(obj))()
    return _shallow_copy(obj)


def _rebind(source: Any, clone: Any) -> None:
    """Re-bind to *clone* the wrappers it took over from *source*."""
    state = getattr(clone, "__dict__", None)
    if clone is source or state is None or state is getattr(source, "__dict__", None):
        return
    for name, value in list(state.items()):
        if inspect.ismethod(value) and value.__self__ is source:
            rebind = getattr(value.__func__, _REBIND, None)
            if rebind is not None:
                func, make = rebind
                set_method(clone, name, bind_to(clone, MethodType(func, clone), make))


def _rebind_on_copy(cls: type) -> None:
    """Make a shallow copy of a *cls* instance run itself rather than its source.

    A shallow copy takes the instance ``__dict__`` as it is, wrappers bound to the source
    included, and ``copy.copy`` (and pydantic ``model_copy``) looks for ``__copy__`` on the
    class only. Instances without a wrapper are copied exactly as before. A class that
    cannot be patched is left alone: its shallow copies run the source.
    """
    try:
        own = cls.__dict__.get("__copy__")
        if getattr(own, _COPY_HOOKED, False):
            return

        def __copy__(self: Any) -> Any:
            clone = _next_copy(cls, self, own)
            try:
                _rebind(self, clone)
            except Exception:  # noqa: BLE001 - the user's copy never fails because of us
                _log.warning("novafabric: a copy of %s runs its source", cls, exc_info=True)
            return clone

        setattr(__copy__, _COPY_HOOKED, True)
        cls.__copy__ = __copy__  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 - e.g. a C type or a metaclass refusing the attribute
        _log.debug("novafabric: could not patch __copy__ on %s", cls, exc_info=True)


def bind_to(
    target: Any, original: Callable[..., Any], make: Callable[[Any], Any]
) -> Callable[..., Any]:
    """``make(original)``, still a method of *target* when *original* was one.

    A plain closure stored on the instance is copied by reference: ``copy.deepcopy`` of a
    wrapped object (a DSPy optimizer copies the program) would then run the object it was
    copied *from*. A bound method is re-bound to the copy, which stays captured; a shallow
    copy is re-bound by :func:`_rebind_on_copy`.
    """
    if not (inspect.ismethod(original) and original.__self__ is target):
        wrapper: Callable[..., Any] = make(original)
        return wrapper
    func: Callable[..., Any] = original.__func__

    if inspect.iscoroutinefunction(original):

        @functools.wraps(func)
        async def async_method(self: Any, *args: Any, **kwargs: Any) -> Any:
            return await make(MethodType(func, self))(*args, **kwargs)

        bound: Callable[..., Any] = async_method
    else:

        @functools.wraps(func)
        def method(self: Any, *args: Any, **kwargs: Any) -> Any:
            return make(MethodType(func, self))(*args, **kwargs)

        bound = method

    setattr(bound, _REBIND, (func, make))
    _rebind_on_copy(type(target))
    return MethodType(bound, target)


def wrap_entry_points(
    target: Any,
    names: Iterable[str],
    *,
    framework: str,
    run_name: str,
    data_dir: Path | None,
    in_flight: contextvars.ContextVar[bool],
    bypass: Bypass | None = None,
) -> list[str]:
    """Wrap each method in *names* that *target* has; return the names wrapped.

    A call for which *bypass* is true runs uncaptured: it only hands back a lazy
    stream that later runs a wrapped method, which is where the capsule belongs.
    """
    wrapped: list[str] = []
    for name in names:
        original = getattr(target, name, None)
        if not callable(original):
            continue
        make = functools.partial(
            _wrapper,
            entry_point=name,
            framework=framework,
            run_name=run_name,
            data_dir=data_dir,
            in_flight=in_flight,
            bypass=bypass,
        )
        set_method(target, name, bind_to(target, original, make))
        wrapped.append(name)
    return wrapped


def _wrapper(
    original: Callable[..., Any],
    entry_point: str,
    framework: str,
    run_name: str,
    data_dir: Path | None,
    in_flight: contextvars.ContextVar[bool],
    bypass: Bypass | None,
) -> Callable[..., Any]:
    def _passes_through(args: tuple[Any, ...], kwargs: dict[str, Any]) -> bool:
        return in_flight.get() or (bypass is not None and bypass(args, kwargs))

    def _begin() -> Any:
        cap = begin_capture(framework=framework, run_name=run_name, data_dir=data_dir)
        cap.tags["entry_point"] = entry_point
        return cap

    if inspect.iscoroutinefunction(original):

        @functools.wraps(original)
        async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
            if _passes_through(args, kwargs):
                return await original(*args, **kwargs)
            cap = _begin()
            token = in_flight.set(True)
            try:
                return await guarded(original(*args, **kwargs))
            except BaseException as exc:
                record_outcome(cap, exc)
                raise
            finally:
                leave(in_flight, token)
                cap.finish()

        return async_wrapper

    @functools.wraps(original)
    def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
        if _passes_through(args, kwargs):
            return original(*args, **kwargs)
        cap = _begin()
        token = in_flight.set(True)
        try:
            return original(*args, **kwargs)
        except BaseException as exc:
            record_outcome(cap, exc)
            raise
        finally:
            leave(in_flight, token)
            cap.finish()

    return sync_wrapper
