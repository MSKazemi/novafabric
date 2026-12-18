"""Re-check the credential on the long-lived streams of ``novafabric server``.

The rule is ``nova serve``'s (:mod:`novafabric.serve.stream_guard`): every
``NOVA_SERVE_STREAM_RECHECK_SECONDS`` (default 15, at most 30), and at once when
a request to this process changes who may do what. A change made elsewhere (the
CLI, another worker) is picked up at the next interval. "Still good" means what
a new request would mean: the whole of :func:`~novafabric.server.auth.verify_token`
and the route's role.
"""

from __future__ import annotations

import logging
from collections.abc import AsyncGenerator, AsyncIterator

from fastapi import Request

from novafabric.server.auth import verify_token
from novafabric.server.rbac import Role, check_role

logger = logging.getLogger(__name__)

_READ_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def guard_stream(
    request: Request, body: AsyncIterator[str], minimum: Role
) -> AsyncGenerator[str, None]:
    """*body*, ended once *request*'s credential would no longer be let in."""

    async def still_allowed() -> bool:
        try:
            check_role(request, await verify_token(request), minimum)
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
