"""A legacy offset cursor outside a JSON integer range is a 400, not a 500.

``parse_cursor`` ran ``int()`` over the offset: ``Infinity`` raised
``OverflowError`` (uncaught, so a 500), and ``1e300`` or ``2**70`` passed
and then overflowed SQLite's 64-bit ``OFFSET`` bind, also a 500.
``int()`` also accepted ``"12"``, ``1.9`` and ``true``.
"""

from __future__ import annotations

import base64
from pathlib import Path

import pytest

from novafabric.server.pagination import (
    InvalidCursorError,
    encode_cursor,
    parse_cursor,
)


def _raw_cursor(payload: str) -> str:
    return base64.urlsafe_b64encode(payload.encode()).rstrip(b"=").decode()


@pytest.mark.parametrize(
    "payload",
    [
        '{"offset": Infinity}',
        '{"offset": -Infinity}',
        '{"offset": NaN}',
        '{"offset": 1e300}',
        '{"offset": 1180591620717411303424}',  # 2**70
        '{"offset": "12"}',
        '{"offset": 1.9}',
        '{"offset": true}',
        '{"offset": null}',
    ],
)
def test_an_offset_that_is_not_a_bounded_integer_is_refused(payload: str) -> None:
    with pytest.raises(InvalidCursorError):
        parse_cursor(_raw_cursor(payload))


@pytest.mark.parametrize("offset", [0, 1, 500, 2**62])
def test_server_written_offsets_still_parse(offset: int) -> None:
    parsed = parse_cursor(encode_cursor(offset))

    assert parsed.kind == "offset"
    assert parsed.offset == offset


def test_one_past_the_bound_is_refused() -> None:
    with pytest.raises(InvalidCursorError, match="out of range"):
        parse_cursor(encode_cursor(2**62 + 1))


@pytest.mark.parametrize(
    "payload", ['{"offset": Infinity}', '{"offset": 1180591620717411303424}']
)
def test_lineage_listing_answers_400_for_an_overflowing_offset(
    tmp_path: Path, payload: str
) -> None:
    pytest.importorskip("fastapi")
    pytest.importorskip("httpx")
    from fastapi.testclient import TestClient

    from novafabric.server.app import create_app
    from novafabric.server.config import PaginationConfig, ServerConfig

    cfg = ServerConfig(
        db_path=str(tmp_path / "test.db"),
        insecure_no_auth=True,
        pagination=PaginationConfig(legacy_offset_cursors=True),
    )
    client = TestClient(create_app(cfg), raise_server_exceptions=False)

    resp = client.get("/v0/lineage/nodes", params={"cursor": _raw_cursor(payload)})

    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["code"] == "invalid_cursor"
