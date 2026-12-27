"""A model call that names no model is still a call: counted, and unpriced, not free.

An imported OTLP chat or embeddings span need not carry a model. The console cost report and
the stores behind it left such calls out of calls, tokens and cost without a word.
``nova cost estimate`` lists them as ``(unknown)``.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest

from novafabric.cost import clickhouse_store
from novafabric.cost.pricing_catalog import UNNAMED_MODEL
from novafabric.query.executor import run_query
from novafabric.query.parser import plan_from_query_object
from novafabric.serve.app import _cost_report_from_capsules

_TOKEN = "unnamed-token-0123456789abcdef"


@pytest.fixture(autouse=True)
def _isolated_catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.chdir(tmp_path)


def _call(**extra: Any) -> dict[str, Any]:
    """A call as imported from a span that names no model."""
    return {
        "model_call_id": "c1",
        "gen_ai.system": "openai",
        "gen_ai.usage.input_tokens": 30,
        "gen_ai.usage.output_tokens": 12,
        "status": "success",
        "duration_ms": 5,
        "started_at": datetime.now(timezone.utc).isoformat(),
        **extra,
    }


def _capsule(root: Path, *records: dict[str, Any]) -> Path:
    capsule = root / "r0"
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(
        f"run_id: r0\ncreated_at: '{datetime.now(timezone.utc).isoformat()}'\n",
        encoding="utf-8",
    )
    lines = [json.dumps({**r, "model_call_id": f"c{i}"}) + "\n" for i, r in enumerate(records)]
    (capsule / "model-calls.jsonl").write_text("".join(lines), encoding="utf-8")
    return capsule


@pytest.mark.parametrize(
    "names",
    [
        {},
        {"gen_ai.request.model": ""},
        {"gen_ai.request.model": None, "gen_ai.response.model": None},
        {"gen_ai.request.model": ["not", "a", "name"]},
    ],
)
def test_the_capsule_report_counts_the_call_as_unpriced(
    tmp_path: Path, names: dict[str, Any]
) -> None:
    _capsule(tmp_path / "runs", _call(**names))
    entry = _cost_report_from_capsules(tmp_path / "runs", days=7)[UNNAMED_MODEL]
    assert (entry["calls"], entry["tokens_in"], entry["tokens_out"]) == (1, 30, 12)
    assert entry["priced"] is False and entry["unpriced_calls"] == 1
    assert entry["cost_usd"] == 0.0


def test_a_recorded_cost_prices_an_unnamed_call(tmp_path: Path) -> None:
    _capsule(tmp_path / "runs", _call(**{"nova.cost": {"amount": 0.25, "currency": "USD"}}))
    entry = _cost_report_from_capsules(tmp_path / "runs", days=7)[UNNAMED_MODEL]
    assert entry["priced"] is True and entry["cost_usd"] == 0.25


def _report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    monkeypatch.setenv("NOVA_EVIDENCE_DUCKDB_PATH", str(tmp_path / "absent" / "e.duckdb"))
    monkeypatch.delenv("NOVA_CLICKHOUSE_URL", raising=False)
    app = create_app(
        token=_TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "r.db", static_dir=None
    )
    headers = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {_TOKEN}"}
    with TestClient(app) as client:
        body: dict[str, Any] = client.get("/api/cost/report?days=7", headers=headers).json()
    return body


def test_the_route_states_no_cost_when_only_unnamed_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capsule(tmp_path / "runs", _call())
    body = _report(tmp_path, monkeypatch)
    assert body["totals"]["cost_usd"] is None
    assert body["totals"]["input_tokens"] == 30
    assert body["unpriced_models"] == [UNNAMED_MODEL]
    assert body["aggregate"]["computable"] is False
    assert "names no model" in body["aggregate"]["remedy"]


def test_the_route_states_a_lower_bound_beside_a_priced_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _capsule(tmp_path / "runs", _call(), _call(**{"gen_ai.request.model": "gpt-4o"}))
    body = _report(tmp_path, monkeypatch)
    assert sum(row["calls"] for row in body["by_model"]) == 2
    assert body["totals"]["input_tokens"] == 60
    assert body["totals"]["cost_usd"] > 0.0
    assert body["aggregate"]["notes"]["cost_is_lower_bound"] is True


def test_duckdb_reports_events_without_a_model() -> None:
    pytest.importorskip("duckdb")
    from novafabric.evidence_fabric.duckdb_accumulator import DuckDBAccumulator

    event = {
        "run_id": "r1",
        "event_type": "model_call",
        "tenant": "default",
        "tokens_in": 30,
        "tokens_out": 12,
    }
    recorded = {**event, "nova.cost": {"amount": 0.25, "currency": "USD"}}
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    with DuckDBAccumulator(Path(":memory:")) as acc:
        acc.ingest_capsule_events([event, {**event, "model": ""}, recorded])
        report = acc.query_cost_report(
            "default", now - timedelta(days=1), now + timedelta(days=1)
        )
    assert set(report) == {UNNAMED_MODEL}
    row = report[UNNAMED_MODEL]
    assert (row["calls"], row["tokens_in"], row["tokens_out"]) == (3, 90, 36)
    assert row["unpriced_calls"] == 2 and row["priced"] is False
    assert row["cost_usd"] == 0.25


def test_the_lineage_insights_hotspots_keep_events_without_a_model(tmp_path: Path) -> None:
    pytest.importorskip("duckdb")
    from novafabric.evidence_fabric.duckdb_accumulator import DuckDBAccumulator
    from novafabric.lineage.analytics.insights import _cost_from_duckdb

    path = tmp_path / "evidence.duckdb"
    event = {"run_id": "r1", "event_type": "model_call", "tokens_in": 30, "tokens_out": 12}
    with DuckDBAccumulator(path) as acc:
        acc.ingest_capsule_events([event])
    hotspots, _ = _cost_from_duckdb(path)
    assert hotspots is not None
    assert [(h["model"], h["calls"], h["estimated_tokens"]) for h in hotspots] == [
        (UNNAMED_MODEL, 1, 42)
    ]


@pytest.mark.parametrize(
    "names",
    [{}, {"gen_ai.request.model": None}, {"gen_ai.response.model": {"not": "a name"}}],
)
def test_clickhouse_ingest_stores_an_unnamed_call_unpriced(
    tmp_path: Path, names: dict[str, Any]
) -> None:
    client = MagicMock()
    client.query.return_value.result_rows = []
    with patch.object(clickhouse_store, "_get_client", return_value=client):
        assert clickhouse_store.ingest_capsule("r0", _capsule(tmp_path, _call(**names))) == 1
    row = client.insert.call_args.args[1][0]
    values = dict(zip(client.insert.call_args.kwargs["column_names"], row, strict=True))
    assert (values["model_id"], values["priced"], values["input_tokens"]) == ("", 0, 30)


def test_clickhouse_report_names_the_unnamed_calls() -> None:
    client = MagicMock()

    def query(sql: str, parameters: dict[str, Any]) -> MagicMock:
        res = MagicMock()
        if "AS total_input" in sql:
            res.result_rows = [[30, 12, 0, 0.0, 1, 1, 0]]
        elif "priced = 0" in sql:
            res.result_rows = [["", 1]]
        else:
            res.result_rows = [["", "openai", 30, 12, 0, 0.0, 1]]
        return res

    client.query.side_effect = query
    with patch.object(clickhouse_store, "_get_client", return_value=client):
        out = clickhouse_store.cost_report(days=7)
    assert out["unpriced_models"] == [UNNAMED_MODEL]
    assert out["by_model"][0]["model_id"] == UNNAMED_MODEL


def test_clickhouse_cli_rows_name_the_unnamed_calls() -> None:
    client = MagicMock()

    def query(sql: str, parameters: dict[str, Any]) -> MagicMock:
        res = MagicMock()
        if "cost_by_model_mv" in sql:
            res.result_rows = [["", "2026-12-01", 0.0, 30, 12, 1]]
        else:  # the gaps, keyed by the stored name
            res.result_rows = [["", "2026-12-01", 1, 0]]
        return res

    client.query.side_effect = query
    client.command.return_value = 0
    with patch.object(clickhouse_store, "_get_client", return_value=client):
        (row,) = clickhouse_store.query_cost_report()
    assert (row["model_id"], row["unpriced_calls"]) == (UNNAMED_MODEL, 1)


def test_the_accumulator_report_keeps_model_calls_without_a_model() -> None:
    pytest.importorskip("clickhouse_connect")
    from novafabric.evidence_fabric import clickhouse_accumulator as cha

    client = MagicMock()
    client.query.return_value.result_rows = [[None, 2, 84, 0]]
    out = cha.ClickHouseAccumulator(client=client).aggregate_cost_report("2024-01-01")
    args, kwargs = client.query.call_args
    assert "OR event_type IN {call_types:Array(String)}" in args[0]
    assert "ModelCallCompleted" in kwargs["parameters"]["call_types"]
    assert out[0]["model_id"] == UNNAMED_MODEL


def test_a_query_sum_counts_an_unnamed_call_it_leaves_out(tmp_path: Path) -> None:
    no_usage = _call(
        **{"gen_ai.usage.input_tokens": 0, "gen_ai.usage.output_tokens": 0, "nova.usage": {}}
    )
    _capsule(tmp_path / "runs", _call(), no_usage)
    plan = plan_from_query_object({}, select="sum(total_tokens) AS t")
    result = run_query(plan, tmp_path / "runs", use_cache=False)
    assert result["rows"] == [{"t": 42.0}]
    (left_out,) = result["partial_token_aggregates"]
    assert left_out["calls_without_tokens"] == 1
