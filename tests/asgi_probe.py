"""Drive one HTTP request into an ASGI app and see how much of its body was read."""

from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit


@dataclass
class Answer:
    status: int
    body: bytes
    reads: int
    bytes_read: int


def send_request(
    app: Any,
    method: str,
    target: str,
    *,
    chunks: Iterable[bytes] = (),
    headers: Mapping[str, str] | None = None,
    declared: int | None = None,
    chunked: bool = False,
) -> Answer:
    """One request. ``declared`` overrides the ``Content-Length`` sent."""
    parts = iter(chunks)
    pending = next(parts, None)
    if not chunked and declared is None:
        parts_list = ([] if pending is None else [pending]) + list(parts)
        declared = sum(len(p) for p in parts_list)
        parts = iter(parts_list)
        pending = next(parts, None)
    split = urlsplit(target)
    raw_headers = {"host": "127.0.0.1:4321", **{k.lower(): v for k, v in (headers or {}).items()}}
    if chunked:
        raw_headers["transfer-encoding"] = "chunked"
    else:
        raw_headers["content-length"] = str(declared)
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": split.path,
        "raw_path": split.path.encode(),
        "query_string": split.query.encode(),
        "root_path": "",
        "headers": [(k.encode(), v.encode("latin-1")) for k, v in raw_headers.items()],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 4321),
    }
    answer = Answer(status=0, body=b"", reads=0, bytes_read=0)
    out = bytearray()

    async def receive() -> dict[str, Any]:
        nonlocal pending
        if pending is None:
            return {"type": "http.disconnect"}
        chunk, pending = pending, next(parts, None)
        answer.reads += 1
        answer.bytes_read += len(chunk)
        return {"type": "http.request", "body": chunk, "more_body": pending is not None}

    async def send(message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            answer.status = message["status"]
        elif message["type"] == "http.response.body":
            out.extend(message.get("body", b""))

    asyncio.run(app(scope, receive, send))
    answer.body = bytes(out)
    return answer
