"""``strip_query_token`` removes only the ``token`` parameter and keeps the rest byte for byte."""

from __future__ import annotations

import pytest

from novafabric.serve.app import strip_query_token


@pytest.mark.parametrize(
    ("raw", "expected", "found"),
    [
        (b"", b"", False),
        (b"limit=5", b"limit=5", False),
        (b"tokens=1&mytoken=2", b"tokens=1&mytoken=2", False),
        (b"token=abc", b"", True),
        (b"token=abc&limit=5", b"limit=5", True),
        (b"q=a%20b&token=x&x=%2B", b"q=a%20b&x=%2B", True),
        (b"t%6Fken=abc&limit=5", b"limit=5", True),  # percent-encoded key
        (b"token&limit=5", b"limit=5", True),  # no value
        (b"token=a&token=b", b"", True),  # repeated
        (b"ticket=t1&token=a", b"ticket=t1", True),
    ],
)
def test_strip_query_token(raw: bytes, expected: bytes, found: bool) -> None:
    assert strip_query_token(raw) == (expected, found)
