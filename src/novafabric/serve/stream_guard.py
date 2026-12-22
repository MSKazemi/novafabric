"""End an open stream once its credential stops being good.

A streaming response outlives the authentication of the request that opened it,
so it has to ask again: every ``recheck_s`` seconds, and at once when the server
announces a change (:meth:`StreamGuard.wake`). Shared by ``nova serve``
(:mod:`novafabric.serve.stream_auth`) and ``novafabric server``
(:mod:`novafabric.server.stream_recheck`); what "still good" means is theirs.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable


class StreamGuard:
    """The re-check loop for one app's streams."""

    def __init__(self, *, recheck_s: float) -> None:
        self.recheck_s = recheck_s
        self._wakes: set[asyncio.Event] = set()

    def wake(self) -> None:
        """Make every open stream re-check now."""
        for wake in list(self._wakes):
            wake.set()

    async def _until_inactive(
        self, still_active: Callable[[], Awaitable[bool]], wake: asyncio.Event
    ) -> None:
        while True:
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(wake.wait(), timeout=self.recheck_s)
            wake.clear()
            if not await still_active():
                return

    async def watch(self, still_active: Callable[[], Awaitable[bool]]) -> None:
        """Return once *still_active* answers False; re-checked on the interval and on a wake."""
        wake = asyncio.Event()
        self._wakes.add(wake)
        try:
            await self._until_inactive(still_active, wake)
        finally:
            self._wakes.discard(wake)

    async def guard(
        self, body: AsyncIterator[str], still_active: Callable[[], Awaitable[bool]]
    ) -> AsyncGenerator[str, None]:
        """*body*, ended as soon as *still_active* answers False or fails."""
        wake = asyncio.Event()
        self._wakes.add(wake)
        watcher = asyncio.ensure_future(self._until_inactive(still_active, wake))
        pending: asyncio.Future[str] | None = None
        try:
            while not watcher.done():
                pending = asyncio.ensure_future(anext(body))
                await asyncio.wait({pending, watcher}, return_when=asyncio.FIRST_COMPLETED)
                if watcher.done():
                    return
                try:
                    chunk = pending.result()
                except StopAsyncIteration:
                    return
                yield chunk
        finally:
            self._wakes.discard(wake)
            watcher.cancel()
            if pending is not None and not pending.done():
                # Cancels the source at its await, so its own cleanup runs. Not
                # awaited: this block may itself be running under a cancellation.
                pending.cancel()
            elif isinstance(body, AsyncGenerator):
                await body.aclose()
