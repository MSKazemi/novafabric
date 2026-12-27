"""Send a large JSON object without building the whole body in memory (issue #270).

The bytes are those FastAPI sends for a ``dict[str, Any]`` response: both use
Pydantic's serializer. Objects near the top are written member by member and
arrays a few items at a time, so the whole body is never held at once.
"""

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from dataclasses import fields, is_dataclass
from typing import Any

from pydantic import TypeAdapter
from pydantic_core import PydanticSerializationError
from starlette.responses import StreamingResponse

from novafabric._utf8 import encodable

#: Pieces are gathered up to this size before they are sent.
CHUNK_BYTES = 64 * 1024
#: Array items serialized in one call (one call per item costs seconds at 100,000).
BATCH_ITEMS = 64

_JSON: TypeAdapter[Any] = TypeAdapter(Any)


def _pieces(value: Any) -> Iterator[bytes]:
    if is_dataclass(value) and not isinstance(value, type):
        value = {f.name: getattr(value, f.name) for f in fields(value)}
    # Other key types have their own spelling rules: left to the serializer.
    if isinstance(value, dict) and all(type(key) is str for key in value):
        separator = b"{"
        for key, item in value.items():
            yield separator + _JSON.dump_json(key) + b":"
            yield from _pieces(item)
            separator = b","
        yield b"}" if value else b"{}"
    elif isinstance(value, list):
        yield b"["
        for start in range(0, len(value), BATCH_ITEMS):
            if start:
                yield b","
            # Without its brackets, a slice is that stretch of the whole array.
            yield _JSON.dump_json(value[start : start + BATCH_ITEMS])[1:-1]
        yield b"]"
    else:
        yield _JSON.dump_json(value)


def iter_json(value: Any) -> Iterator[bytes]:
    """The compact JSON of *value*, in chunks of about ``CHUNK_BYTES``."""
    buffer = bytearray()
    for piece in _pieces(value):
        buffer += piece
        if len(buffer) >= CHUNK_BYTES:
            yield bytes(buffer)
            buffer.clear()
    if buffer:
        yield bytes(buffer)


def _length(value: Any) -> int:
    return sum(len(chunk) for chunk in iter_json(value))


def _chunks(value: Any) -> list[bytes]:
    return list(iter_json(value))


async def streamed_json_response(content: dict[str, Any]) -> StreamingResponse:
    """A 200 JSON response whose body is produced while it is sent.

    The body is serialized twice. The first pass keeps only its length, so a
    value that cannot be serialized raises here, while the response can still
    say so, and ``Content-Length`` is sent as before. *content* must not change
    until the response has been sent.

    A surrogate, which a capsule file can hold, is sent as U+FFFD: only then is
    *content* copied.
    """
    try:
        length = await asyncio.to_thread(_length, content)
    except PydanticSerializationError:
        content = await asyncio.to_thread(encodable, content)
        length = await asyncio.to_thread(_length, content)
    return StreamingResponse(
        iter_json(content),
        media_type="application/json",
        headers={"content-length": str(length)},
    )


async def encoded_json_response(content: dict[str, Any]) -> StreamingResponse:
    """:func:`streamed_json_response`, with the whole body serialized before it returns.

    *content* is not kept while the client reads, only the bytes of the body: for a
    value that takes many times their memory.
    """
    try:
        chunks = await asyncio.to_thread(_chunks, content)
    except PydanticSerializationError:
        chunks = await asyncio.to_thread(_chunks, await asyncio.to_thread(encodable, content))
    return StreamingResponse(
        iter(chunks),
        media_type="application/json",
        headers={"content-length": str(sum(map(len, chunks)))},
    )
