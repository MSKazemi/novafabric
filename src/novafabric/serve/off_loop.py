"""Work that grows with a document, in a thread instead of on the event loop.

A spec or a query document is as long as its request, and a capsule manifest may be
16 MiB. PyYAML takes seconds for each MiB, so parsing one on the loop stops every other
request. ``nova serve`` and ``nova server`` both use this module.

The registry transaction of a registration is not run here. Most other writes to the
registry database run on the loop, and one that met a long transaction of a thread would
hold the loop while it waits for SQLite's lock, then fail as "database is locked". On the
loop they take turns. A request cancelled meanwhile cannot commit after it was recorded.
"""

from __future__ import annotations

import os
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from functools import partial
from pathlib import Path
from typing import Any, TypeVar

import anyio

from novafabric._capsule_manifest import MANIFEST_NAMES, SEALED_ENVELOPE

_T = TypeVar("_T")

#: Held for one spec from its parse to its registration. A parsed spec takes many times
#: the memory of its text, so they must not add up.
SPECS = anyio.CapacityLimiter(1)
#: The same for query documents, apart, so that a query does not wait for a large spec.
QUERY_DOCUMENTS = anyio.CapacityLimiter(1)

#: A run with a manifest file over this many bytes is read one at a time.
LARGE_MANIFEST_BYTES = 256 * 1024
LARGE_MANIFESTS = anyio.CapacityLimiter(1)
#: The other runs, a few at a time, so that a small one does not wait for a large one.
MANIFESTS = anyio.CapacityLimiter(4)


async def in_thread(fn: Callable[..., _T], /, *args: Any, **kwargs: Any) -> _T:
    """``fn(*args, **kwargs)`` in a worker thread, in a copy of this task's context."""
    return await anyio.to_thread.run_sync(partial(fn, *args, **kwargs))


def _manifest_limiter(capsule_dir: Path) -> anyio.CapacityLimiter:
    for name in (*MANIFEST_NAMES, SEALED_ENVELOPE):
        try:
            size = os.lstat(capsule_dir / name).st_size
        except OSError:
            continue
        if size > LARGE_MANIFEST_BYTES:
            return LARGE_MANIFESTS
    return MANIFESTS


@asynccontextmanager
async def manifest_turn(capsule_dir: Path) -> AsyncIterator[None]:
    """A turn at the manifest of *capsule_dir*, for the threads that parse it.

    A parsed manifest takes many times the memory of its file, so only a few runs are
    worked on at once. Parse with :func:`in_thread`, the seal checks that read the
    manifest again included, and keep from it only what the answer needs. Do not take
    a second turn inside one.
    """
    async with _manifest_limiter(capsule_dir):
        yield
