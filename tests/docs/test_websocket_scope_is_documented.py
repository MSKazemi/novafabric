"""The docs say what the two WebSockets check: a token that holds ``read``.

The behaviour is pinned in ``tests/serve/test_stream_auth.py``. Two pages once said
that the WebSockets skip the scope check, and that only the server token opens one
from a header; an operator who believes that hands out the wrong credential.
"""

from __future__ import annotations

from pathlib import Path

import pytest

DOCS = Path(__file__).resolve().parents[2] / "docs"


@pytest.mark.parametrize(
    ("page", "stale"),
    [
        ("dashboard.md", "check host and token only, not scope"),
        ("api-reference.md", "the server token (`.serve-token`) as `Authorization: Bearer`"),
        ("api-reference.md", "(for a WebSocket, the server token)"),
        ("api-reference.md", "it cannot open a WebSocket"),
    ],
)
def test_a_page_does_not_say_a_websocket_skips_the_scope(page: str, stale: str) -> None:
    assert stale not in (DOCS / page).read_text(encoding="utf-8")


@pytest.mark.parametrize("page", ["dashboard.md", "api-reference.md"])
def test_a_page_says_a_websocket_needs_read(page: str) -> None:
    text = " ".join((DOCS / page).read_text(encoding="utf-8").split())
    assert "a token that holds `read` or more" in text
