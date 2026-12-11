"""GET /v0/usage parses its cursor strictly (ADR-0206).

The route used the lenient legacy decoder: a corrupt cursor restarted at page
one, and ``{"offset": -1}`` returned the tail with a ``next_cursor`` that
skipped every earlier workspace row.
"""

from __future__ import annotations

import base64
import json
from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server import usage  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import RateLimitsConfig, ServerConfig  # noqa: E402
from novafabric.server.pagination import encode_cursor, encode_keyset_cursor  # noqa: E402
from novafabric.server.usage import METRIC_CAPSULES, LedgerEntry  # noqa: E402


@pytest.fixture
def db_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    db = tmp_path / "usage-cursor.db"
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(db))
    cdir = tmp_path / "capsules"
    cdir.mkdir()
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(cdir))
    return db


def _client(db_path: Path) -> TestClient:
    cfg = ServerConfig(
        db_path=str(db_path),
        insecure_no_auth=True,  # ADR-0184 opt-out: anonymous admin for tests
        rate_limits=RateLimitsConfig(enabled=True),
    )
    return TestClient(create_app(cfg), raise_server_exceptions=False)


def _seed(db_path: Path, workspaces: tuple[str, ...]) -> None:
    for i, ws in enumerate(workspaces):
        usage.record_entries(
            [
                LedgerEntry(
                    metric=METRIC_CAPSULES,
                    amount=i + 1,
                    ref=None,
                    workspace=ws,
                    org="default",
                    attribution="default",
                    actor="test",
                )
            ],
            db_path=db_path,
        )


def _raw(obj: object) -> str:
    return base64.urlsafe_b64encode(json.dumps(obj).encode()).rstrip(b"=").decode()


@pytest.mark.parametrize(
    "cursor",
    [
        "!!!not-base64!!!",
        _raw([1, 2]),
        _raw({"offset": -1}),
        _raw({"offset": "x"}),
        _raw({"neither": 1}),
        encode_keyset_cursor("2026-01-01T00:00:00Z", "abc"),
    ],
)
def test_a_bad_or_foreign_cursor_is_a_400(db_path: Path, cursor: str) -> None:
    _seed(db_path, ("alpha", "beta", "gamma"))
    resp = _client(db_path).get("/v0/usage", params={"cursor": cursor})
    assert resp.status_code == 400, resp.text
    assert resp.json()["error"]["code"] == "invalid_cursor"


def test_paging_with_returned_cursors_visits_every_workspace_once(db_path: Path) -> None:
    _seed(db_path, ("alpha", "beta", "gamma", "delta", "epsilon"))
    client = _client(db_path)
    seen: list[str] = []
    cursor: str | None = None
    for _ in range(10):  # bounded: 5 rows at limit 2 is 3 pages
        params: dict[str, str | int] = {"limit": 2}
        if cursor is not None:
            params["cursor"] = cursor
        resp = client.get("/v0/usage", params=params)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        seen.extend(w["workspace"] for w in body["workspaces"])
        cursor = body["next_cursor"]
        if cursor is None:
            break
    assert sorted(seen) == ["alpha", "beta", "delta", "epsilon", "gamma"]


def test_an_offset_past_the_end_is_an_empty_page(db_path: Path) -> None:
    _seed(db_path, ("alpha",))
    resp = _client(db_path).get("/v0/usage", params={"cursor": encode_cursor(99)})
    assert resp.status_code == 200
    body = resp.json()
    assert body["workspaces"] == []
    assert body["next_cursor"] is None


def test_no_cursor_is_the_first_page(db_path: Path) -> None:
    _seed(db_path, ("alpha", "beta"))
    resp = _client(db_path).get("/v0/usage")
    assert resp.status_code == 200
    assert sorted(w["workspace"] for w in resp.json()["workspaces"]) == ["alpha", "beta"]
