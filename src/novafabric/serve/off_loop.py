"""Work that grows with a document, in a thread instead of on the event loop.

A spec or a query document is as long as its request, and a capsule manifest may be
16 MiB. PyYAML takes seconds for each MiB, so parsing one on the loop stops every other
request. ``nova serve`` and ``nova server`` both use this module.

The registry transaction of a registration is not run here. Most other writes to the
registry database run on the loop, and one that met a long transaction of a thread would
hold the loop while it waits for SQLite's lock, then fail as "database is locked". On the
loop they take turns. A request cancelled meanwhile cannot commit after it was recorded.

A job here may write the registry too (a lineage import, a capsule ingest), so it holds
:data:`CAPSULE_JOBS` and a route that writes on the loop takes the same turn
(:func:`writes_registry`). Waiting for the turn does not hold the loop.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Callable, Coroutine
from contextlib import asynccontextmanager
from functools import partial, wraps
from pathlib import Path
from typing import Any, TypeVar

import anyio
from fastapi import HTTPException, Request

from novafabric._capsule_manifest import MANIFEST_NAMES, SEALED_ENVELOPE

_T = TypeVar("_T")

#: Held for one spec from its parse to its registration. A parsed spec takes many times
#: the memory of its text, so they must not add up.
SPECS = anyio.CapacityLimiter(1)
#: The same for query documents, apart, so that a query does not wait for a large spec.
QUERY_DOCUMENTS = anyio.CapacityLimiter(1)

#: Held for one job that reads capsules or other documents, from a route that has no
#: limiter of its own. These ran one at a time on the loop, and so they still do.
CAPSULE_JOBS = anyio.CapacityLimiter(1)

#: A run with a manifest file over this many bytes is read one at a time.
LARGE_MANIFEST_BYTES = 256 * 1024
LARGE_MANIFESTS = anyio.CapacityLimiter(1)
#: The other runs, a few at a time, so that a small one does not wait for a large one.
MANIFESTS = anyio.CapacityLimiter(4)
#: How many requests may wait for a turn, of either kind together; one more is refused.
#: ``nova server`` holds a download slot (16 by default) for each request that waits or
#: has a turn, so this and the 5 turns leave some of them free.
MAX_WAITING = 8


class ManifestReadsBusy(HTTPException):
    """503: as many requests as may wait for a turn at a manifest are waiting."""

    def __init__(self) -> None:
        super().__init__(
            status_code=503,
            detail="too many requests are waiting to read a capsule; retry",
            headers={"Retry-After": "5"},
        )


async def in_thread(fn: Callable[..., _T], /, *args: Any, **kwargs: Any) -> _T:
    """``fn(*args, **kwargs)`` in a worker thread, in a copy of this task's context."""
    return await anyio.to_thread.run_sync(partial(fn, *args, **kwargs))


async def one_at_a_time(fn: Callable[..., _T], /, *args: Any, **kwargs: Any) -> _T:
    """:func:`in_thread`, with a turn of :data:`CAPSULE_JOBS`.

    Do not call it from a job that holds a turn already: it would wait for itself.
    """
    async with CAPSULE_JOBS:
        return await in_thread(fn, *args, **kwargs)


def whole_handler(endpoint: Callable[..., _T]) -> Callable[..., Coroutine[Any, Any, _T]]:
    """Run the whole synchronous route handler by :func:`one_at_a_time`.

    Put it directly above the ``def``, under the decorators that record the call.
    """

    @wraps(endpoint)
    async def run(*args: Any, **kwargs: Any) -> _T:
        return await one_at_a_time(endpoint, *args, **kwargs)

    return run


def writes_registry(
    endpoint: Callable[..., Coroutine[Any, Any, _T]],
) -> Callable[..., Coroutine[Any, Any, _T]]:
    """Give a route that writes the registry on the loop a turn of :data:`CAPSULE_JOBS`.

    For a route that takes no turn itself. Put it directly above the ``async def``, under
    the decorators that record the call.
    """

    @wraps(endpoint)
    async def run(*args: Any, **kwargs: Any) -> _T:
        async with CAPSULE_JOBS:
            return await endpoint(*args, **kwargs)

    return run


def any_large(capsule_dirs: tuple[Path, ...]) -> bool:
    """Whether one of *capsule_dirs* has a manifest too large to read beside another."""
    for capsule_dir in capsule_dirs:
        for name in (*MANIFEST_NAMES, SEALED_ENVELOPE):
            try:
                size = os.lstat(capsule_dir / name).st_size
            except OSError:
                continue
            if size > LARGE_MANIFEST_BYTES:
                return True
    return False


async def _wait_for_turn(
    limiter: anyio.CapacityLimiter, borrower: object, request: Request
) -> None:
    """Take a turn of *limiter* for *borrower*, unless the client goes first.

    ``request.is_disconnected()`` never says so behind an ``http`` middleware, so the
    client's messages are read while the request waits. For a route without a request
    body only: a body read here is lost.

    Raises:
        HTTPException: 499, the client has gone. No turn is held.
    """
    held = gone = False
    try:
        async with anyio.create_task_group() as tasks:

            async def watch() -> None:
                nonlocal gone
                while (await request.receive())["type"] != "http.disconnect":
                    pass
                gone = True
                tasks.cancel_scope.cancel()

            tasks.start_soon(watch)
            await limiter.acquire_on_behalf_of(borrower)
            held = True
            tasks.cancel_scope.cancel()
    except BaseException:
        if held:
            limiter.release_on_behalf_of(borrower)
        raise
    if gone:
        if held:
            limiter.release_on_behalf_of(borrower)
        raise HTTPException(status_code=499, detail="the client closed the request")


@asynccontextmanager
async def manifest_turn(request: Request, *capsule_dirs: Path) -> AsyncIterator[bool]:
    """A turn at the manifests of *capsule_dirs*, for the threads that parse them.

    A parsed manifest takes many times the memory of its file, so only a few requests
    work on one at once, and only one when any of *capsule_dirs* has a large one; that
    is what is yielded. Name every directory whose manifest is parsed in the turn. Parse
    with :func:`in_thread`, the seal checks that read a manifest again included, and
    keep from it only what the answer needs. Do not take a second turn inside one.

    Raises:
        ManifestReadsBusy: too many requests wait already.
        HTTPException: 499, the client went while the request waited.
    """
    large = await in_thread(any_large, capsule_dirs)
    limiter = LARGE_MANIFESTS if large else MANIFESTS
    borrower = object()
    try:
        limiter.acquire_on_behalf_of_nowait(borrower)
    except anyio.WouldBlock:
        waiting = sum(
            queue.statistics().tasks_waiting for queue in (LARGE_MANIFESTS, MANIFESTS)
        )
        if waiting >= MAX_WAITING:
            raise ManifestReadsBusy from None
        await _wait_for_turn(limiter, borrower, request)
    try:
        yield large
    finally:
        limiter.release_on_behalf_of(borrower)
