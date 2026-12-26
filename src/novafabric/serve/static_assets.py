"""The static dashboard of ``nova serve``, with its script and style files compressed.

Only ``.js`` and ``.css`` files of the built dashboard are compressed. They are build
output: no captured content and no caller's text, so their length says nothing about
either. Nothing else is, and above all no ``/api`` answer: compressed beside text that
somebody else wrote, a captured secret shows through in the length of the answer. That
is why this is the static mount's own work and not a middleware.

A request with a ``Range`` header is answered from the file as it is. Each form of a
file has its own ``ETag``.
"""

from __future__ import annotations

import gzip
import os
from pathlib import Path
from typing import Final

import anyio.to_thread
from fastapi.staticfiles import StaticFiles
from starlette.datastructures import Headers
from starlette.responses import FileResponse, Response
from starlette.staticfiles import NotModifiedResponse
from starlette.types import Receive, Scope, Send

__all__ = ["DashboardStaticFiles"]

_SUFFIXES: Final[frozenset[str]] = frozenset({".js", ".css"})
_VARY: Final[str] = "Accept-Encoding"


def _takes_gzip(headers: Headers) -> bool:
    """True when ``Accept-Encoding`` allows gzip; a weight that cannot be read allows nothing."""
    weights: dict[str, float] = {}
    for part in ",".join(headers.getlist("accept-encoding")).split(","):
        name, _, parameter = part.partition(";")
        key, _, value = parameter.partition("=")
        try:
            weight = float(value) if key.strip().lower() == "q" else 1.0
        except ValueError:
            weight = 0.0
        weights[name.strip().lower()] = weight
    for name in ("gzip", "x-gzip", "*"):
        if name in weights:
            return weights[name] > 0
    return False


class _GzipFile(Response):
    """A file sent compressed; the bytes are made, or found, off the event loop."""

    def __init__(
        self, files: DashboardStaticFiles, path: str, headers: dict[str, str]
    ) -> None:
        super().__init__(headers=headers)
        # The length is not known until the file has been compressed.
        del self.headers["content-length"]
        self._files = files
        self._path = path

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        body = await anyio.to_thread.run_sync(
            self._files.compressed, self._path, self.headers["etag"]
        )
        self.headers["content-length"] = str(len(body))
        await send(
            {"type": "http.response.start", "status": 200, "headers": self.raw_headers}
        )
        await send(
            {"type": "http.response.body", "body": b"" if scope["method"] == "HEAD" else body}
        )


class DashboardStaticFiles(StaticFiles):
    """Starlette's ``StaticFiles``, sending script and style files compressed."""

    def __init__(self, *, directory: str) -> None:
        super().__init__(directory=directory, html=True, check_dir=False)
        # One entry for each script or style file of the directory, so no larger than it.
        self._compressed: dict[str, tuple[str, bytes]] = {}

    def compressed(self, path: str, tag: str) -> bytes:
        """The gzip form of the file at *path*, kept for as long as *tag* names it."""
        held = self._compressed.get(path)
        if held is not None and held[0] == tag:
            return held[1]
        # mtime=0: the same file gives the same bytes on every process.
        body = gzip.compress(Path(path).read_bytes(), mtime=0)
        self._compressed[path] = (tag, body)
        return body

    def file_response(
        self,
        full_path: str | os.PathLike[str],
        stat_result: os.stat_result,
        scope: Scope,
        status_code: int = 200,
    ) -> Response:
        path = os.fspath(full_path)
        if status_code != 200 or Path(path).suffix not in _SUFFIXES:
            return super().file_response(full_path, stat_result, scope, status_code)
        request = Headers(scope=scope)
        if "range" in request or not _takes_gzip(request):
            answer = super().file_response(full_path, stat_result, scope, status_code)
            answer.headers["vary"] = _VARY
            return answer
        plain = FileResponse(path, stat_result=stat_result).headers
        headers = {
            "content-type": plain["content-type"],
            "content-encoding": "gzip",
            "etag": f'{plain["etag"][:-1]}-gzip"',
            "last-modified": plain["last-modified"],
            "vary": _VARY,
        }
        if self.is_not_modified(Headers(headers), request):
            return NotModifiedResponse(Headers(headers))
        return _GzipFile(self, path, headers)
