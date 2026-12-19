"""A bound on the request-body bytes ``nova server`` holds at once.

The per-request caps bound one body. A :class:`BodyBudget` bounds the bodies of
all requests in hand together: each chunk is counted as it arrives and given
back when its request has ended. A request that would take the total past the
budget is answered ``503`` with ``Retry-After``; there is no queue.

Only bytes received count, so a declared ``Content-Length`` reserves nothing.
A refused request gives its
bytes back at once, so requests arriving together are refused one at a time.
A request is never refused for its own size: with nothing else in hand it is
served, and the per-request cap is what bounds it. One budget therefore holds at
most the larger of the budget and that cap.

The counts are per server process and are only touched from its event loop.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Final

from fastapi import HTTPException
from starlette.datastructures import Headers
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from novafabric.serve.body_limits import declared_over

__all__ = ["RETRY_AFTER_S", "BodyBudget", "BodyBudgetMiddleware", "BodyBusyError"]

#: What a refused caller is told to wait, in seconds.
RETRY_AFTER_S: Final[int] = 5

logger = logging.getLogger(__name__)


class BodyBusyError(HTTPException):
    """503: the bodies already in hand leave no room for this one.

    An ``HTTPException`` so that the framework's body parser lets it through
    instead of answering ``400``.
    """

    def __init__(self, limit: int, setting: str) -> None:
        super().__init__(
            status_code=503,
            detail="server is busy",
            headers={"Retry-After": str(RETRY_AFTER_S)},
        )
        self.limit = limit
        self.setting = setting


class BodyBudget:
    """The bytes held against one limit. ``limit=0`` switches it off."""

    def __init__(self, limit: int, setting: str) -> None:
        self.limit = limit
        self.setting = setting
        self.held = 0

    def fits(self, size: int, own: int = 0) -> bool:
        """Whether a request holding *own* bytes may hold *size* more."""
        others = self.held - own
        return not self.limit or others <= 0 or self.held + size <= self.limit


class BodyBudgetMiddleware:
    """Count one request's body against *budget* until the request has ended.

    A declared length that does not fit is answered with ``refusal`` before the
    body is read. Otherwise the read that does not fit raises
    :class:`BodyBusyError`.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        budget: BodyBudget,
        refusal: Callable[[BodyBusyError], Response],
    ) -> None:
        self.app = app
        self.budget = budget
        self.refusal = refusal

    def _refuse(self) -> BodyBusyError:
        logger.info(
            "request body refused: %d bytes in hand, limit %d (%s)",
            self.budget.held,
            self.budget.limit,
            self.budget.setting,
        )
        return BodyBusyError(self.budget.limit, self.budget.setting)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        budget = self.budget
        if budget.limit and budget.held:
            room = max(0, budget.limit - budget.held)
            if declared_over(Headers(scope=scope).get("content-length"), room):
                await self.refusal(self._refuse())(scope, receive, send)
                return

        own = 0

        async def counted_receive() -> Message:
            nonlocal own
            message = await receive()
            if message["type"] == "http.request":
                size = len(message.get("body", b""))
                if size:
                    if not budget.fits(size, own):
                        refused = self._refuse()
                        # Now, not when the request has unwound: bodies judged in
                        # the meantime would all be refused for this one's bytes.
                        budget.held -= own
                        own = 0
                        raise refused
                    own += size
                    budget.held += size
            return message

        try:
            await self.app(scope, counted_receive, send)
        finally:
            budget.held -= own
