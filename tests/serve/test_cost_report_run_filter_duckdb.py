"""``/api/cost/report?run_id=`` counts only that run when DuckDB answers."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

pytest.importorskip("duckdb")

from novafabric.evidence_fabric.duckdb_accumulator import (  # noqa: E402
    DuckDBAccumulator,
)
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.delenv("NOVA_CLICKHOUSE_URL", raising=False)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    db = tmp_path / "evidence.duckdb"
    monkeypatch.setenv("NOVA_EVIDENCE_DUCKDB_PATH", str(db))
    with DuckDBAccumulator(db) as acc:
        acc.ingest_capsule_events(
            [
                {
                    "run_id": run,
                    "event_type": "model_call",
                    "tenant": "default",
                    "model": "gpt-4o",
                    "tokens_in": tokens,
                    "tokens_out": 0,
                }
                for run, tokens in (("run-a", 1000), ("run-b", 3000))
            ]
        )
    capsules = tmp_path / "capsules"
    capsules.mkdir()
    app = create_app(
        token=TOKEN,
        capsule_dir=capsules,
        db_path=tmp_path / "registry.db",
        static_dir=None,
    )
    with TestClient(app) as c:
        yield c


def _report(client: TestClient, query: str) -> dict[str, Any]:
    res = client.get(f"/api/cost/report{query}", headers=HEADERS)
    assert res.status_code == 200
    body: dict[str, Any] = res.json()
    return body


@pytest.mark.parametrize(("query", "tokens"), [("", 4000), ("?run_id=", 4000), ("?run_id=run-a", 1000)])
def test_only_the_requested_run_is_counted(
    client: TestClient, query: str, tokens: int
) -> None:
    body = _report(client, query)
    assert body["backend"] == "duckdb"
    assert body["totals"]["input_tokens"] == tokens


def test_a_run_duckdb_does_not_hold_gets_no_other_runs_cost(client: TestClient) -> None:
    body = _report(client, "?run_id=run-z")
    assert body["backend"] == "capsules"
    assert body["by_model"] == []


def test_calls_of_an_unknown_tenant_are_named_and_not_added(
    client: TestClient, tmp_path: Path
) -> None:
    before = _report(client, "")
    assert "unknown_tenant_calls" not in before["aggregate"]["notes"]
    envelope = {
        "run_id": "run-c",
        "event_type": "ModelCallCompleted",
        "tenant_id": None,
        "started_at": datetime.now(timezone.utc).isoformat(),
        "payload": {"model_id": "gpt-4o", "input_tokens": 500, "output_tokens": 5},
    }
    with DuckDBAccumulator(tmp_path / "evidence.duckdb") as acc:
        acc.ingest_capsule_events([envelope, envelope])
    after = _report(client, "")
    assert after["totals"] == before["totals"]
    assert after["aggregate"]["notes"]["unknown_tenant_calls"] == 2


def test_the_report_is_of_the_tenant_this_deployment_has(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime.now(timezone.utc).isoformat()
    call = {"run_id": "run-c", "event_type": "model_call", "model": "gpt-4o", "ts": now}
    with DuckDBAccumulator(tmp_path / "evidence.duckdb") as acc:
        acc.ingest_capsule_events([{**call, "tenant": "acme", "tokens_in": 7}])
    assert _report(client, "")["totals"]["input_tokens"] == 4000  # unset: "default"
    monkeypatch.setenv("NOVA_COLLECTOR_TENANT", "acme")
    assert _report(client, "")["totals"]["input_tokens"] == 7


def test_calls_stored_under_default_are_said_when_the_tenant_is_named(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Up to v0.123.0 every call went under ``default``; naming the tenant read as a cost of 0."""
    monkeypatch.setenv("NOVA_COLLECTOR_TENANT", "acme")
    body = _report(client, "")
    assert body["totals"]["cost_usd"] is None
    assert body["totals"]["tokens_are_lower_bound"] is True
    assert body["aggregate"]["condition"] == "absent_contributor"
    assert "NOVA_COLLECTOR_TENANT" in body["aggregate"]["remedy"]
    assert body["aggregate"]["notes"]["default_tenant_calls"] == 2
    assert _report(client, "?run_id=run-a")["aggregate"]["notes"]["default_tenant_calls"] == 1

    # A run the store does not hold under any name is a plain empty answer.
    assert _report(client, "?run_id=run-z")["aggregate"]["computable"] is True

    # `default` can hold other tenants' calls: said beside the total, not added to it.
    now = datetime.now(timezone.utc).isoformat()
    call = {"run_id": "run-c", "event_type": "model_call", "model": "gpt-4o", "ts": now}
    with DuckDBAccumulator(tmp_path / "evidence.duckdb") as acc:
        acc.ingest_capsule_events([{**call, "tenant": "acme", "tokens_in": 7, "tokens_out": 3}])
    body = _report(client, "")
    assert body["totals"]["input_tokens"] == 7 and body["totals"]["cost_usd"] > 0
    assert body["aggregate"]["notes"]["default_tenant_calls"] == 2


def test_the_default_tenant_does_not_set_its_own_calls_apart(client: TestClient) -> None:
    assert "default_tenant_calls" not in _report(client, "")["aggregate"]["notes"]
