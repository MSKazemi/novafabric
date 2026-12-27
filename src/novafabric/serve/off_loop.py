"""Work that grows with a request body, in a thread instead of on the event loop.

A spec or a query document is as long as its request. PyYAML takes seconds for each MiB,
so parsing one on the loop stops every other request. ``nova serve`` and ``nova server``
both use this module.

The registry transaction of a registration is not run here. Most other writes to the
registry database run on the loop, and one that met a long transaction of a thread would
hold the loop while it waits for SQLite's lock, then fail as "database is locked". On the
loop they take turns. A request cancelled meanwhile cannot commit after it was recorded.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from typing import Any, TypeVar

import anyio

_T = TypeVar("_T")

#: Held for one spec from its parse to its registration. A parsed spec takes many times
#: the memory of its text, so they must not add up.
SPECS = anyio.CapacityLimiter(1)
#: The same for query documents, apart, so that a query does not wait for a large spec.
QUERY_DOCUMENTS = anyio.CapacityLimiter(1)


async def in_thread(fn: Callable[..., _T], /, *args: Any, **kwargs: Any) -> _T:
    """``fn(*args, **kwargs)`` in a worker thread, in a copy of this task's context."""
    return await anyio.to_thread.run_sync(partial(fn, *args, **kwargs))
