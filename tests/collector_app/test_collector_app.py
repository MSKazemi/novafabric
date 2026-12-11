from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from novafabric.collector_app.app import CapsuleIngestionRequest, create_collector_app

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _mock_accumulator(method: str = "ingest_capsule_events", return_val: int = 3) -> MagicMock:
    acc = MagicMock()
    getattr(acc, method)  # ensure attribute exists for hasattr check
    if method == "ingest_events":
        acc.ingest_events = MagicMock(return_value=return_val)
        del acc.ingest_capsule_events  # remove other method so hasattr picks right one
    else:
        acc.ingest_capsule_events = MagicMock(return_value=return_val)
        # Remove ingest_events so the fallback path is taken
        del acc.ingest_events
    return acc


@pytest.fixture(autouse=True)
def _collector_env(monkeypatch: pytest.MonkeyPatch) -> None:
    """No token (local mode) and tenant ``t`` unless a test says otherwise."""
    monkeypatch.delenv("NOVA_COLLECTOR_TOKEN", raising=False)
    monkeypatch.setenv("NOVA_COLLECTOR_TENANT", "t")


def _local(app: Any) -> TestClient:
    """A loopback caller: the only kind local mode (no token) serves."""
    return TestClient(app, client=("127.0.0.1", 50000), base_url="http://127.0.0.1:8090")


def _duckdb_accumulator() -> Any:
    acc = MagicMock(spec=["ingest_capsule_events"])
    acc.ingest_capsule_events = MagicMock(return_value=2)
    return acc


def _clickhouse_accumulator() -> Any:
    acc = MagicMock(spec=["ingest_events"])
    acc.ingest_events = MagicMock(return_value=5)
    return acc


# ---------------------------------------------------------------------------
# Health endpoint
# ---------------------------------------------------------------------------


def test_health_returns_ok() -> None:
    acc = _duckdb_accumulator()
    client = _local(create_collector_app(accumulator=acc))
    resp = client.get("/health")
    assert resp.status_code == 200
    assert resp.json() == {"status": "ok"}


# ---------------------------------------------------------------------------
# POST /capsule — local mode (no token, loopback caller)
# ---------------------------------------------------------------------------


