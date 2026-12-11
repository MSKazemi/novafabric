"""GET /v0/webhooks/{id}/deliveries parses its cursor strictly (ADR-0206).

The route used the lenient legacy decoder: a corrupt cursor restarted at
offset 0, and a negative offset (``{"offset": -1}``) returned the log's tail
with a ``next_cursor`` that skipped every earlier row.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server import webhooks as store  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402
from novafabric.server.pagination import encode_cursor, encode_keyset_cursor  # noqa: E402

TEST_TOKEN = "test-local-token-deliveries-cursor"
URL = "https://hooks.example.com/nova"
HEADERS = {"Authorization": f"Bearer {TEST_TOKEN}"}


@pytest.fixture(autouse=True)
def _tmp_audit_log(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))


def _client() -> TestClient:
    return TestClient(create_app(ServerConfig(local_token=TEST_TOKEN)), raise_server_exceptions=False)


def _raw_cursor(obj: object) -> str:
    return base64.urlsafe_b64encode(json.dumps(obj).encode()).rstrip(b"=").decode()


def _hook_with_deliveries(client: TestClient, n: int) -> str:
    hook_id = client.post("/v0/webhooks", json={"url": URL}, headers=HEADERS).json()[
        "webhook"
    ]["hook_id"]
    for i in range(n):
        store.insert_delivery(
            hook_id, event_id=f"evt-{i}", event_type="capsule.ingested", payload="{}"
        )
    return str(hook_id)


@pytest.mark.parametrize(
    "cursor",
    [
        "!!!not-base64!!!",
        _raw_cursor(["not", "an", "object"]),
        _raw_cursor({"offset": -1}),
        _raw_cursor({"offset": "x"}),
        _raw_cursor({"neither": 1}),
    ],
)
def test_a_bad_cursor_is_a_400(cursor: str) -> None:
    client = _client()
    hook_id = _hook_with_deliveries(client, 3)
    resp = client.get(
        f"/v0/webhooks/{hook_id}/deliveries", params={"cursor": cursor}, headers=HEADERS
    )
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["code"] == "invalid_cursor"


def test_a_keyset_cursor_from_another_listing_is_a_400() -> None:
    client = _client()
    hook_id = _hook_with_deliveries(client, 1)
    resp = client.get(
        f"/v0/webhooks/{hook_id}/deliveries",
        params={"cursor": encode_keyset_cursor("2026-01-01T00:00:00Z", "abc")},
        headers=HEADERS,
    )
    assert resp.status_code == 400
    assert resp.json()["error"]["code"] == "invalid_cursor"


def test_paging_with_returned_cursors_visits_every_row_once() -> None:
    client = _client()
    hook_id = _hook_with_deliveries(client, 5)
    seen: list[str] = []
    cursor: str | None = None
    for _ in range(10):  # bounded: 5 rows at limit 2 is 3 pages
        params: dict[str, str | int] = {"limit": 2}
        if cursor is not None:
            params["cursor"] = cursor
        resp = client.get(f"/v0/webhooks/{hook_id}/deliveries", params=params, headers=HEADERS)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["total"] == 5
        seen.extend(d["delivery_id"] for d in body["deliveries"])
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert len(seen) == 5
    assert len(set(seen)) == 5


def test_an_offset_cursor_past_the_end_is_an_empty_page() -> None:
    client = _client()
    hook_id = _hook_with_deliveries(client, 2)
    resp = client.get(
        f"/v0/webhooks/{hook_id}/deliveries",
        params={"cursor": encode_cursor(50)},
        headers=HEADERS,
    )
    assert resp.status_code == 200
    assert resp.json() == {"deliveries": [], "next_cursor": None, "total": 2}


def test_no_cursor_is_the_first_page() -> None:
    client = _client()
    hook_id = _hook_with_deliveries(client, 1)
    resp = client.get(f"/v0/webhooks/{hook_id}/deliveries", headers=HEADERS)
    assert resp.status_code == 200
    assert len(resp.json()["deliveries"]) == 1
