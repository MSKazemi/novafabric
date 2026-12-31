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
import operator
from collections.abc import Callable, Iterable
from pathlib import Path
from types import MethodType
from typing import Any

from novafabric.adapters._capsule import begin_capture, leave
from novafabric.adapters._streaming import record_outcome
from novafabric.capture.hooks._lifecycle import guarded

_log = logging.getLogger(__name__)

Bypass = Callable[[tuple[Any, ...], dict[str, Any]], bool]


def set_method(target: Any, name: str, value: Any) -> None:
    """``target.name = value`` (a wrapped method or stream), also on an object that
    refuses the assignment."""
    try:
        setattr(target, name, value)
    except (AttributeError, TypeError, ValueError):  # pydantic: no such field
        object.__setattr__(target, name, value)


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


class _Ref:
    """What a wrapper made by :func:`bind_to` is bound to, in place of the object itself.

    Deep-copying a bound method deep-copies what it is bound to. Bound to the object, that
    copies it a second time when its ``__deepcopy__`` has not put the clone in ``memo``,
    and the wrapper ends up on a half-built third object. A ``_Ref`` never copies: it takes
    the clone from ``memo`` when it is there and keeps the source otherwise.
    """

    __slots__ = ("target",)
    #: Recognised by this attribute, not by class: a reloaded module has another ``_Ref``.
    _novafabric_ref = True

    def __init__(self, target: Any) -> None:
        self.target = target

    def __deepcopy__(self, memo: dict[int, Any]) -> _Ref:
        clone = memo.get(id(self.target))
        return self if clone is None else _Ref(clone)

    def __reduce__(self) -> tuple[Any, ...]:
        return operator.getitem, ((self.target,), 0)  # pickles as the object itself

    def __getattr__(self, name: str) -> Any:
        if name == "target":
            raise AttributeError(name)
        return getattr(self.target, name)

    def __repr__(self) -> str:
        return repr(self.target)


def _bound_to(value: Any) -> Any:
    """The object a method is bound to, looking through a :class:`_Ref`."""
    owner = value.__self__
    return owner.target if getattr(type(owner), "_novafabric_ref", False) else owner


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
        if inspect.ismethod(value) and _bound_to(value) is source:
            rebind = getattr(value.__func__, _REBIND, None)
            if rebind is not None:
                func, make = rebind
                set_method(clone, name, _method_on(clone, func, make))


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
    copy is re-bound by :func:`_rebind_on_copy`. See :class:`_Ref` for what it is bound to.
    """
    if not (inspect.ismethod(original) and _bound_to(original) is target):
        wrapper: Callable[..., Any] = make(original)
        return wrapper
    func: Callable[..., Any] = original.__func__
    layered = getattr(func, _REBIND, None)
    if layered is not None:  # already one of ours: stack the makers on the raw function
        func, inner = layered
        outer = make

        def make(method: Any) -> Any:
            return outer(inner(method))

    _rebind_on_copy(type(target))
    return _method_on(target, func, make)


def _method_on(
    target: Any, func: Callable[..., Any], make: Callable[[Any], Any]
) -> Callable[..., Any]:
    if inspect.iscoroutinefunction(func):

        @functools.wraps(func)
        async def async_method(ref: _Ref, *args: Any, **kwargs: Any) -> Any:
            return await make(MethodType(func, ref.target))(*args, **kwargs)

        bound: Callable[..., Any] = async_method
    else:

        @functools.wraps(func)
        def method(ref: _Ref, *args: Any, **kwargs: Any) -> Any:
            return make(MethodType(func, ref.target))(*args, **kwargs)

        bound = method

    setattr(bound, _REBIND, (func, make))
    return MethodType(bound, _Ref(target))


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
