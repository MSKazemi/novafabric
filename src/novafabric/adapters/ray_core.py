"""Opt-in capture of Ray Core tasks and actor methods (experimental).

One Run Capsule per **observed execution** of a decorated function, written on the node that ran
it. Put the decorator under ``ray.remote``::

    @ray.remote
    @capture_task("embed")
    def embed(text): ...

    ray.get(embed.remote("x", nova_context=new_invocation()))

Nothing is patched: not ``ray.remote``, not the scheduler. Ray is never imported at module import
and is not a NovaFabric dependency.

Identity. ``logical_id`` names the operation and travels in :class:`RayInvocation`, an explicit
argument, so a retry of the same call carries the same value. The capsule's ``run_id`` names one
execution attempt. Ray's task id is recorded as an observation and is never used as either.
Context is never put in the process environment, so a long-lived actor holds no stale value.

What is **not** observed: Ray's own attempt number, executions that never reached the function,
and the end of an execution whose worker process died (that leaves a capsule directory without a
``capsule.yaml``). Function arguments and return values are not recorded by this adapter; model
calls made inside the function are recorded by the wire hooks as in any other capture.
"""
from __future__ import annotations

import contextvars
import functools
import importlib
import inspect
import logging
import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from novafabric.adapters._capsule import (
    AdapterCapture,
    UncapturedRun,
    begin_capture,
    leave,
    resolve_data_dir,
)
from novafabric.adapters._streaming import record_outcome
from novafabric.capture._ulid import new_ulid
from novafabric.capture.hooks import ConcurrentCaptureRefused
from novafabric.capture.hooks._fail_open import note_capture_failure
from novafabric.capture.hooks._lifecycle import guarded
from novafabric.replay._errors import ReplayDivergenceError

logger = logging.getLogger(__name__)

#: The keyword argument that carries :class:`RayInvocation`; removed before the call.
CONTEXT_KWARG = "nova_context"
EXTENSION_KEY = "io.novafabric.ray"

_ULID = re.compile(r"[0-9A-HJKMNP-TV-Z]{26}")
_F = TypeVar("_F", bound=Callable[..., Any])

#: The run id of the captured execution on this thread or asyncio task.
_CURRENT: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "novafabric_ray_run_id", default=None
)


@dataclass(frozen=True)
class RayInvocation:
    """What one call carries to the worker: two identifiers, nothing else."""

    logical_id: str
    parent_run_id: str | None = None

    def __post_init__(self) -> None:
        for name in ("logical_id", "parent_run_id"):
            value = getattr(self, name)
            if value is None and name == "parent_run_id":
                continue
            if not isinstance(value, str) or _ULID.fullmatch(value) is None:
                raise ValueError(f"{name} must be a ULID")


def new_invocation(parent_run_id: str | None = None) -> RayInvocation:
    """A new logical operation, optionally under the capsule *parent_run_id*."""
    return RayInvocation(logical_id=new_ulid(), parent_run_id=parent_run_id)


def child_invocation() -> RayInvocation:
    """A new logical operation under the captured execution that is running now.

    Outside a captured execution it has no parent. Pass the result to a nested
    ``.remote(..., nova_context=...)`` call.
    """
    return new_invocation(parent_run_id=_CURRENT.get())


@dataclass(frozen=True)
class _Spec:
    name: str
    data_dir: Path | None


def capture_task(name: str | None = None, *, data_dir: Path | None = None) -> Callable[[_F], _F]:
    """Decorate a Ray task function or actor method so each execution writes a capsule.

    Adds the keyword argument ``nova_context``. Generators are refused: their work happens after
    the call returns, which this adapter does not follow.
    """

    def decorate(func: _F) -> _F:
        if inspect.isgeneratorfunction(func) or inspect.isasyncgenfunction(func):
            raise TypeError("capture_task does not support generator tasks")
        signature = _with_context_parameter(inspect.signature(func))
        spec = _Spec(name or func.__qualname__, data_dir)

        # The wrappers use only module-level functions, so Ray can pickle them by value.
        if inspect.iscoroutinefunction(func):

            @functools.wraps(func)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                cap, token = _begin(spec, kwargs.pop(CONTEXT_KWARG, None))
                try:
                    return await guarded(func(*args, **kwargs))
                except BaseException as exc:
                    record_outcome(cap, exc)
                    raise
                finally:
                    _end(cap, token)

            return _with_signature(async_wrapper, signature)  # type: ignore[return-value]

        @functools.wraps(func)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            cap, token = _begin(spec, kwargs.pop(CONTEXT_KWARG, None))
            try:
                return func(*args, **kwargs)
            except BaseException as exc:
                record_outcome(cap, exc)
                raise
            finally:
                _end(cap, token)

        return _with_signature(sync_wrapper, signature)  # type: ignore[return-value]

    return decorate


