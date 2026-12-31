"""Opt-in, metadata-only receipts for Ray Serve requests (experimental).

At most one Run Capsule per **handled request** of a decorated deployment method, written on the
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
bounded queue; when the queue is full the receipt is dropped, and a capture failure never replaces
the handler's result or exception. What is lost is counted per process, and every receipt says in
``receipts_lost`` how many were lost up to the moment it was written.

The model revision and image digest a deployment passes are recorded as declared: NovaFabric
reads no weights and verifies neither.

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
import os
import queue
import re
import sys
import threading
import time
import weakref
from collections.abc import AsyncIterable, AsyncIterator, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, TypeVar

from novafabric.adapters._capsule import AdapterCapture, _now, resolve_data_dir
from novafabric.adapters._refs import clean_ref
from novafabric.adapters._streaming import ABANDONED, CANCELLED
from novafabric.adapters._tree_digest import NotVerifiable, hash_tree
from novafabric.capture._locks import CaptureLock, defer, drain_deferred
from novafabric.capture._ulid import new_span_id, new_ulid
from novafabric.capture.hooks._fail_open import note_capture_failure
from novafabric.capture.hooks._lifecycle import guarded
from novafabric.capture.secrets import cut_after_redaction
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
_REVISION = re.compile(r"[A-Za-z0-9._:/@+\-]{1,256}")
_IMAGE_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_ROLE = re.compile(r"ingress|model")
_HOOK = "adapter-ray_serve"
LOST_KEY = "receipts_lost"
_MAX_MODEL_ENTRIES = 1000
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
    #: ``(path, max bytes)`` of the model files the deployment named.
    model_files: tuple[Any, int] | None = None


_PENDING: queue.Queue[_Receipt] = queue.Queue(maxsize=MAX_PENDING)
_START = CaptureLock()
_FOLLOW = CaptureLock()
#: The lock is held for a few attribute accesses; an answer never waits longer for it.
_FOLLOW_WAIT_S = 0.05
_worker: threading.Thread | None = None
#: What was read of each ``(path, max bytes)``, kept for the life of the process.
#: Only the writer thread uses these two.
_model_digests: dict[tuple[str, int], dict[str, str]] = {}
#: A read that failed for a cause that can pass: the reads so far, when the next may start,
#: and what to say until then. It is read again for a later request, at least
#: ``_MODEL_RETRY_S`` after the last one, until there were ``_MODEL_READS`` of them; then
#: the failure is kept too.
_model_failures: dict[tuple[str, int], tuple[int, float, dict[str, str]]] = {}
_PASSING = frozenset({"unreadable", "changed_while_reading"})
_MODEL_READS = 3
_MODEL_RETRY_S = 10.0
#: Requests of this process whose receipt was dropped or could not be written.
_lost = 0
_COUNT = CaptureLock()


def capture_request(
    name: str | None = None,
    *,
    data_dir: Path | None = None,
    request_id: Callable[..., str | None] | None = None,
    model_revision: str | None = None,
    image_digest: str | None = None,
    role: Literal["ingress", "model"] | None = None,
    model_files: str | os.PathLike[str] | None = None,
    model_files_max_bytes: int = 1 << 30,
) -> Callable[[_F], _F]:
    """Decorate a Ray Serve deployment method so each request writes a metadata receipt.

    The outcome is that of the handler's return, or of the end of the stream when the handler
    is a generator or returns a streaming response (``outcome_scope`` says which).

    *request_id* is a plain function called with the handler's own arguments (``self`` included)
    before the handler runs; it returns the Ray Serve request id. For an HTTP deployment that is
    the ``X-Request-ID`` header, which Ray Serve documents as the way to set the id:
    https://docs.ray.io/en/latest/serve/monitoring.html#set-request-id
    The client can choose the value, so it is a correlation hint, not an identity.

    *model_revision* (the revision the deployment is configured to load) and *image_digest*
    (``sha256:`` and 64 hex digits, of the image it is deployed from) are recorded as declared
    values; one of another shape is ``unknown``. Neither says which weights answered.

    *role* says which part of an application the deployment is: ``ingress`` (it takes the
    client's request) or ``model`` (it answers it behind the ingress). With it, a join can
    link one client call to the receipts of both. It is recorded as declared.

    *model_files* is a file or directory of model files as the replica sees it. Each replica
    process reads it once, in the thread that writes receipts, never on the request path, and
    records its digest (``model_files_digest``, ``verified``). At most
    *model_files_max_bytes* and 1000 entries are read. The path is not recorded. The digest
    says what was there when it was read, not that these files were loaded or answered.
    """
    declared = {
        "configured_model_revision": _declared("model_revision", model_revision, _REVISION),
        "declared_image_digest": _declared("image_digest", image_digest, _IMAGE_DIGEST),
        "declared_role": _declared("role", role, _ROLE),
    }

    files = None if model_files is None else (model_files, model_files_max_bytes)

    def decorate(func: _F) -> _F:
        label = name or func.__qualname__

        # Ray Serve looks at the kind of function, so each kind keeps its own wrapper.
        if inspect.isasyncgenfunction(func):

            @functools.wraps(func)
            async def asyncgen_wrapper(*args: Any, **kwargs: Any) -> Any:
                receipt = _begin(label, data_dir, request_id, declared, args, kwargs, files)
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
                            # A cancelled request stays one, even if the handler ends normally.
                            # Any other exception is the handler's: how it ends is recorded.
                            if not isinstance(exc, Exception):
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
                receipt = _begin(label, data_dir, request_id, declared, args, kwargs, files)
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
                receipt = _begin(label, data_dir, request_id, declared, args, kwargs, files)
                try:
                    result = await guarded(func(*args, **kwargs))
                except BaseException as exc:
                    _submit(receipt, exc)
                    raise
                return _returned(result, receipt)

            return async_wrapper  # type: ignore[return-value]

        @functools.wraps(func)
        def sync_wrapper(*args: Any, **kwargs: Any) -> Any:
            receipt = _begin(label, data_dir, request_id, declared, args, kwargs, files)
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
    declared: dict[str, str],
    args: tuple[Any, ...],
    kwargs: dict[str, Any],
    model_files: tuple[Any, int] | None,
) -> _Receipt | None:
    try:
        # Before the caller's function runs, so its time counts as part of the request.
        created_at, t0 = _now(), time.monotonic()
        facts = {**_serve_facts(), **declared}
        if request_id is not None:
            facts["request_id"] = _read_request_id(request_id, args, kwargs)
        return _Receipt(name, data_dir, facts, created_at, t0, model_files=model_files)
    except Exception as exc:  # noqa: BLE001 -- capture never fails the request
        _lose("begin", exc)
        return None


def _lose(step: str, exc: BaseException) -> None:
    """One request has no receipt."""
    note_capture_failure(_HOOK, step, exc, counted_in=f"{LOST_KEY} of later receipts")
    _count_lost()


def _count_lost() -> None:
    global _lost
    with _COUNT:  # held for one addition; without it in time, the count could miss another's
        _lost += 1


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


def _declared(option: str, value: str | None, shape: re.Pattern[str]) -> str:
    if isinstance(value, str) and shape.fullmatch(value) and _holds_no_credential(value):
        return value
    if value is not None:
        # A wrong value must not stop the deployment from starting; it is not repeated here.
        logger.warning("novafabric: %s has the wrong shape and is recorded as unknown", option)
    return UNKNOWN


def _holds_no_credential(value: str) -> bool:
    try:
        return clean_ref(value) == value
    except ValueError:
        return False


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
    """The body of a streaming response, passed through unread, with the receipt of a request.

    Every read asks the original for an iterator, as it would be asked without capture: a body
    that can be read again can be read again here.
    """

    def __init__(self, inner: AsyncIterable[Any], receipt: _Receipt, shared: bool) -> None:
        self._inner = inner
        self._receipt = receipt
        self._shared = shared
        self._started = False

    def __aiter__(self) -> _Reading:
        self._started = True
        try:
            return _Reading(self, aiter(self._inner))
        except BaseException as exc:
            _submit(self._receipt, exc, STREAM_END)
            raise

    def __getattr__(self, name: str) -> Any:  # aclose, and what else the body has
        return getattr(self._inner, name)


class _IteratorBody(_Body):
    """A body that is an iterator itself: a chunk can be taken before the loop over it."""

    _inner: AsyncIterator[Any]

    async def __anext__(self) -> Any:
        self._started = True
        return await _Reading(self, self._inner).__anext__()


class _Reading:
    """One read of a body. It keeps the body alive, so a body that is gone is read no more."""

    def __init__(self, body: _Body, iterator: AsyncIterator[Any]) -> None:
        self._body = body
        self._iterator = iterator

    def __aiter__(self) -> _Reading:
        return _Reading(self._body, aiter(self._iterator))

    async def __anext__(self) -> Any:
        try:
            return await self._iterator.__anext__()
        except StopAsyncIteration:
            _submit(self._body._receipt, None, STREAM_END)
            raise
        except BaseException as exc:
            _submit(self._body._receipt, exc, STREAM_END)
            raise

    def __getattr__(self, name: str) -> Any:
        return getattr(self._iterator, name)


def _returned(result: _T, receipt: _Receipt | None) -> _T:
    """*result*, after its receipt is queued, or set up to be when its stream ends."""
    if receipt is None:
        return result
    streamed = False
    try:
        streamed = hasattr(getattr(result, "body_iterator", None), "__aiter__")
        if streamed:
            _follow(result, receipt)
            return result
    except Exception as exc:  # noqa: BLE001 -- the answer goes out as it is
        note_capture_failure(_HOOK, "stream", exc)
    if streamed:
        _submit_unknown(receipt)
    else:
        _submit(receipt)
    return result


def _follow(response: Any, receipt: _Receipt) -> None:
    """Give *response* a body that queues *receipt* when it ends."""
    # Two threads can return one object. Whoever does not get the lock in time records less.
    with _FOLLOW.within(_FOLLOW_WAIT_S) as held:
        body, shared = response.body_iterator, not held
        while isinstance(body, _Body):
            # The object was returned before. If that answer is still to be read, nothing tells
            # its read from the one of this request, nor from those of later requests.
            if body._shared or not body._started:
                shared = True
                _submit_unknown(body._receipt)
            body = body._inner
        kind = _IteratorBody if hasattr(body, "__anext__") else _Body
        followed = kind(body, receipt, shared)
        response.body_iterator = followed
        if shared or response.body_iterator is not followed:
            _submit_unknown(receipt)
        # A client that leaves before or between two chunks: nobody reads on, so nothing raises.
        weakref.finalize(followed, _submit, receipt, GeneratorExit(), STREAM_END)


def _submit_unknown(receipt: _Receipt) -> None:
    """The answer is a stream, and how it ends cannot be seen."""
    if not receipt.submitted:
        receipt.partial_reason = UNKNOWN
        _submit(receipt, None, STREAM_END)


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
        _lose("submit", failure)


def _enqueue(receipt: _Receipt) -> None:
    try:
        _start_worker()
        _PENDING.put_nowait(receipt)
    except Exception as exc:  # noqa: BLE001 -- includes queue.Full
        _lose("submit", exc)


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
            _lose("write", exc)
        finally:
            _PENDING.task_done()


def _write(receipt: _Receipt) -> None:
    run_id = new_ulid()
    writer = open_capsule_writer(resolve_data_dir(receipt.data_dir), run_id, hook=_HOOK)
    if writer is None:
        _count_lost()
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
    # Read now, not when the request ended: a receipt is dropped only while others wait, so
    # one of those, written later, carries the count.
    cap.extensions[EXTENSION_KEY] = {
        **receipt.facet, **_model_facts(receipt.model_files), LOST_KEY: _lost
    }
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


def _model_facts(model_files: tuple[Any, int] | None) -> dict[str, str]:
    """The digest of the model files a deployment named, or why there is none."""
    if model_files is None:
        return {}
    path, max_bytes = model_files
    try:
        key = (os.fspath(Path(path)), int(max_bytes))
    except (TypeError, ValueError):
        return {"model_files_digest": UNKNOWN, "model_files_not_verified_reason": "not_a_path"}
    found = _model_digests.get(key)
    if found is None:
        failed, not_before, last = _model_failures.get(key, (0, 0.0, {}))
        if failed and time.monotonic() < not_before:
            return last
        try:
            digest, _, _ = hash_tree(Path(key[0]), key[1], _MAX_MODEL_ENTRIES)
            found = {"model_files_digest": digest, "model_files_digest_source": "verified"}
        except Exception as exc:  # noqa: BLE001 -- the receipt is written without a digest
            reason = str(exc) if isinstance(exc, NotVerifiable) else "unreadable"
            found = {"model_files_digest": UNKNOWN, "model_files_not_verified_reason": reason}
            if reason in _PASSING and failed + 1 < _MODEL_READS:
                _model_failures[key] = (failed + 1, time.monotonic() + _MODEL_RETRY_S, found)
                return found
        _model_digests[key] = found
    return found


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
            facts[key] = cut_after_redaction(value, _MAX_VALUE)
    return facts
