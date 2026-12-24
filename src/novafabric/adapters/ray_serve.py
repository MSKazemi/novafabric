"""Opt-in, metadata-only receipts for Ray Serve requests (experimental).

One Run Capsule per **handled request** of a decorated deployment method, written on the
replica's node by a background thread::

    @serve.deployment
    class Chat:
        @capture_request("chat")
        async def __call__(self, request): ...

Ray is never imported here and is not a NovaFabric dependency.

A streamed answer (a generator handler, or a response with a ``body_iterator`` such as
Starlette's ``StreamingResponse``) gets its receipt when the stream ends, is cancelled or fails.

**Metadata only.** Arguments, return values, stream chunks, headers and exception messages are not
read into the receipt, and no wire hooks are installed, so model calls made inside the request are
not recorded (``metadata.wire_capture`` is ``skipped-concurrent``).

**Never in the way.** The request path reads the replica context and puts one small record on a
bounded queue; when the queue is full the receipt is dropped and counted, and a capture failure
never replaces the handler's result or exception.

A fact that cannot be read is recorded as ``unknown``. Ray Serve has no public getter for the
request id (checked against Ray 2.61.0), so ``request_id`` is ``unknown`` unless the deployment
passes ``request_id=``, a function that picks it out of the handler's own arguments.
"""
from __future__ import annotations

import asyncio
import atexit
import functools
import inspect
import logging
import queue
import re
import sys
import threading
import time
import weakref
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from novafabric.adapters._capsule import AdapterCapture, _now, resolve_data_dir
from novafabric.adapters._streaming import ABANDONED, CANCELLED
from novafabric.capture._locks import CaptureLock, defer, drain_deferred
from novafabric.capture._ulid import new_span_id, new_ulid
from novafabric.capture.hooks._fail_open import note_capture_failure
from novafabric.capture.hooks._lifecycle import guarded
from novafabric.capture.teardown import open_capsule_writer

logger = logging.getLogger(__name__)

EXTENSION_KEY = "io.novafabric.ray_serve"
UNKNOWN = "unknown"
#: ``outcome_scope``: what the status of a receipt speaks about.
HANDLER_RETURN = "handler_return"
STREAM_END = "stream_end"
#: Receipts waiting to be written, per process. Beyond it they are dropped, not waited for.
MAX_PENDING = 64
_MAX_VALUE = 256
#: A caller can put any text in ``X-Request-ID``: only an identifier is kept, never a cut one,
#: because two long ids that share a prefix would become the same id.
_REQUEST_ID = re.compile(r"[A-Za-z0-9._:\-]{1,128}")
_HOOK = "adapter-ray_serve"
_F = TypeVar("_F", bound=Callable[..., Any])
_T = TypeVar("_T")


@dataclass
class _Receipt:
    """What leaves the request path: strings only, so no payload is kept alive by the queue."""

    name: str
    data_dir: Path | None
    facet: dict[str, str]
    created_at: str
    t0: float
    finished_at: str = ""
    duration_ms: int = 0
    error_type: str | None = None
    partial_reason: str | None = None
    submitted: bool = False


_PENDING: queue.Queue[_Receipt] = queue.Queue(maxsize=MAX_PENDING)
_START = CaptureLock()
_worker: threading.Thread | None = None


