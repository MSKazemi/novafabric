"""What an ``aiohttp`` request sends and what its response delivers (ADR-0324, experimental).

Capture (:mod:`._aiohttp`) and mocked replay (``replay/_aiohttp_serve``) both work at
``ClientSession._request``, above the point where aiohttp builds the request, so both
derive the URL and the body bytes from the call's arguments here, the same way.

The response body is copied as the workload reads it: nothing is read ahead and the
workload's bytes are unchanged. Helpers never raise into the workload. ``aiohttp`` and
``yarl`` are imported only inside functions: neither is a dependency.
"""

from __future__ import annotations

import asyncio
import functools
import json
import weakref
from collections import deque
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlencode

from novafabric.capture.hooks._sdk_streams import ResponseNotRead


def full_url(session: Any, str_or_url: Any, params: Any) -> str:
    """The URL the call sends to: the session's ``base_url`` joined and ``params``
    appended, as aiohttp does. The URL as passed when that cannot be done."""
    try:
        build = getattr(session, "_build_url", None)
        if build is None and not params:
            return str(str_or_url)
        from yarl import URL

        url = build(str_or_url) if build is not None else URL(str(str_or_url))
        if params:
            extend = getattr(url, "extend_query", None) or url.update_query
            url = extend(params)
        return str(url.with_fragment(None))
    except Exception:  # noqa: BLE001 -- aiohttp itself reports a bad URL
        return str(str_or_url)


def _form_pairs(data: Any) -> list[tuple[str, str]] | None:
    """The pairs of a plain urlencoded form, or ``None`` for anything else."""
    if isinstance(data, Mapping):
        pairs: list[Any] = list(data.items())
    elif isinstance(data, (list, tuple)):
        pairs = list(data)
    else:
        return None
    for pair in pairs:
        if not (
            isinstance(pair, (list, tuple)) and len(pair) == 2
            and all(isinstance(part, str) for part in pair)
        ):
            return None
    return [(name, value) for name, value in pairs]


def request_body(session: Any, kwargs: Mapping[str, Any]) -> tuple[bool, bytes | None]:
    """``(readable, body bytes)`` of the call's ``json=`` / ``data=`` arguments.

    Not readable: a file, an async iterator, ``FormData`` or a payload object, whose
    bytes exist only by consuming them, or arguments aiohttp itself rejects."""
    data, obj = kwargs.get("data"), kwargs.get("json")
    try:
        if obj is not None:
            if data is not None:
                return False, None
            to_bytes = getattr(session, "_json_serialize_bytes", None)
            if to_bytes is not None:
                return True, bytes(to_bytes(obj))
            to_text = getattr(session, "_json_serialize", None) or json.dumps
            return True, str(to_text(obj)).encode("utf-8")
        if data is None:
            return True, None
        if isinstance(data, (bytes, bytearray, memoryview)):
            return True, bytes(data)
        if isinstance(data, str):
            return True, data.encode("utf-8")
        pairs = _form_pairs(data)
        if pairs is not None:
            return True, urlencode(pairs).encode("ascii")
    except Exception:  # noqa: BLE001 -- aiohttp itself reports an unserialisable body
        return False, None
    return False, None


def is_websocket(kwargs: Mapping[str, Any]) -> bool:
    """The call is the handshake of ``ws_connect``: neither recorded nor served."""
    try:
        headers = kwargs.get("headers")
        return str(headers.get("Upgrade", "") if headers else "").lower() == "websocket"
    except Exception:  # noqa: BLE001 -- aiohttp itself reports bad headers
        return False


def is_empty_body(response: Any) -> bool:
    """aiohttp's stand-in reader for a response that has no body."""
    try:
        from aiohttp.streams import EmptyStreamReader

        return type(getattr(response, "content", None)) is EmptyStreamReader
    except Exception:  # noqa: BLE001
        # Without that reader class, the response is taken to have a body.
        return False


# ── the response ─────────────────────────────────────────────────────────────


