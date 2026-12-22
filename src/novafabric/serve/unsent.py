"""A cap on the reports ``nova serve`` holds that are not yet sent.

The comparison limit (:mod:`novafabric.serve.diff_slots`) covers building, so
that a slow reader keeps nobody out; it therefore does not bound how many built
reports are waiting for their readers. This one does: a request for a report
takes a place before anything is built and keeps it until the response has been
handed to the transport. There is no queue. How long a reader that takes nothing
can keep a place is bounded by :mod:`novafabric.serve.send_deadline`.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Callable, Mapping
from typing import Final

from fastapi import HTTPException
from starlette.requests import HTTPConnection
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from novafabric.serve.auth import PROXY_HEADERS
from novafabric.serve.diff_slots import DiffSlots

__all__ = [
    "CHUNK_BYTES",
    "DEFAULT_MAX_UNSENT_REPORTS",
    "ENV_MAX_UNSENT_REPORTS",
    "UnsentReportsMiddleware",
    "max_unsent_reports",
    "unsent_reports_dependency",
]

DEFAULT_MAX_UNSENT_REPORTS: Final[int] = 8
ENV_MAX_UNSENT_REPORTS: Final[str] = "NOVA_SERVE_MAX_UNSENT_REPORTS"
#: A counted body is handed to the server in pieces of this size.
CHUNK_BYTES: Final[int] = 64 * 1024
_RETRY_AFTER_S: Final[int] = 5
_PLACES: Final[str] = "nova.unsent"

#: Route templates that build a report in memory.
_REPORT_PATHS: Final[frozenset[str]] = frozenset(
    {"/api/diff", "/api/compliance/export/rocrate"}
)
_REPORT_PREFIX: Final[str] = "/api/reports/"

logger = logging.getLogger(__name__)


def max_unsent_reports(*, shared: bool, headers: Mapping[str, str]) -> int | None:
    """The cap for one request, or ``None``.

    The environment wins (``0`` is no cap). Without it, the default on a *shared*
    server and for a proxied request. An unusable value is not read as "no cap".
    """
    raw = os.environ.get(ENV_MAX_UNSENT_REPORTS, "").strip()
    if raw:
        if raw.isascii() and raw.isdigit():
            return int(raw) or None
        logger.warning(
            "%s=%r is not a whole number; using %d",
            ENV_MAX_UNSENT_REPORTS, raw, DEFAULT_MAX_UNSENT_REPORTS,
        )
        return DEFAULT_MAX_UNSENT_REPORTS
    if shared or any(header in headers for header in PROXY_HEADERS):
        return DEFAULT_MAX_UNSENT_REPORTS
    return None


def unsent_reports_dependency(  # type: ignore[no-untyped-def]
    *, shared: bool, authenticate: Callable[[HTTPConnection], object]
):
    """An app-level dependency that takes a report's place.

    *authenticate* raises the route's own refusal. It runs first: the route's
    token check comes after app-level dependencies, and a caller without a token
    must neither hold a place nor learn that there is none.

    Needs :class:`UnsentReportsMiddleware`, which gives the place back.
    """
    slots = DiffSlots()

    # HTTPConnection: app-level dependencies run for WebSocket routes too.
    async def take_a_place(connection: HTTPConnection) -> None:
        path = getattr(connection.scope.get("route"), "path", "")
        if path not in _REPORT_PATHS and not path.startswith(_REPORT_PREFIX):
            return
        authenticate(connection)
        limit = max_unsent_reports(shared=shared, headers=connection.headers)
        place = slots.take(limit)
        if place is None:
            logger.warning("refused a report: %d are not yet sent", limit)
            raise HTTPException(
                status_code=503,
                detail=f"Not done: the API limit of {limit:,} reports not yet sent is "
                f"reached ({ENV_MAX_UNSENT_REPORTS}). Try again in a few seconds.",
                headers={"Retry-After": str(_RETRY_AFTER_S)},
            )
        connection.scope[_PLACES].append(place.release)

    return take_a_place


class UnsentReportsMiddleware:
    """Give a report's place back once the response has been handed on.

    Such a body is passed on in pieces: the server waits between them while the
    client is not reading, so the place is not given back with a whole body still
    held by the transport. Add it last, so that it is outermost.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        # A list, so that a copy of the scope further in still shares it.
        places = scope[_PLACES] = []

        async def in_pieces(message: Message) -> None:
            body = message.get("body", b"")
            if not places or len(body) <= CHUNK_BYTES:
                await send(message)
                return
            more = message.get("more_body", False)
            for start in range(0, len(body), CHUNK_BYTES):
                end = start + CHUNK_BYTES
                await send(
                    {
                        "type": "http.response.body",
                        "body": body[start:end],
                        "more_body": more or end < len(body),
                    }
                )

        try:
            await self.app(scope, receive, in_pieces)
        finally:
            for release in places:
                release()