def capture_request(
    name: str | None = None,
    *,
    data_dir: Path | None = None,
    request_id: Callable[..., str | None] | None = None,
) -> Callable[[_F], _F]:
    """Decorate a Ray Serve deployment method so each request writes a metadata receipt.

    The outcome is that of the handler's return, or of the end of the stream when the handler
    is a generator or returns a streaming response (``outcome_scope`` says which).

    *request_id* is a plain function called with the handler's own arguments (``self`` included)
    before the handler runs; it returns the Ray Serve request id. For an HTTP deployment that is
    the ``X-Request-ID`` header, which Ray Serve documents as the way to set the id:
    https://docs.ray.io/en/latest/serve/monitoring.html#set-request-id
    The client can choose the value, so it is a correlation hint, not an identity.
    """

    def decorate(func: _F) -> _F:
        label = name or func.__qualname__

        # Ray Serve looks at the kind of function, so each kind keeps its own wrapper.
        if inspect.isasyncgenfunction(func):

            @functools.wraps(func)
            async def asyncgen_wrapper(*args: Any, **kwargs: Any) -> Any:
                receipt = _begin(label, data_dir, request_id, args, kwargs)
                stream = func(*args, **kwargs)
                try:
                    step = stream.__anext__()
                    # Not "async for": Ray Serve throws a cancellation in at the yield, and the
                    # handler has to get it there.
                    while True:
                        try:
                            item = await step
                        except StopAsyncIteration:
                            break
                        try:
                            sent = yield item
                        except GeneratorExit:
                            await stream.aclose()
                            raise
                        except BaseException as exc:  # noqa: BLE001 -- the handler decides
                            _record(receipt, exc)
                            step = stream.athrow(exc)
                        else:
                            step = stream.asend(sent)
                except BaseException as exc:
                    _submit(receipt, exc, STREAM_END)
                    raise
                _submit(receipt, None, STREAM_END)

            return asyncgen_wrapper  # type: ignore[return-value]

        if inspect.isgeneratorfunction(func):

            @functools.wraps(func)
            def gen_wrapper(*args: Any, **kwargs: Any) -> Any:
                receipt = _begin(label, data_dir, request_id, args, kwargs)
                try:
                    value = yield from func(*args, **kwargs)
                except BaseException as exc:
                    _submit(receipt, exc, STREAM_END)
                    raise
                _submit(receipt, None, STREAM_END)
                return value

            return gen_wrapper  # type: ignore[return-value]

        if inspect.iscoroutinefunction(func):

            @functools.wraps(func)
            async def async_wrapper(*args: Any, **kwargs: Any) -> Any:
                receipt = _begin(label, data_dir, request_id, args, kwargs)
                try:
                    result = await guarded(func(*args, **kwargs))
                except BaseException as exc:
                    _submit(receipt, exc)
                    raise
                return _returned(result, receipt)

            return async_wrapper  # type: ignore[return-value]

        @functools.wraps(func)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            receipt = _begin(label, data_dir, request_id, args, kwargs)
            try:
                result = func(*args, **kwargs)
            except BaseException as exc:
                _submit(receipt, exc)
                raise
            return _returned(result, receipt)

        return sync_wrapper  # type: ignore[return-value]

    return decorate


def flush(timeout: float = 10.0) -> bool:
    """Wait until queued receipts are written; ``False`` when *timeout* passed first."""
    deadline = time.monotonic() + timeout
    handed_on = drain_deferred(timeout)
    with _PENDING.all_tasks_done:
        return handed_on and _PENDING.all_tasks_done.wait_for(
            lambda: not _PENDING.unfinished_tasks, max(0.0, deadline - time.monotonic())
        )


def _begin(
    name: str,
    data_dir: Path | None,
    request_id: Callable[..., str | None] | None,
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
) -> _Receipt | None:
    try:
        # Before the caller's function runs, so its time counts as part of the request.
        created_at, t0 = _now(), time.monotonic()
        facts = _serve_facts()
        if request_id is not None:
            facts["request_id"] = _read_request_id(request_id, args, kwargs)
        return _Receipt(name, data_dir, facts, created_at, t0)
    except Exception as exc:  # noqa: BLE001 -- capture never fails the request
        note_capture_failure(_HOOK, "begin", exc)
        return None


def _read_request_id(
    getter: Callable[..., str | None], args: tuple[Any, ...], kwargs: dict[str, Any]
) -> str:
    try:
        value = getter(*args, **kwargs)
    except Exception as exc:  # noqa: BLE001 -- the type only: a message can quote the request
        logger.debug("novafabric: request_id function failed: %s", type(exc).__name__)
        return UNKNOWN
    if isinstance(value, str) and _REQUEST_ID.fullmatch(value):
        return value
    return UNKNOWN


def _record(receipt: _Receipt | None, exc: BaseException) -> None:
    """How the handler ended: the exception's type and nothing else (no message, no traceback)."""
    if receipt is None:
        return
    if isinstance(exc, asyncio.CancelledError):
        receipt.partial_reason = CANCELLED
    elif isinstance(exc, Exception):
        receipt.error_type = type(exc).__name__
    else:  # KeyboardInterrupt, SystemExit: stopped, not failed
        receipt.partial_reason = ABANDONED


class _Body:
    """The body of a streaming response, passed through unread, with its receipt."""

    def __init__(self, inner: AsyncIterator[Any], receipt: _Receipt) -> None:
        self._inner = inner
        self._receipt = receipt
        # A client that leaves before or between two chunks: nobody reads on, so nothing raises.
        weakref.finalize(self, _submit, receipt, GeneratorExit(), STREAM_END)

    def __aiter__(self) -> _Body:
        return self

    async def __anext__(self) -> Any:
        try:
            return await self._inner.__anext__()
        except StopAsyncIteration:
            _submit(self._receipt, None, STREAM_END)
            raise
        except BaseException as exc:
            _submit(self._receipt, exc, STREAM_END)
            raise

    def __getattr__(self, name: str) -> Any:  # aclose, and what else the body has
        return getattr(self._inner, name)


