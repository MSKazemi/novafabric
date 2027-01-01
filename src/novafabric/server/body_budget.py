"""A bound on the request-body bytes ``nova server`` holds at once.

The per-request caps bound one body. A :class:`BodyBudget` bounds the bodies of
all requests in hand together: each chunk is counted as it arrives and given
back when its request has ended, and with it the work a route handed over under
``BODY_KEEP_SCOPE_KEY``, which a cancelled request leaves running. A request
that would take the total past the budget is answered ``503`` with
``Retry-After``; there is no queue. A request that holds room and then sends
nothing more for :data:`BODY_IDLE_S` is refused too, and gives the room back.

Only bytes received count, so a declared ``Content-Length`` reserves nothing.
A refused request gives its
bytes back at once, so requests arriving together are refused one at a time.
A request is never refused for its own size: with nothing else in hand it is
served, and the per-request cap is what bounds it. One budget therefore holds at
most the larger of the budget and that cap.

Where the caller is known, its requests together may hold
:attr:`BodyBudget.caller_limit`, so that one caller cannot take the whole budget
from the others. The same holds there: a caller is not refused for the size of
its only request.

A refusal made before any handler ran carries ``X-Nova-Admission: busy``, which
tells a client that sending the request again is safe. That is every refusal of a
declared length, and a refusal while the framework reads the body. A handler that
reads its own body has already started, so its refusal carries no mark.

The counts are per server process and are only touched from its event loop.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from typing import Any, Final

from fastapi import HTTPException
from starlette.datastructures import Headers
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from novafabric._admission_mark import ADMISSION_BUSY, ADMISSION_HEADER
from novafabric.serve.body_limits import BODY_HOLD_SCOPE_KEY, BODY_KEEP_SCOPE_KEY, declared_over

__all__ = [
    "BODY_IDLE_S",
    "RETRY_AFTER_S",
    "BodyBudget",
    "BodyBudgetMiddleware",
    "BodyBusyError",
    "BodyStalledError",
]

#: What a refused caller is told to wait, in seconds.
RETRY_AFTER_S: Final[int] = 5
#: How long a request that holds room may send nothing before its body is given up:
#: a sender that stopped keeps its room for as long as the connection stays open.
BODY_IDLE_S: Final[float] = 60.0

logger = logging.getLogger(__name__)


class BodyBusyError(HTTPException):
    """503: the bodies already in hand leave no room for this one.

    An ``HTTPException`` so that the framework's body parser lets it through
    instead of answering ``400``.
    """

    def __init__(
        self, limit: int, setting: str, *, before_handler: bool, one_caller: bool = False
    ) -> None:
        headers = {"Retry-After": str(RETRY_AFTER_S)}
        if before_handler:
            headers[ADMISSION_HEADER] = ADMISSION_BUSY
        super().__init__(status_code=503, detail="server is busy", headers=headers)
        self.limit = limit
        self.setting = setting
        #: The refusal is for the caller's own share; *limit* is then that share.
        self.one_caller = one_caller


class BodyStalledError(HTTPException):
    """503: a body that holds room in a budget stopped arriving."""

    def __init__(self, idle_s: float) -> None:
        super().__init__(status_code=503, detail="the request body stopped arriving")
        self.idle_s = idle_s


class BodyBudget:
    """The bytes held against one limit. ``limit=0`` switches it off."""

    def __init__(self, limit: int, setting: str) -> None:
        self.limit = limit
        self.setting = setting
        self.held = 0
        self._by_caller: dict[str, int] = {}

    @property
    def caller_limit(self) -> int:
        """What the requests of one caller may hold together."""
        return self.limit * 3 // 4

    def held_by(self, caller: str | None) -> int:
        """The bytes in hand for *caller*; ``0`` when no caller is named."""
        return 0 if caller is None else self._by_caller.get(caller, 0)

    def fits(self, size: int, own: int = 0) -> bool:
        """Whether a request holding *own* bytes may hold *size* more."""
        others = self.held - own
        return not self.limit or others <= 0 or self.held + size <= self.limit

    def fits_caller(self, size: int, own: int, caller: str | None) -> bool:
        """As :meth:`fits`, for the share of *caller*."""
        mine = self.held_by(caller)
        return not self.limit or mine - own <= 0 or mine + size <= self.caller_limit

    def take(self, size: int, caller: str | None) -> None:
        """Count *size* bytes; a negative *size* gives them back."""
        self.held += size
        if caller is not None:
            left = self._by_caller.pop(caller, 0) + size
            if left:
                self._by_caller[caller] = left


class BodyBudgetMiddleware:
    """Count one request's body against *budget* until the request has ended.

    A declared length that does not fit is answered with ``refusal`` before the
    body is read. Otherwise the read that does not fit raises
    :class:`BodyBusyError`. ``read_before_handler`` says that this route's body is
    read before its handler runs. ``caller`` names who sends the request, where
    that is known; without it no share applies.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        budget: BodyBudget,
        refusal: Callable[[BodyBusyError], Response],
        read_before_handler: bool,
        caller: str | None = None,
    ) -> None:
        self.app = app
        self.caller = caller
        self.read_before_handler = read_before_handler
        self.budget = budget
        self.refusal = refusal

    def _refuse(self, *, before_handler: bool, one_caller: bool = False) -> BodyBusyError:
        budget = self.budget
        held = budget.held_by(self.caller) if one_caller else budget.held
        limit = budget.caller_limit if one_caller else budget.limit
        logger.info(
            "request body refused: %d bytes in hand%s, limit %d (%s)",
            held,
            " for one caller" if one_caller else "",
            limit,
            budget.setting,
        )
        return BodyBusyError(
            limit, budget.setting, before_handler=before_handler, one_caller=one_caller
        )

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        budget = self.budget
        caller = self.caller
        if budget.limit and budget.held:
            declared = Headers(scope=scope).get("content-length")
            refused = None
            if declared_over(declared, max(0, budget.limit - budget.held)):
                refused = self._refuse(before_handler=True)
            elif (mine := budget.held_by(caller)) and declared_over(
                declared, max(0, budget.caller_limit - mine)
            ):
                refused = self._refuse(before_handler=True, one_caller=True)
            if refused is not None:
                await self.refusal(refused)(scope, receive, send)
                return

        own = 0
        # The request itself, and each task that works on its body.
        users = 1

        def give_back() -> None:
            nonlocal own
            budget.take(-own, caller)
            own = 0

        def let_go(_: object = None) -> None:
            nonlocal users
            users -= 1
            if not users:
                give_back()

        def keep(task: asyncio.Future[Any]) -> None:
            nonlocal users
            users += 1
            task.add_done_callback(let_go)

        def hold(size: int) -> None:
            nonlocal own
            fits = budget.fits(size, own)
            if not (fits and budget.fits_caller(size, own, caller)):
                refused = self._refuse(
                    before_handler=self.read_before_handler, one_caller=fits
                )
                # Now, not when the request has unwound: bodies judged in
                # the meantime would all be refused for this one's bytes.
                give_back()
                raise refused
            own += size
            budget.take(size, caller)

        # Once the whole body is in, receive() waits for the caller to go away.
        arriving = True

        async def counted_receive() -> Message:
            nonlocal arriving
            if not (arriving and own and budget.limit):
                message = await receive()
            else:
                try:
                    message = await asyncio.wait_for(receive(), BODY_IDLE_S)
                except TimeoutError:
                    logger.info("request body given up: nothing for %.0f s", BODY_IDLE_S)
                    give_back()
                    raise BodyStalledError(BODY_IDLE_S) from None
            if message["type"] == "http.request":
                arriving = message.get("more_body", False)
                size = len(message.get("body", b""))
                if size:
                    hold(size)
            return message

        scope[BODY_HOLD_SCOPE_KEY] = hold
        scope[BODY_KEEP_SCOPE_KEY] = keep
        try:
            await self.app(scope, counted_receive, send)
        finally:
            let_go()
