"""``POST /capsule`` authenticates the caller before it reads the body, and reads it bounded.

The defect: the body was a bound FastAPI parameter, and FastAPI reads and JSON-parses a
bound body *before* it runs any dependency -- the auth check included. So a caller with
no token could make the collector buffer and parse a body of any size (there was no
cap at all), and a malformed one came back as ``422`` instead of ``401``/``403``. The
route now authenticates first, then reads at most ``MAX_BODY_BYTES`` (``413`` past it),
and validates the body with the same answers a bound parameter gave.

The ASGI tests drive the app directly with a ``receive`` that counts the chunks it
hands out, so "the body was not read" is observed, not inferred.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from novafabric.collector_app.app import MAX_BODY_BYTES, create_collector_app

TOKEN = "collector-token-0123456789"
REMOTE = ("10.1.2.3", 50000)
CHUNK = 1024 * 1024


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NOVA_COLLECTOR_TOKEN", raising=False)
    monkeypatch.delenv("NOVA_COLLECTOR_TENANT", raising=False)


def _acc() -> Any:
    acc = MagicMock(spec=["ingest_capsule_events"])
    acc.ingest_capsule_events = MagicMock(return_value=1)
    return acc


def _payload() -> dict[str, Any]:
    return {"capsule_id": "cap-1", "events": [{"event_type": "llm_call"}]}


def _asgi_post(
    app: Any,
    *,
    headers: dict[str, str],
    chunk: bytes,
    max_chunks: int,
    client: tuple[str, int] = REMOTE,
) -> tuple[int, int, bytes]:
    """POST /capsule over raw ASGI. Returns ``(status, chunks_read, response_body)``.

    ``receive`` hands out *chunk* up to *max_chunks* times (``more_body`` until the
    last), so a handler that reads the whole stream terminates, and the count shows
    how much of it was read.
    """
    served = 0
    sent: list[dict[str, Any]] = []

    async def receive() -> dict[str, Any]:
        nonlocal served
        served += 1
        return {"type": "http.request", "body": chunk, "more_body": served < max_chunks}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/capsule",
        "raw_path": b"/capsule",
        "query_string": b"",
        "root_path": "",
        "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
        "client": client,
        "server": ("10.0.0.1", 8090),
    }
    asyncio.run(app(scope, receive, send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return start["status"], served, body


# ── authentication happens before any byte of the body is read ───────────────


def test_a_caller_without_the_token_is_refused_before_the_body_is_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The attack: no token, a 1 GB body. It used to be read (and parsed) in full."""
    monkeypatch.setenv("NOVA_COLLECTOR_TOKEN", TOKEN)
    acc = _acc()
    status, chunks_read, _ = _asgi_post(
        create_collector_app(accumulator=acc),
        headers={"host": "collector:8090", "content-type": "application/json",
                 "content-length": str(1024 * CHUNK)},
        chunk=b"x" * CHUNK,
        max_chunks=1024,
    )
    assert status == 401
    assert chunks_read == 0, "the body must not be read for an unauthenticated caller"
    acc.ingest_capsule_events.assert_not_called()


def test_a_remote_caller_in_local_mode_is_refused_before_the_body_is_read() -> None:
    acc = _acc()
    status, chunks_read, _ = _asgi_post(
        create_collector_app(accumulator=acc),
        headers={"host": "collector:8090", "content-type": "application/json"},
        chunk=b"x" * CHUNK,
        max_chunks=64,
    )
    assert status == 403
    assert chunks_read == 0
    acc.ingest_capsule_events.assert_not_called()


@pytest.mark.parametrize("body", [b"{not json", b"\x80\x81\x82\x83", b"[]"])
def test_an_unauthenticated_malformed_body_gets_401_not_a_parse_error(
    monkeypatch: pytest.MonkeyPatch, body: bytes
) -> None:
    """A malformed body used to answer 422 before auth ran: auth now answers first."""
    monkeypatch.setenv("NOVA_COLLECTOR_TOKEN", TOKEN)
    client = TestClient(create_collector_app(accumulator=_acc()), client=REMOTE)
    resp = client.post("/capsule", content=body, headers={"Content-Type": "application/json"})
    assert resp.status_code == 401, resp.text


# ── the body is bounded ──────────────────────────────────────────────────────


def test_a_declared_length_over_the_cap_is_refused_without_reading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NOVA_COLLECTOR_TOKEN", TOKEN)
    acc = _acc()
    status, chunks_read, body = _asgi_post(
        create_collector_app(accumulator=acc),
        headers={"host": "collector:8090", "content-type": "application/json",
                 "x-nova-token": TOKEN, "content-length": str(MAX_BODY_BYTES + 1)},
        chunk=b"x" * CHUNK,
        max_chunks=32,
    )
    assert status == 413
    assert chunks_read == 0
    assert str(MAX_BODY_BYTES) in json.loads(body)["detail"]
    acc.ingest_capsule_events.assert_not_called()


