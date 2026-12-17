"""Bounded request-body reads for ``nova serve``.

``await request.body()`` buffers whatever the client sends before any size check
can run. :func:`read_body_capped` reads the ASGI stream chunk by chunk and stops
as soon as the running total passes the cap, so the memory a single request can
pin is bounded by the cap (plus one chunk) whether or not the client sent an
honest ``Content-Length``. A declared ``Content-Length`` over the cap is refused
before the first chunk is read.

:class:`BodyLimitMiddleware` applies the same two checks to every other route,
whose body the framework reads for it. Its cap is ``NOVA_SERVE_MAX_BODY_BYTES``
(default 16 MiB); the OTLP routes are exempt and keep their own.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from typing import Protocol

from fastapi import HTTPException
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

__all__ = [
    "BodyLimitMiddleware",
    "BodyTooLargeError",
    "declared_over",
    "max_body_bytes",
    "read_body_capped",
]

_DEFAULT_MAX_BODY_BYTES = 16 * 1024 * 1024
#: Routes that read their own body through :func:`read_body_capped`.
_OWN_CAP_PATHS = frozenset({"/api/otlp/v1/traces", "/api/otlp/v1/logs"})


def max_body_bytes() -> int:
    """The request-body cap from ``NOVA_SERVE_MAX_BODY_BYTES``; default 16 MiB."""
    raw = os.environ.get("NOVA_SERVE_MAX_BODY_BYTES", "")
    try:
        value = int(raw) if raw else _DEFAULT_MAX_BODY_BYTES
    except ValueError:
        value = _DEFAULT_MAX_BODY_BYTES
    return max(1, value)


class _StreamingRequest(Protocol):
    @property
    def headers(self) -> "object": ...

    def stream(self) -> "object": ...


class BodyTooLargeError(HTTPException):
    """413: the request body exceeds the route's cap.

    ``setting`` names the setting that holds the cap, for a server that wants it
    in its answer; the default ``detail`` does not use it.
    """

    def __init__(self, limit: int, setting: str | None = None) -> None:
        super().__init__(
            status_code=413, detail=f"request body exceeds {limit} bytes"
        )
        self.limit = limit
        self.setting = setting


async def read_body_capped(request: _StreamingRequest, limit: int) -> bytes:
    """Return the request body, or raise :class:`BodyTooLargeError` past *limit* bytes."""
    declared = request.headers.get("content-length")  # type: ignore[attr-defined]
    if declared is not None:
        try:
            if int(declared) > limit:
                raise BodyTooLargeError(limit)
        except ValueError:
            pass  # malformed header: the streamed count below still bounds it
    buf = bytearray()
    async for chunk in request.stream():  # type: ignore[attr-defined]
        buf.extend(chunk)
        if len(buf) > limit:
            raise BodyTooLargeError(limit)
    return bytes(buf)


def declared_over(value: str | None, limit: int) -> bool:
    """Whether a ``Content-Length`` value announces more than *limit* bytes.

    Anything but ASCII digits announces nothing: the bytes are counted instead.
    Lengths are compared before conversion, which refuses very long numbers.
    """
    if value is None or not (value.isascii() and value.isdigit()):
        return False
    digits = value.lstrip("0") or "0"
    return len(digits) > len(str(limit)) or int(digits) > limit


def _refusal_response(refusal: BodyTooLargeError) -> Response:
    return JSONResponse(status_code=refusal.status_code, content={"detail": refusal.detail})


class BodyLimitMiddleware:
    """413 for a request body over *limit* bytes.

    A declared ``Content-Length`` over the limit is answered without reading the
    body, with ``refusal`` (default: ``{"detail": ...}``). A body with no honest
    length is counted as it is read, and the read that passes the limit raises
    :class:`BodyTooLargeError`. ``reported_limit`` is the bound named in the
    refusal when it differs from the bytes counted (framing around a file), and
    ``setting`` is the name of the setting that holds it.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        limit: int,
        reported_limit: int | None = None,
        setting: str | None = None,
        refusal: Callable[[BodyTooLargeError], Response] = _refusal_response,
    ) -> None:
        self.app = app
        self.limit = limit
        self.reported_limit = limit if reported_limit is None else reported_limit
        self.setting = setting
        self.refusal = refusal

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] in _OWN_CAP_PATHS:
            await self.app(scope, receive, send)
            return

        if declared_over(Headers(scope=scope).get("content-length"), self.limit):
            refused = BodyTooLargeError(self.reported_limit, self.setting)
            await self.refusal(refused)(scope, receive, send)
            return

        read = 0

        async def counted_receive() -> Message:
            nonlocal read
            message = await receive()
            if message["type"] == "http.request":
                read += len(message.get("body", b""))
                if read > self.limit:
                    raise BodyTooLargeError(self.reported_limit, self.setting)
            return message

        await self.app(scope, counted_receive, send)