def _returned(result: _T, receipt: _Receipt | None) -> _T:
    """*result*, after its receipt is queued, or set up to be when its stream ends."""
    if receipt is not None:
        try:
            body: Any = getattr(result, "body_iterator", None)
            if hasattr(body, "__aiter__"):
                result.body_iterator = _Body(body.__aiter__(), receipt)  # type: ignore[attr-defined]
                return result
        except Exception as exc:  # noqa: BLE001 -- the answer goes out as it is
            note_capture_failure(_HOOK, "stream", exc)
    _submit(receipt)
    return result


def _submit(
    receipt: _Receipt | None, exc: BaseException | None = None, scope: str = HANDLER_RETURN
) -> None:
    """Queue *receipt*, once: whoever sees the end first."""
    if receipt is None or receipt.submitted:
        return
    receipt.submitted = True
    try:
        if exc is not None:
            _record(receipt, exc)
        receipt.facet["outcome_scope"] = scope
        receipt.finished_at = _now()
        receipt.duration_ms = int((time.monotonic() - receipt.t0) * 1000)
        if isinstance(exc, GeneratorExit):
            # Closed, perhaps by the garbage collector on a thread that holds the queue's lock.
            defer(_enqueue, receipt)
        else:
            _enqueue(receipt)
    except Exception as failure:  # noqa: BLE001 -- capture never fails the request
        note_capture_failure(_HOOK, "submit", failure)


def _enqueue(receipt: _Receipt) -> None:
    try:
        _start_worker()
        _PENDING.put_nowait(receipt)
    except Exception as exc:  # noqa: BLE001 -- includes queue.Full
        note_capture_failure(_HOOK, "submit", exc)


def _start_worker() -> None:
    global _worker
    if _worker is not None and _worker.is_alive():
        return
    with _START as held:
        if not held:
            return  # another thread is starting the writer; the receipt is queued
        if _worker is not None and _worker.is_alive():
            return
        worker = threading.Thread(target=_drain, name="novafabric-ray-serve", daemon=True)
        worker.start()
        if _worker is None:
            atexit.register(flush, 5.0)
        _worker = worker


def _drain() -> None:
    while True:
        receipt = _PENDING.get()
        try:
            _write(receipt)
        except Exception as exc:  # noqa: BLE001 -- one bad receipt must not stop the writer
            note_capture_failure(_HOOK, "write", exc)
        finally:
            _PENDING.task_done()


def _write(receipt: _Receipt) -> None:
    run_id = new_ulid()
    writer = open_capsule_writer(resolve_data_dir(receipt.data_dir), run_id, hook=_HOOK)
    if writer is None:
        return
    cap = AdapterCapture(
        framework="ray_serve",
        run_name=receipt.name,
        cap_dir=writer.capsule_dir,
        run_id=run_id,
        root_span_id=new_span_id(),
        writer=writer,
        hook_token="",
        created_at=receipt.created_at,
        t0=receipt.t0,
    )
    cap.tags["run_name"] = receipt.name
    cap.extensions[EXTENSION_KEY] = receipt.facet
    if receipt.error_type is not None:
        cap.exit_code = 1
        cap.error = {
            "type": receipt.error_type,
            "message": "(not recorded by this adapter)",
            "traceback_ref": None,
        }
    elif receipt.partial_reason is not None:
        cap.mark_partial(receipt.partial_reason)
    cap.write_unhooked(receipt.finished_at, receipt.duration_ms)


def _serve_facts() -> dict[str, str]:
    """Replica and request metadata from Ray Serve's ``get_replica_context`` and
    ``get_multiplexed_model_id``; whatever cannot be read stays ``unknown``.

    Both are in https://docs.ray.io/en/latest/serve/api/index.html. The request context that
    holds the request id (``ray.serve.context._get_serve_request_context``) is private to Ray,
    so it is not used here.
    """
    facts = dict.fromkeys(
        ("app_name", "deployment", "replica_id", "multiplexed_model_id", "request_id"), UNKNOWN
    )
    # Only a Ray Serve that the replica already imported: never import on the request path.
    serve = sys.modules.get("ray.serve")
    if serve is None:
        return facts
    try:
        context = serve.get_replica_context()
    except Exception as exc:  # noqa: BLE001
        logger.debug("novafabric: no Ray Serve replica context: %s", type(exc).__name__)
        context = None
    getters: dict[str, Callable[[], object]] = {
        "app_name": lambda: context.app_name,
        "deployment": lambda: context.deployment,
        "replica_id": lambda: context.replica_tag,
        # Chosen by the caller: a claim about the model, not proof of what served it.
        "multiplexed_model_id": lambda: serve.get_multiplexed_model_id(),
    }
    for key, getter in getters.items():
        try:
            value = getter()
        except Exception as exc:  # noqa: BLE001
            logger.debug("novafabric: Ray Serve %s unavailable: %s", key, type(exc).__name__)
            continue
        if isinstance(value, str) and value:
            facts[key] = value[:_MAX_VALUE]
    return facts
