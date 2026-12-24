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

The OTLP routes read through :func:`read_otlp_body`, which also takes
``Content-Encoding: gzip`` and applies the cap to the decompressed bytes.
"""

from __future__ import annotations

import asyncio
import os
import zlib
from collections.abc import Callable, Coroutine
from typing import Any, Protocol, TypeVar

from fastapi import HTTPException, Request
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

__all__ = [
    "BODY_HOLD_SCOPE_KEY",
    "BODY_KEEP_SCOPE_KEY",
    "BodyLimitMiddleware",
    "BodyTooLargeError",
    "declared_over",
    "finish_with_body",
    "max_body_bytes",
    "read_body_capped",
    "read_otlp_body",
]

_DEFAULT_MAX_BODY_BYTES = 16 * 1024 * 1024
#: ASGI scope key under which the in-flight body budget takes bytes a route made
#: from the body (decompression), which it cannot count on the wire.
BODY_HOLD_SCOPE_KEY = "novafabric.hold_body_bytes"
#: ASGI scope key under which that budget takes a task that works on the body: the
#: bytes stay counted until it is done, also when the request ends before it.
BODY_KEEP_SCOPE_KEY = "novafabric.keep_body_bytes"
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


_T = TypeVar("_T")
#: The event loop keeps only weak references to its tasks.
_unfinished: set[asyncio.Task[Any]] = set()


async def finish_with_body(request: Request, work: Coroutine[Any, Any, _T]) -> _T:
    """Await *work*, which goes on to its end when the request is cancelled.

    A worker thread cannot be stopped, and a write must not stop half-way. The
    request's body stays in the in-flight budget until *work* has ended.
    """
    task = asyncio.create_task(work)
    _unfinished.add(task)
    task.add_done_callback(_unfinished.discard)
    keep = request.scope.get(BODY_KEEP_SCOPE_KEY)
    if keep is not None:
        keep(task)
    return await asyncio.shield(task)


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


async def read_otlp_body(request: Request, limit: int) -> bytes:
    """Return an OTLP request body, gunzipped when it says ``Content-Encoding: gzip``.

    *limit* bounds the bytes on the wire and, separately, the decompressed bytes:
    a few kilobytes of gzip can expand a thousandfold. Raises 413 past either,
    415 for an encoding that is not decoded and 400 for a broken gzip body.
    """
    encoding = ", ".join(request.headers.getlist("content-encoding")).strip().lower()
    if encoding in ("", "identity"):
        return await read_body_capped(request, limit)
    if encoding not in ("gzip", "x-gzip"):
        raise HTTPException(
            status_code=415,
            detail=f"unsupported Content-Encoding {encoding[:64]!r}; send gzip or none",
            headers={"Accept-Encoding": "gzip"},
        )
    # No await from here to the hold, so at most one expanded body is uncounted.
    body = _gunzip_capped(await read_body_capped(request, limit), limit)
    hold = request.scope.get(BODY_HOLD_SCOPE_KEY)
    if hold is not None:
        hold(len(body))
    return body


def _gunzip_capped(data: bytes, limit: int) -> bytes:
    """Decompress one gzip member, never producing more than ``limit + 1`` bytes."""
    decoder = zlib.decompressobj(16 + zlib.MAX_WBITS)
    try:
        body = decoder.decompress(data, limit + 1)
    except zlib.error as exc:
        raise HTTPException(status_code=400, detail="invalid gzip body") from exc
    if len(body) > limit:
        raise BodyTooLargeError(limit)
    # One member only, as exporters send: walking members copies the rest each time.
    if not decoder.eof or decoder.unused_data:
        raise HTTPException(
            status_code=400,
            detail="invalid gzip body: truncated, or data after the first gzip member",
        )
    return body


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