def _with_signature(
    wrapper: Callable[..., Any], signature: inspect.Signature
) -> Callable[..., Any]:
    """*wrapper* with *signature*, and as the last link of the ``__wrapped__`` chain.

    For an actor method, Ray (checked: 2.61.0, ``_ActorClassMethodMetadata.create``) follows
    ``inspect.unwrap`` to its end and reads there the signature that ``.remote()`` is checked
    against, and the options ``ray.method`` set. With ``functools.wraps``'s ``__wrapped__`` left
    in place, that end is the undecorated function, which has neither ``nova_context`` nor an
    option set above this decorator. The other metadata of ``functools.wraps`` stays.
    """
    wrapper.__signature__ = signature  # type: ignore[attr-defined]
    del wrapper.__wrapped__  # type: ignore[attr-defined]
    return wrapper


def _with_context_parameter(signature: inspect.Signature) -> inspect.Signature:
    """*signature* plus a keyword-only ``nova_context``; Ray checks ``.remote()`` against it."""
    parameters = list(signature.parameters.values())
    if CONTEXT_KWARG in signature.parameters:
        raise ValueError(f"the function already has a parameter named {CONTEXT_KWARG!r}")
    added = inspect.Parameter(CONTEXT_KWARG, inspect.Parameter.KEYWORD_ONLY, default=None)
    at = len(parameters)
    if parameters and parameters[-1].kind is inspect.Parameter.VAR_KEYWORD:
        at -= 1
    parameters.insert(at, added)
    return signature.replace(parameters=parameters)


def _begin(spec: _Spec, context: object) -> tuple[Any, contextvars.Token[str | None]]:
    invocation, source = _resolve_invocation(context)
    try:
        # Recorded at once, so that a worker killed in the call still says which call it was.
        identity = {"logical_id": invocation.logical_id}
        if invocation.parent_run_id is not None:
            identity["parent_run_id"] = invocation.parent_run_id
        cap = begin_capture(
            framework="ray", run_name=spec.name, data_dir=spec.data_dir, identity=identity
        )
    except (ConcurrentCaptureRefused, ReplayDivergenceError):
        raise  # both are refusals the user asked for, not capture failures
    except Exception as exc:  # noqa: BLE001 -- e.g. the working directory was removed
        note_capture_failure("adapter-ray", "begin", exc)
        cap = UncapturedRun()
    run_id = None
    if isinstance(cap, AdapterCapture):
        run_id = cap.run_id
        cap.tags["run_name"] = spec.name
        # A Ray worker's command line cannot re-run the task, so offer replay nothing to run.
        cap.invocation = None
        facet: dict[str, Any] = {
            "logical_id": invocation.logical_id,
            "logical_id_source": source,
            "ray": _ray_facts(),
        }
        if invocation.parent_run_id is not None:
            facet["parent_run_id"] = invocation.parent_run_id
            facet["parent_resolution"] = _resolve_parent(spec, invocation.parent_run_id)
        cap.extensions[EXTENSION_KEY] = facet
    return cap, _CURRENT.set(run_id)


def _end(cap: Any, token: contextvars.Token[str | None]) -> None:
    leave(_CURRENT, token)
    cap.finish()


def _resolve_invocation(context: object) -> tuple[RayInvocation, str]:
    if context is not None:
        sent = _received(context)
        if sent is not None:
            return sent, "caller"
        logger.warning("novafabric: ignoring %s: not a valid RayInvocation", CONTEXT_KWARG)
    if _CURRENT.get() is not None:
        return child_invocation(), "nested_local_call"
    # A retry gets a different value here: only a caller-supplied id links attempts.
    return new_invocation(), "generated_in_worker"


def _received(context: object) -> RayInvocation | None:
    """*context* with its identifiers checked again, or None when it is not usable.

    Ray rebuilds the argument in the worker without running ``__post_init__``, so what arrives
    was never checked there, and the parent becomes part of a path.
    """
    try:
        if isinstance(context, RayInvocation):
            return RayInvocation(context.logical_id, context.parent_run_id)
    except Exception as exc:  # noqa: BLE001 -- capture never blocks the task
        logger.debug("novafabric: unusable %s: %s", CONTEXT_KWARG, type(exc).__name__)
    return None


def _resolve_parent(spec: _Spec, parent_run_id: str) -> str:
    """``found_locally`` when the parent capsule directory is in this node's store."""
    try:
        found = (resolve_data_dir(spec.data_dir) / parent_run_id).is_dir()
    except Exception:  # noqa: BLE001 -- an unreadable store only leaves the link open
        return "unresolved"
    return "found_locally" if found else "unresolved"


def _ray_facts() -> dict[str, str]:
    """Ray runtime identifiers, from the public ``get_runtime_context`` getters.

    Fail-open: an identifier that cannot be read is left out, never guessed.
    """
    try:
        ray = importlib.import_module("ray")
        if not ray.is_initialized():
            return {}
        context = ray.get_runtime_context()
    except Exception as exc:  # noqa: BLE001 -- capture never blocks the task
        logger.debug("novafabric: no Ray runtime context: %s", type(exc).__name__)
        return {}
    facts: dict[str, str] = {}
    # Order matters: the task and actor getters apply to worker processes only.
    for key in ("job_id", "node_id", "worker_id", "task_id", "actor_id"):
        try:
            value = getattr(context, f"get_{key}")()
        except Exception as exc:  # noqa: BLE001
            logger.debug("novafabric: Ray %s unavailable: %s", key, type(exc).__name__)
            continue
        if isinstance(value, str) and value:
            facts[key] = value
    return facts
