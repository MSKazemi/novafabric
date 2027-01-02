"""A reply the captured run stopped reading is not replayed as a whole one.

The generic-wire record holds what was read and says ``complete: false``. Replay
delivers that much and then fails the read as a broken connection would, through
each of the three transports it answers at.
"""

from __future__ import annotations

import asyncio
import io
from typing import Any

import httpx
import pytest
from urllib3.exceptions import ProtocolError
from urllib3.util.response import is_fp_closed

from novafabric.replay._dispatcher import _cut_urllib3_class
from novafabric.replay._wire_serve import WireResponse, httpx_response, served_response

PIECES = [b"data: one\n\n", b"data: two\n\n"]


def _record(**response: Any) -> dict[str, Any]:
    return {"extensions": {"io.novafabric.wire.response": {
        "status": 200, "reason": "OK", "headers": [["content-type", "text/event-stream"]],
        "chunks": [p.decode() for p in PIECES], **response,
    }}}


def _cut(chunks: list[bytes]) -> WireResponse:
    return WireResponse(200, "OK", [], chunks, streamed=True, complete=False)


def test_only_a_record_marked_incomplete_is_cut() -> None:
    assert served_response(_record(complete=False)).complete is False
    assert served_response(_record(complete=True)).complete is True
    assert served_response(_record()).complete is True


def test_a_cut_buffered_body_claims_no_length() -> None:
    served = served_response(_record(complete=False, streamed=False))

    assert "content-length" not in dict(served.framed_headers())


def test_httpx_delivers_what_was_read_and_then_fails() -> None:
    reply = httpx_response("httpx", _cut(PIECES), httpx.Request("POST", "http://x/y"))
    seen: list[bytes] = []

    with pytest.raises(httpx.RemoteProtocolError, match="stopped reading"):
        for chunk in reply.iter_raw():
            seen.append(chunk)

    assert b"".join(seen) == b"".join(PIECES)


def _urllib3(chunks: list[bytes]) -> Any:
    return _cut_urllib3_class(chunks, "stopped reading")(
        body=io.BytesIO(b"".join(chunks)), status=200, preload_content=False,
        request_method="POST", request_url="http://x/y",
    )


@pytest.mark.parametrize("amt", [4, 10240, None])
def test_urllib3_stream_delivers_what_was_read_and_then_fails(amt: int | None) -> None:
    reply = _urllib3(PIECES)
    seen: list[bytes] = []

    with pytest.raises(ProtocolError, match="stopped reading"):
        for chunk in reply.stream(amt):
            seen.append(chunk)

    assert b"".join(seen) == b"".join(PIECES)
    assert not is_fp_closed(reply._fp)


def test_urllib3_read_fills_the_amount_across_recorded_pieces() -> None:
    reply = _urllib3(PIECES)

    assert reply.read(16) == b"".join(PIECES)[:16]
    assert reply.read1() == PIECES[1][5:]
    with pytest.raises(ProtocolError):
        reply.read(1)


def test_urllib3_read_returns_what_is_left_when_asked_for_more() -> None:
    reply = _urllib3(PIECES)

    assert reply.read(10240) == b"".join(PIECES)
    with pytest.raises(ProtocolError):
        reply.read(10240)


@pytest.mark.parametrize("method", ["stream", "read1", "read"])
def test_urllib3_gives_back_a_character_that_straddled_a_read(method: str) -> None:
    body = b"a" * 15 + "é".encode() + b"b" * 15
    reply = _urllib3([body[:15], body[15:]])  # as recorded from two reads of 16

    if method == "stream":
        items = reply.stream(16)
        seen = [next(items), next(items)]
    else:
        seen = [getattr(reply, method)(16), getattr(reply, method)(16)]

    assert seen == [body[:16], body[16:]]


def test_urllib3_reading_everything_fails() -> None:
    with pytest.raises(ProtocolError):
        _urllib3(PIECES).read()
    with pytest.raises(ProtocolError):
        _urllib3([]).read(1)


def test_aiohttp_delivers_what_was_read_and_then_fails() -> None:
    aiohttp = pytest.importorskip("aiohttp")
    from aiohttp.streams import StreamReader

    from novafabric.replay._aiohttp_serve import _recorded_reader

    async def run() -> None:
        reader = _recorded_reader(StreamReader)(
            PIECES, 2**16, asyncio.get_running_loop(), "stopped reading")
        assert await reader.readline() == b"data: one\n"
        with pytest.raises(aiohttp.ClientPayloadError):
            await reader.read()

    asyncio.run(run())
