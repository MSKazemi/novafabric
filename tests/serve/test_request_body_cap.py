"""``nova serve`` bounds request bodies (``NOVA_SERVE_MAX_BODY_BYTES``).

The routes are driven as raw ASGI calls, so a test controls the declared length
and the chunks, and can count how much of the body was read.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "test-token-1234567890abcdef"
MIB = 1024 * 1024
DEFAULT_CAP = 16 * MIB
QUERY = json.dumps({"q": json.dumps({"select": ["count()"]})}).encode()


def _app(tmp_path: Path) -> Any:
    (tmp_path / "runs").mkdir(exist_ok=True)
    return create_app(
        token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "r.db", static_dir=None
    )


def _post(
    app: Any, path: str, chunks: Iterator[bytes], *, declared: int | None = None
) -> tuple[int, bytes, int]:
    """``(status, response body, chunks read)`` for one POST."""
    headers = [
        (b"host", b"127.0.0.1:4321"),
        (b"authorization", f"Bearer {TOKEN}".encode()),
        (b"content-type", b"application/json"),
    ]
    if declared is None:
        headers.append((b"transfer-encoding", b"chunked"))
    else:
        headers.append((b"content-length", str(declared).encode()))
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "root_path": "",
        "headers": headers,
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 4321),
    }
    read = 0
    status = 0
    out = bytearray()
    pending = next(chunks, None)

    async def receive() -> dict[str, Any]:
        nonlocal read, pending
        if pending is None:
            return {"type": "http.disconnect"}
        chunk, pending = pending, next(chunks, None)
        read += 1
        return {"type": "http.request", "body": chunk, "more_body": pending is not None}

    async def send(message: dict[str, Any]) -> None:
        nonlocal status
        if message["type"] == "http.response.start":
            status = message["status"]
        elif message["type"] == "http.response.body":
            out.extend(message.get("body", b""))

    asyncio.run(app(scope, receive, send))
    return status, bytes(out), read


@pytest.fixture()
def small_cap(monkeypatch: pytest.MonkeyPatch) -> int:
    monkeypatch.setenv("NOVA_SERVE_MAX_BODY_BYTES", "1024")
    return 1024


def test_a_declared_length_over_the_cap_is_refused_unread(
    tmp_path: Path, small_cap: int
) -> None:
    status, body, read = _post(
        _app(tmp_path), "/api/query", iter([b"x" * 1025]), declared=1025
    )

    assert status == 413
    assert json.loads(body) == {"detail": "request body exceeds 1024 bytes"}
    assert read == 0


def test_a_chunked_body_is_not_read_past_the_cap(tmp_path: Path, small_cap: int) -> None:
    status, body, read = _post(_app(tmp_path), "/api/query", iter([b"x" * 512] * 100))

    assert status == 413
    assert json.loads(body) == {"detail": "request body exceeds 1024 bytes"}
    assert read == 3  # 1536 bytes: the first chunk past the cap is the last one read


@pytest.mark.parametrize("declared", [True, False], ids=["declared", "chunked"])
def test_a_body_of_exactly_the_cap_is_served(
    tmp_path: Path, small_cap: int, declared: bool
) -> None:
    padded = QUERY + b" " * (small_cap - len(QUERY))

    status, body, _ = _post(
        _app(tmp_path), "/api/query", iter([padded]), declared=small_cap if declared else None
    )

    assert status == 200, body


@pytest.mark.parametrize("value", [None, "not-a-number"], ids=["unset", "unparsable"])
def test_the_default_cap_is_16_mib(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv("NOVA_SERVE_MAX_BODY_BYTES", raising=False)
    else:
        monkeypatch.setenv("NOVA_SERVE_MAX_BODY_BYTES", value)
    app = _app(tmp_path)

    over, _, read = _post(app, "/api/query", iter([b"x"]), declared=DEFAULT_CAP + 1)
    within, _, _ = _post(app, "/api/query", iter([QUERY]), declared=len(QUERY))

    assert (over, read, within) == (413, 0, 200)


@pytest.mark.parametrize(
    ("path", "document"),
    [
        ("/api/otlp/v1/traces", b'{"resourceSpans": []}'),
        ("/api/otlp/v1/logs", b'{"resourceLogs": []}'),
    ],
    ids=["traces", "logs"],
)
def test_the_otlp_routes_keep_their_own_cap(
    tmp_path: Path, small_cap: int, path: str, document: bytes
) -> None:
    payload = document + b" " * (4 * small_cap)

    status, body, _ = _post(_app(tmp_path), path, iter([payload]), declared=len(payload))

    assert status == 200, body


def test_the_refusal_carries_the_security_headers(tmp_path: Path, small_cap: int) -> None:
    """The cap sits inside the host and header middleware, not in front of them."""
    from fastapi.testclient import TestClient  # noqa: PLC0415

    with TestClient(_app(tmp_path)) as client:
        refused = client.post(
            "/api/query", content=b"x" * 2048, headers={"host": "127.0.0.1:4321"}
        )
        foreign = client.post("/api/query", content=b"x" * 2048, headers={"host": "example.org"})

    assert refused.status_code == 413
    assert refused.headers["x-content-type-options"] == "nosniff"
    assert foreign.status_code == 403