def test_ingest_capsule_duckdb_accumulator(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVA_COLLECTOR_TENANT", "tenant-a")
    acc = _duckdb_accumulator()
    client = _local(create_collector_app(accumulator=acc))
    payload = {
        "capsule_id": "cap-001",
        "tenant_id": "tenant-a",
        "events": [{"event_type": "llm_call"}, {"event_type": "tool_call"}],
    }
    resp = client.post("/capsule", json=payload)
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    assert resp.json()["ingested"] == 2
    acc.ingest_capsule_events.assert_called_once()
    enriched = acc.ingest_capsule_events.call_args[0][0]
    assert all(e["run_id"] == "cap-001" for e in enriched)
    assert all(e["tenant"] == "tenant-a" for e in enriched)


def test_ingest_capsule_clickhouse_accumulator(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVA_COLLECTOR_TENANT", "tenant-b")
    acc = _clickhouse_accumulator()
    client = _local(create_collector_app(accumulator=acc))
    payload = {
        "capsule_id": "cap-002",
        "tenant_id": "tenant-b",
        "events": [{"event_type": "e1"}, {"event_type": "e2"}, {"event_type": "e3"}],
    }
    resp = client.post("/capsule", json=payload)
    assert resp.status_code == 200
    assert resp.json()["ok"] is True
    acc.ingest_events.assert_called_once()


def test_ingest_capsule_empty_events() -> None:
    acc = _duckdb_accumulator()
    acc.ingest_capsule_events.return_value = 0
    client = _local(create_collector_app(accumulator=acc))
    payload = {"capsule_id": "cap-003", "tenant_id": "t", "events": []}
    resp = client.post("/capsule", json=payload)
    assert resp.status_code == 200
    assert resp.json()["ingested"] == 0


def test_ingest_capsule_existing_run_id_not_overwritten() -> None:
    """Events that already have run_id set keep their own value."""
    acc = _duckdb_accumulator()
    client = _local(create_collector_app(accumulator=acc))
    payload = {
        "capsule_id": "cap-from-body",
        "tenant_id": "t",
        "events": [{"event_type": "x", "run_id": "pre-existing-id"}],
    }
    resp = client.post("/capsule", json=payload)
    assert resp.status_code == 200
    enriched = acc.ingest_capsule_events.call_args[0][0]
    assert enriched[0]["run_id"] == "pre-existing-id"


# ---------------------------------------------------------------------------
# Auth — NOVA_COLLECTOR_TOKEN
# ---------------------------------------------------------------------------


def test_auth_valid_token_accepted(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVA_COLLECTOR_TOKEN", "secret-token")
    acc = _duckdb_accumulator()
    client = _local(create_collector_app(accumulator=acc))
    payload = {"capsule_id": "c", "tenant_id": "t", "events": []}
    resp = client.post(
        "/capsule",
        json=payload,
        headers={"X-Nova-Token": "secret-token"},
    )
    assert resp.status_code == 200


def test_auth_missing_token_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVA_COLLECTOR_TOKEN", "secret-token")
    acc = _duckdb_accumulator()
    client = _local(create_collector_app(accumulator=acc))
    payload = {"capsule_id": "c", "tenant_id": "t", "events": []}
    resp = client.post("/capsule", json=payload)
    assert resp.status_code == 401


def test_auth_wrong_token_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVA_COLLECTOR_TOKEN", "secret-token")
    acc = _duckdb_accumulator()
    client = _local(create_collector_app(accumulator=acc))
    payload = {"capsule_id": "c", "tenant_id": "t", "events": []}
    resp = client.post(
        "/capsule",
        json=payload,
        headers={"X-Nova-Token": "wrong"},
    )
    assert resp.status_code == 401


def test_local_mode_serves_loopback_when_no_token_env(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No token = local mode: loopback is served (remote callers: see *_auth.py)."""
    monkeypatch.delenv("NOVA_COLLECTOR_TOKEN", raising=False)
    acc = _duckdb_accumulator()
    client = _local(create_collector_app(accumulator=acc))
    payload = {"capsule_id": "c", "tenant_id": "t", "events": [{"event_type": "x"}]}
    resp = client.post("/capsule", json=payload)
    assert resp.status_code == 200


# ---------------------------------------------------------------------------
# CapsuleIngestionRequest model
# ---------------------------------------------------------------------------


def test_capsule_ingestion_request_model() -> None:
    req = CapsuleIngestionRequest(
        capsule_id="abc",
        tenant_id="t",
        events=[{"event_type": "a"}],
    )
    assert req.capsule_id == "abc"
    assert len(req.events) == 1


def test_post_capsule_invalid_body_returns_422() -> None:
    acc = _duckdb_accumulator()
    client = _local(create_collector_app(accumulator=acc))
    resp = client.post("/capsule", json={"bad": "payload"})
    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# _default_accumulator — env-based selection (import-path smoke test)
# ---------------------------------------------------------------------------


def test_default_accumulator_uses_duckdb_when_no_clickhouse_url(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("NOVA_CLICKHOUSE_URL", raising=False)
    from novafabric.collector_app.app import _default_accumulator

    acc = _default_accumulator()
    assert hasattr(acc, "ingest_capsule_events")


def test_default_accumulator_refuses_when_clickhouse_not_installed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Owner decision A24: a configured ClickHouse sink that cannot be used is an error.

    The factory used to fall back to an in-memory DuckDB and answer 200, so every
    event meant for ClickHouse was lost on restart.
    """
    from novafabric.collector_app.app import (
        ClickHouseNotInstalledError,
        _default_accumulator,
    )
    from novafabric.evidence_fabric import clickhouse_accumulator

    monkeypatch.setenv("NOVA_CLICKHOUSE_URL", "clickhouse://localhost:9000")
    # Simulate clickhouse-connect not installed (the accumulator's own import gate).
    monkeypatch.setattr(clickhouse_accumulator, "_CH_AVAILABLE", False)

    with pytest.raises(ClickHouseNotInstalledError, match=r"novafabric\[clickhouse\]") as info:
        _default_accumulator()
    assert "NOVA_CLICKHOUSE_URL" in str(info.value)
    assert isinstance(info.value.__cause__, ImportError)


def test_create_collector_app_refuses_to_start_without_clickhouse_connect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from novafabric.collector_app.app import ClickHouseNotInstalledError
    from novafabric.evidence_fabric import clickhouse_accumulator

    monkeypatch.setenv("NOVA_CLICKHOUSE_URL", "http://clickhouse:8123")
    monkeypatch.setattr(clickhouse_accumulator, "_CH_AVAILABLE", False)

    with pytest.raises(ClickHouseNotInstalledError):
        create_collector_app()


def test_an_injected_accumulator_needs_no_clickhouse_connect(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The refusal is about the env-selected sink only; a caller-supplied one is used as is."""
    from novafabric.evidence_fabric import clickhouse_accumulator

    monkeypatch.setenv("NOVA_CLICKHOUSE_URL", "http://clickhouse:8123")
    monkeypatch.setattr(clickhouse_accumulator, "_CH_AVAILABLE", False)
    acc = _mock_accumulator()

    app = create_collector_app(accumulator=acc)

    assert app is not None


def test_empty_clickhouse_url_keeps_the_in_memory_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """An empty value is "not configured", as before: no refusal, DuckDB in memory."""
    from novafabric.collector_app.app import _default_accumulator
    from novafabric.evidence_fabric import clickhouse_accumulator
    from novafabric.evidence_fabric.duckdb_accumulator import DuckDBAccumulator

    monkeypatch.setenv("NOVA_CLICKHOUSE_URL", "")
    monkeypatch.setattr(clickhouse_accumulator, "_CH_AVAILABLE", False)

    assert isinstance(_default_accumulator(), DuckDBAccumulator)
