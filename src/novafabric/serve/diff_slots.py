"""The places of the comparisons ``GET /api/diff`` is answering (issue #270).

A request takes a place before anything is loaded and gives it back when the
comparison is built, before it is sent. There is no queue: a request that finds no
free place is refused.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable, Coroutine
from typing import Any, TypeVar

logger = logging.getLogger(__name__)

T = TypeVar("T")


class DiffSlot:
    """One taken place; :meth:`release` may be called more than once."""

    def __init__(self, give_back: Callable[[], None]) -> None:
        self._give_back: Callable[[], None] | None = give_back

    def release(self) -> None:
        give_back, self._give_back = self._give_back, None
        if give_back is not None:
            give_back()

    async def hold(self, work: Coroutine[Any, Any, T]) -> T:
        """Run *work* in this place and release it when the work has ended.

        Sending what *work* returns takes no place here: a client that reads
        slowly, or not at all, does not keep others from being built (the larger
        cap of :mod:`novafabric.serve.unsent` does count it). A cancelled request
        keeps the place until *work* is done, because a thread it started goes on
        after the cancellation.
        """
        task = asyncio.ensure_future(work)
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            task.add_done_callback(self._release_after)
            raise
        finally:
            if task.done():
                self.release()

    def _release_after(self, task: asyncio.Future[Any]) -> None:
        if not task.cancelled() and task.exception() is not None:
            logger.info("an abandoned comparison failed", exc_info=task.exception())
        self.release()


class DiffSlots:
    """Counts the comparisons in progress in one app."""

    def __init__(self) -> None:
        self._taken = 0
        self._lock = threading.Lock()

    def take(self, limit: int | None) -> DiffSlot | None:
        """A place, or ``None`` when *limit* are taken. No limit always gives one."""
        with self._lock:
            if limit is not None and self._taken >= limit:
                return None
            self._taken += 1
        return DiffSlot(self._give_back)

    def _give_back(self) -> None:
        with self._lock:
            self._taken -= 1
