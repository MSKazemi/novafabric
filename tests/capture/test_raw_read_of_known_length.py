"""A reply read to its ``content-length`` is recorded as read whole.

``while not response.raw.isclosed(): response.raw.read(n)`` stops at the read that takes
the last byte, so no empty read follows to mark the end. Recorded as incomplete, the
reply would fail in mocked replay although the captured run had all of it.
"""

from __future__ import annotations

import gzip
import io
from typing import Any

import pytest
from urllib3 import HTTPResponse

from novafabric.capture.hooks._urllib3 import _shadow_body_reads

BODY = b'{"answer": "forty-two, and some more to fill a few reads"}'


def _tapped(wire: bytes, **headers: str) -> tuple[HTTPResponse, bytearray, list[bool]]:
    response = HTTPResponse(
        body=io.BytesIO(wire), headers={"content-length": str(len(wire)), **headers},
        status=200, preload_content=False, request_method="POST",
    )
    copied = bytearray()
    ends: list[bool] = []

    def finish(*, complete: bool, error: Any = None) -> None:
        ends.append(complete)

    assert _shadow_body_reads(response, copied.extend, finish)
    return response, copied, ends


@pytest.mark.parametrize("method", ["read", "read1"])
def test_the_read_that_takes_the_last_byte_ends_the_reply(method: str) -> None:
    response, copied, ends = _tapped(BODY)

    getattr(response, method)(16)
    assert ends == []
    while response.length_remaining:
        getattr(response, method)(16)

    assert bytes(copied) == BODY
    assert ends[:1] == [True]


def test_decoded_bytes_still_held_are_not_the_end() -> None:
    wire = gzip.compress(b"x" * 4096)
    response, copied, ends = _tapped(wire, **{"content-encoding": "gzip"})

    response.read(16)  # all of the body arrives; most of what it decodes to does not
    assert ends == []
    while response.read(1024):
        pass

    assert bytes(copied) == b"x" * 4096
    assert ends[:1] == [True]


def test_a_stream_left_after_its_only_chunk_is_not_read_whole() -> None:
    """``stream()`` hands out one chunk that holds the whole body; the caller may stop in it."""
    response, copied, ends = _tapped(BODY)

    chunks = response.stream(65536)
    assert next(chunks) == BODY
    assert ends == []

    assert list(chunks) == []
    assert bytes(copied) == BODY
    assert ends[:1] == [True]