def test_a_streamed_body_over_the_cap_is_cut_off_at_the_cap(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No Content-Length (chunked): the running count stops the read one chunk past the cap."""
    monkeypatch.setenv("NOVA_COLLECTOR_TOKEN", TOKEN)
    acc = _acc()
    total_chunks = MAX_BODY_BYTES // CHUNK + 16
    status, chunks_read, _ = _asgi_post(
        create_collector_app(accumulator=acc),
        headers={"host": "collector:8090", "content-type": "application/json",
                 "x-nova-token": TOKEN},
        chunk=b"x" * CHUNK,
        max_chunks=total_chunks,
    )
    assert status == 413
    assert chunks_read == MAX_BODY_BYTES // CHUNK + 1 < total_chunks
    acc.ingest_capsule_events.assert_not_called()


def test_an_authenticated_body_under_the_cap_is_ingested(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NOVA_COLLECTOR_TOKEN", TOKEN)
    acc = _acc()
    raw = json.dumps(_payload()).encode()
    status, chunks_read, body = _asgi_post(
        create_collector_app(accumulator=acc),
        headers={"host": "collector:8090", "content-type": "application/json",
                 "x-nova-token": TOKEN, "content-length": str(len(raw))},
        chunk=raw,
        max_chunks=1,
    )
    assert status == 200, body
    assert chunks_read == 1
    assert json.loads(body) == {"ok": True, "ingested": 1}
    acc.ingest_capsule_events.assert_called_once()


# ── the body is validated exactly as a bound parameter was ────────────────────


def _local_client(acc: Any) -> TestClient:
    return TestClient(
        create_collector_app(accumulator=acc),
        client=("127.0.0.1", 50000),
        base_url="http://127.0.0.1:8090",
    )


@pytest.mark.parametrize("content_type", ["text/plain", "application/x-www-form-urlencoded", None])
def test_a_body_without_a_json_content_type_is_not_parsed(content_type: str | None) -> None:
    """A browser page can POST text/plain cross-origin with no CORS preflight; in local
    mode that request comes from loopback with a localhost Host. It must stay a 422."""
    acc = _acc()
    headers = {} if content_type is None else {"Content-Type": content_type}
    resp = _local_client(acc).post("/capsule", content=json.dumps(_payload()), headers=headers)
    assert resp.status_code == 422, resp.text
    assert resp.json()["detail"][0]["loc"] == ["body"]
    acc.ingest_capsule_events.assert_not_called()


@pytest.mark.parametrize(
    "content_type", ["application/json", "application/json; charset=utf-8", "application/vnd.nova+json"]
)
def test_a_json_content_type_is_parsed(content_type: str) -> None:
    acc = _acc()
    resp = _local_client(acc).post(
        "/capsule", content=json.dumps(_payload()), headers={"Content-Type": content_type}
    )
    assert resp.status_code == 200, resp.text
    acc.ingest_capsule_events.assert_called_once()


def test_an_empty_body_is_a_missing_body() -> None:
    acc = _acc()
    resp = _local_client(acc).post("/capsule", headers={"Content-Type": "application/json"})
    assert resp.status_code == 422
    assert resp.json()["detail"][0]["type"] == "missing"
    assert resp.json()["detail"][0]["loc"] == ["body"]
    acc.ingest_capsule_events.assert_not_called()


def test_invalid_json_from_an_authenticated_caller_is_a_json_error() -> None:
    acc = _acc()
    resp = _local_client(acc).post(
        "/capsule", content=b'{"capsule_id": ', headers={"Content-Type": "application/json"}
    )
    assert resp.status_code == 422
    assert resp.json()["detail"][0]["type"] == "json_invalid"
    assert resp.json()["detail"][0]["loc"][0] == "body"
    acc.ingest_capsule_events.assert_not_called()


def test_bytes_that_are_not_text_are_a_400() -> None:
    acc = _acc()
    resp = _local_client(acc).post(
        "/capsule", content=b"\x80\x81\x82\x83", headers={"Content-Type": "application/json"}
    )
    assert resp.status_code == 400, resp.text
    acc.ingest_capsule_events.assert_not_called()


def test_the_openapi_document_still_describes_the_request_body() -> None:
    """The model is no longer a parameter; the schema must not disappear with it."""
    spec = create_collector_app(accumulator=_acc()).openapi()
    body = spec["paths"]["/capsule"]["post"]["requestBody"]
    assert body["required"] is True
    schema = body["content"]["application/json"]["schema"]
    assert {"capsule_id", "events"} <= set(schema["properties"])
    assert "event_type" in schema["properties"]["events"]["items"]["properties"]
