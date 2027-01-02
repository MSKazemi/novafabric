"""Serving a recorded generic-wire call over ``aiohttp`` (ADR-0324, experimental).

Mocked replay patches ``ClientSession._request``, the method every request of a session
goes through, and answers a claimed request with a ``ClientResponse`` built from the
record: no connector is asked, so nothing is resolved or connected. The request is
matched by the serving code of the other transports (``MockModelDispatcher._serve_wire``)
and the record is validated there (``_wire_serve``). Trace configs and client
middlewares do not run for a served call.

The body arrives one recorded chunk per read, so a streamed response is read as a
stream. ``aiohttp`` is imported only inside functions: it is not a dependency.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
from collections import deque
from collections.abc import Mapping
from types import SimpleNamespace
from typing import Any

from novafabric.replay._wire_serve import WireResponse

#: The method mocked replay patches: (module, class, attribute).
SERVED_AIOHTTP_SURFACE: tuple[str, str, str] = ("aiohttp", "ClientSession", "_request")


class _NoConnection:
    """What a ``StreamReader`` asks of its protocol; there is no socket to pause."""

    connected = True

    def pause_reading(self) -> None:
        return None

    def resume_reading(self, resume_parser: bool = True) -> None:
        return None


@functools.lru_cache(maxsize=1)
def _recorded_reader(base: type) -> type:
    """A ``StreamReader`` fed the next recorded chunk each time a read would wait."""

    class _RecordedStreamReader(base):  # type: ignore[misc]
        __slots__ = ("_nf_pending", "_nf_cut")

        def __init__(
            self, chunks: list[bytes], limit: int, loop: Any, cut: str | None = None,
        ) -> None:
            super().__init__(_NoConnection(), limit, loop=loop)
            self._nf_pending = deque(chunk for chunk in chunks if chunk)
            #: Set for a body that is only the start of the reply: it never ends.
            self._nf_cut = cut
            if self._nf_pending or cut is None:
                self._nf_feed()

        def _nf_feed(self) -> None:
            if self._nf_pending:
                self.feed_data(self._nf_pending.popleft())
            elif self._nf_cut is not None:
                from aiohttp import ClientPayloadError

                raise ClientPayloadError(self._nf_cut)
            if not self._nf_pending and not self._eof and self._nf_cut is None:
                self.feed_eof()

        async def _wait(self, func_name: str) -> None:
            self._nf_feed()

        async def wait_eof(self) -> None:
            while not self._eof:
                self._nf_feed()

    return _RecordedStreamReader


async def served_client_response(
    session: Any, method: str, url: str, served: WireResponse, kwargs: Mapping[str, Any],
) -> Any:
    """The ``ClientResponse`` for a served call: the recorded status, reason,
    allowlisted headers and body. ``raise_for_status`` applies as for a live one."""
    from aiohttp import HttpVersion11
    from aiohttp.client_reqrep import RequestInfo
    from aiohttp.helpers import TimerNoop
    from aiohttp.streams import StreamReader
    from multidict import CIMultiDict, CIMultiDictProxy
    from yarl import URL

    loop = asyncio.get_running_loop()
    target = URL(url)
    method = method.upper()
    sent = CIMultiDictProxy(CIMultiDict(session._prepare_headers(kwargs.get("headers"))))
    response_class = session._response_class
    arguments: dict[str, Any] = {
        "writer": None, "continue100": None, "timer": TimerNoop(),
        "request_info": RequestInfo(target, method, sent, target), "traces": [],
        "loop": loop, "session": session,
    }
    if "stream_writer" in inspect.signature(response_class.__init__).parameters:
        arguments["stream_writer"] = SimpleNamespace(output_size=0)
    response = response_class(method, target, **arguments)

    headers = served.framed_headers()
    response._closed = False
    response.version = HttpVersion11
    response.status = served.status
    response.reason = served.reason
    response._headers = CIMultiDictProxy(CIMultiDict(headers))
    response._raw_headers = tuple(
        (name.encode("latin-1", "replace"), value.encode("latin-1", "replace"))
        for name, value in headers
    )
    limit = getattr(session, "_read_bufsize", 2**16)
    cut = None if served.complete else served.cut_reason
    response.content = _recorded_reader(StreamReader)(served.chunks, limit, loop, cut)

    check = kwargs.get("raise_for_status")
    if check is None:
        check = getattr(session, "_raise_for_status", None)
    if callable(check):
        pending: Any = check(response)  # aiohttp's contract: an async callable
        await pending
    elif check:
        response.raise_for_status()
    return response
