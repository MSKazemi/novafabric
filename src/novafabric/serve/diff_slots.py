"""The places of the comparisons ``GET /api/diff`` is answering (issue #270).

A request takes a place before anything is loaded and gives it back when both the
work and the response have ended. There is no queue: a request that finds no free
place is refused.
"""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Callable, Coroutine
from typing import Any

from starlette.responses import Response
from starlette.types import Receive, Scope, Send

logger = logging.getLogger(__name__)


class DiffSlot:
    """One taken place; :meth:`release` may be called more than once."""

    def __init__(self, give_back: Callable[[], None]) -> None:
        self._give_back: Callable[[], None] | None = give_back

    def release(self) -> None:
        give_back, self._give_back = self._give_back, None
        if give_back is not None:
            give_back()

    async def hold(self, work: Coroutine[Any, Any, Any]) -> Any:
        """Run *work* in this place and release it when everything has ended.

        A response returned by *work* keeps the place until it has been sent or
        its client has gone. A cancelled request keeps it until *work* is done,
        because a thread it started goes on after the cancellation.
        """
        task = asyncio.ensure_future(work)
        try:
            result = await asyncio.shield(task)
        except asyncio.CancelledError:
            task.add_done_callback(self._release_after)
            raise
        except BaseException:
            self.release()
            raise
        if isinstance(result, Response):
            return _HeldResponse(result, self)
        self.release()
        return result

    def _release_after(self, task: asyncio.Future[Any]) -> None:
        if not task.cancelled() and task.exception() is not None:
            logger.info("an abandoned comparison failed", exc_info=task.exception())
        self.release()


class _HeldResponse(Response):
    """*inner*, sent as it is; the place is given back when sending ends."""

    def __init__(self, inner: Response, slot: DiffSlot) -> None:
        self.inner = inner
        self.slot = slot
        self.status_code = inner.status_code
        self.raw_headers = inner.raw_headers
        self.background = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        try:
            await self.inner(scope, receive, send)
        finally:
            self.slot.release()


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
