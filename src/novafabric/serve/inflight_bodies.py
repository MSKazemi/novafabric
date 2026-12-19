"""A bound on the request-body bytes ``nova serve`` holds at once.

``NOVA_SERVE_MAX_BODY_BYTES`` bounds one body; the memory a burst of requests can
pin is about the number of bodies in flight times that cap. This module bounds the
bodies in hand together, with the same counter ``nova server`` uses
(:mod:`novafabric.server.body_budget`): bytes are counted as the application reads
them and given back when the request ends, and a request that would take the total
past ``NOVA_SERVE_MAX_INFLIGHT_BODY_BYTES`` is answered ``503`` with ``Retry-After``.
There is no queue, and a request is never refused for its own size.

The default follows the diff limits: 64 MiB (four bodies of the default cap) on a
shared server, none on a server only this machine reaches. ``0`` switches it off.
"""

from __future__ import annotations

import logging
import os
from typing import Final

from fastapi import FastAPI
from fastapi.responses import JSONResponse, Response
from starlette.requests import Request

from novafabric.server.body_budget import BodyBudget, BodyBudgetMiddleware, BodyBusyError

__all__ = [
    "DEFAULT_MAX_INFLIGHT_BODY_BYTES",
    "ENV_MAX_INFLIGHT_BODY_BYTES",
    "install_body_budget",
    "max_inflight_body_bytes",
]

#: Four bodies of the default per-request cap (16 MiB).
DEFAULT_MAX_INFLIGHT_BODY_BYTES: Final[int] = 64 * 1024 * 1024
ENV_MAX_INFLIGHT_BODY_BYTES: Final[str] = "NOVA_SERVE_MAX_INFLIGHT_BODY_BYTES"

logger = logging.getLogger(__name__)


def max_inflight_body_bytes(explicit: int | None = None, *, shared: bool) -> int:
    """The bytes of request bodies held at once; ``0`` for no limit.

    *explicit* wins, then the environment. With neither, the default on a *shared*
    server and ``0`` on a local one. An unusable environment value is not read as
    "no limit": the default is used and the warning says so.
    """
    if explicit is not None:
        return max(0, explicit)
    default = DEFAULT_MAX_INFLIGHT_BODY_BYTES if shared else 0
    raw = os.environ.get(ENV_MAX_INFLIGHT_BODY_BYTES, "").strip()
    if not raw:
        return default
    if raw.isascii() and raw.isdigit():
        return int(raw)
    logger.warning(
        "%s=%r is not a whole number of bytes; using %d",
        ENV_MAX_INFLIGHT_BODY_BYTES, raw, default,
    )
    return default


def _busy_detail(limit: int) -> str:
    return (
        f"the server holds as many request body bytes as it allows ({limit:,}); retry "
        f"later; the limit is {ENV_MAX_INFLIGHT_BODY_BYTES}"
    )


def _busy_response(refusal: BodyBusyError) -> Response:
    response = JSONResponse(status_code=503, content={"detail": _busy_detail(refusal.limit)})
    response.headers.update(refusal.headers or {})
    return response


async def _busy_handler(request: Request, exc: BodyBusyError) -> Response:
    return _busy_response(exc)


def install_body_budget(app: FastAPI, limit: int) -> None:
    """Count the body of every request against *limit* (``0``: nothing is counted).

    Call it before the per-request cap is added, so that the cap wraps it and a
    body over the cap is a 413, busy or not.
    """
    app.state.max_inflight_body_bytes = limit
    if not limit:
        return
    budget = BodyBudget(limit, ENV_MAX_INFLIGHT_BODY_BYTES)
    app.add_exception_handler(BodyBusyError, _busy_handler)  # type: ignore[arg-type]
    app.add_middleware(
        BodyBudgetMiddleware,
        budget=budget,
        refusal=_busy_response,
        # One middleware for every route: whether a handler has started when the
        # refusal comes is unknown here, so a refusal while reading is not marked.
        read_before_handler=False,
    )
