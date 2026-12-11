"""``/api/cost/report?run_id=`` counts only that run when DuckDB answers."""

from __future__ import annotations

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
