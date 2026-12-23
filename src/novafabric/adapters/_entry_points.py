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

import contextlib
import contextvars
import copy
import copyreg
import functools
import inspect
from collections.abc import Callable, Iterable
from pathlib import Path
from types import MethodType
from typing import Any

from novafabric.adapters._capsule import begin_capture, leave
from novafabric.adapters._streaming import record_outcome
from novafabric.capture.hooks._lifecycle import guarded

Bypass = Callable[[tuple[Any, ...], dict[str, Any]], bool]


def set_method(target: Any, name: str, fn: Callable[..., Any]) -> None:
    """``target.name = fn``, also on an object that refuses non-field attributes."""
    try:
        setattr(target, name, fn)
    except (AttributeError, TypeError, ValueError):  # pydantic: no such field
        object.__setattr__(target, name, fn)


#: On a method :func:`bind_to` made: ``(function, make)``, what a copy needs to re-bind it.
_REBIND = "_novafabric_rebind"
#: On a class whose ``__copy__`` re-binds those methods.
_COPY_HOOKED = "_novafabric_copy_hooked"


def _shallow_copy(obj: Any) -> Any:
    """What ``copy.copy`` does for a class that defines no ``__copy__``."""
    reductor = copyreg.dispatch_table.get(type(obj))
    reduced = reductor(obj) if reductor is not None else obj.__reduce_ex__(4)
    if isinstance(reduced, str):
        return obj
    return copy._reconstruct(obj, None, *reduced)  # type: ignore[attr-defined]


def _rebind_on_copy(cls: type) -> None:
    """Make a shallow copy of a *cls* instance run itself rather than its source.

    A shallow copy takes the instance ``__dict__`` as it is, wrappers bound to the source
    included, and ``copy.copy`` (and pydantic ``model_copy``) looks for ``__copy__`` on the
    class only. Instances without a wrapper are copied exactly as before.
    """
    if _COPY_HOOKED in cls.__dict__:
        return
    inherited: Callable[[Any], Any] = getattr(cls, "__copy__", None) or _shallow_copy

    def __copy__(self: Any) -> Any:
        clone = inherited(self)
        if clone is self:
            return clone
        for name, value in list(getattr(clone, "__dict__", {}).items()):
            if inspect.ismethod(value) and value.__self__ is self:
                rebind = getattr(value.__func__, _REBIND, None)
                if rebind is not None:
                    func, make = rebind
                    set_method(clone, name, bind_to(clone, MethodType(func, clone), make))
        return clone

    with contextlib.suppress(AttributeError, TypeError):  # an immutable (C) type
        cls.__copy__ = __copy__  # type: ignore[attr-defined]
        setattr(cls, _COPY_HOOKED, True)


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