def untappable_reason(response: Any, *, auto_decompress: bool) -> str | None:
    """Why the unread body of *response* cannot be copied as it is read, or ``None``."""
    try:
        from aiohttp.streams import StreamReader

        content = getattr(response, "content", None)
        if type(content) is not StreamReader:
            return "the response body could not be observed"
        if content._cursor:
            return "part of the response body was read before capture could copy it"
        encoding = str(response.headers.get("content-encoding", "")).strip().lower()
        if not auto_decompress and encoding not in ("", "identity"):
            return "the response body is read compressed (auto_decompress=False)"
    except Exception:  # noqa: BLE001 -- an unknown aiohttp layout loses the body only
        return "the response body could not be observed"
    return None


class _Tap:
    """One response body on its way to the workload: the bytes of each received chunk
    go to the ``_StreamState`` once, and the state is finished once."""

    def __init__(self, state: Any) -> None:
        self._state = state
        self._pending = bytearray()
        self._done = False

    def took(self, data: bytes, *, chunk_done: bool, drained: bool) -> None:
        if self._done:
            return
        self._pending += data
        if chunk_done:
            self._flush()
        if drained:
            self.finish(complete=True)

    def _flush(self) -> None:
        if self._pending:
            self._state.add(bytes(self._pending))
            self._pending.clear()

    def finish(self, complete: bool = False, error: BaseException | None = None) -> None:
        if self._done:
            return
        self._done = True
        self._flush()
        self._state.finish(complete=complete, error=error)


class _TappedBuffer(deque):  # type: ignore[type-arg]
    """The reader's chunk queue, carrying its tap (``StreamReader`` has ``__slots__``)."""

    tap: _Tap


@functools.lru_cache(maxsize=1)
def _tapped_reader(base: type) -> type:
    """``StreamReader`` reporting what each read takes. Every read method drains the
    buffer through ``_read_nowait_chunk``."""

    class _TappedStreamReader(base):  # type: ignore[misc]
        __slots__ = ()

        def _read_nowait_chunk(self, n: int) -> bytes:
            data: bytes = super()._read_nowait_chunk(n)
            tap = getattr(self._buffer, "tap", None)
            if tap is not None:
                tap.took(data, chunk_done=self._buffer_offset == 0, drained=self.at_eof())
            return data

        async def _wait(self, func_name: str) -> None:
            try:
                await super()._wait(func_name)
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # the body failed part-way: record why
                tap = getattr(self._buffer, "tap", None)
                if tap is not None:
                    tap.finish(error=exc)
                raise

    return _TappedStreamReader


def tap_response(response: Any, state: Any) -> None:
    """Copy *response*'s body to *state* as the workload reads it. The state is
    finished when the body is read to its end (complete), when the response is
    released or closed first (incomplete), or when it is garbage-collected first (not
    read).

    Call only when :func:`untappable_reason` returned ``None``."""
    from aiohttp.streams import StreamReader

    content = response.content
    tap = _Tap(state)
    buffer = _TappedBuffer(content._buffer)
    buffer.tap = tap
    content.__class__ = _tapped_reader(StreamReader)
    content._buffer = buffer

    reference = weakref.ref(response)
    response_type = type(response)

    def ending(method: str) -> Any:
        def end() -> Any:
            live = reference()
            if live is None:  # pragma: no cover -- called through the response itself
                return None
            error = live.content.exception()
            tap.finish(error=error)
            return getattr(response_type, method)(live)

        return end

    response.release = ending("release")
    response.close = ending("close")
    # A response collected without a release: the reader still holds why it broke.
    # Not at exit: a response still held then was not read (``end_open_reads``).
    weakref.finalize(
        response, lambda: tap.finish(error=content.exception() or ResponseNotRead())
    ).atexit = False

    def on_eof() -> None:
        if not buffer:  # everything had been read when the end arrived
            tap.finish(complete=True)

    content.on_eof(on_eof)
