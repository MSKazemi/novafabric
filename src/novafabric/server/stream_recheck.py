"""Re-check the credential on the long-lived streams of ``novafabric server``.

The rule is ``nova serve``'s (:mod:`novafabric.serve.stream_guard`): every
``NOVA_SERVE_STREAM_RECHECK_SECONDS`` (default 15, at most 30), and at once when
a request to this process changes who may do what. A change made elsewhere (the
CLI, another worker) is picked up at the next interval. "Still good" means what
a new request would mean: the whole of :func:`~novafabric.server.auth.verify_token`
and the route's role.

The check reads SQLite (API keys, role bindings), so it runs in a worker thread, off the
event loop that serves every other request, and is given :data:`_RECHECK_TIMEOUT_S` to
answer: one that does not is a failed check, and ends the stream as a refusal does.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncGenerator, AsyncIterator

import anyio.to_thread
from fastapi import Request

from novafabric.server.auth import verify_token
from novafabric.server.rbac import Role, check_role

logger = logging.getLogger(__name__)

_READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})

#: How long one re-check may take before it counts as failed. Well under the shortest
#: interval worth setting, so a stuck read ends the stream within about one interval.
_RECHECK_TIMEOUT_S = 5.0


def _check(request: Request, minimum: Role) -> None:
    """The re-check, on a loop of its own in a worker thread.

    ``verify_token`` is a coroutine that reads SQLite inline; run here, its reads block
    this thread's loop, not the server's.
    """

    async def check() -> None:
        check_role(request, await verify_token(request), minimum)

    asyncio.run(check())


def guard_stream(
    request: Request, body: AsyncIterator[str], minimum: Role
) -> AsyncGenerator[str, None]:
    """*body*, ended once *request*'s credential would no longer be let in."""

    async def still_allowed() -> bool:
        try:
            # Abandoned on timeout: the thread cannot be interrupted, but the stream need not
            # wait for it.
            await asyncio.wait_for(
                anyio.to_thread.run_sync(_check, request, minimum, abandon_on_cancel=True),
                timeout=_RECHECK_TIMEOUT_S,
            )
        except TimeoutError:
            logger.warning("ending a stream: re-check timed out after %.0f s", _RECHECK_TIMEOUT_S)
            return False
        except Exception as exc:  # noqa: BLE001 — refused or unanswerable: end the stream
            logger.info("ending a stream: re-check failed (%s)", type(exc).__name__)
            return False
        return True

    guarded: AsyncGenerator[str, None] = request.app.state.stream_guard.guard(body, still_allowed)
    return guarded


async def recheck_streams_on_write(request: Request) -> AsyncGenerator[None, None]:
    """Router dependency: after a successful write, open streams re-check at once.

    For the routers whose writes change credentials, roles or memberships.
    """
    yield  # a handler that raises skips the wake
    if request.method not in _READ_METHODS:
        request.app.state.stream_guard.wake()
