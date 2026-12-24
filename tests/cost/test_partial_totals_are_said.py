"""A cost or token total that leaves something out must not look complete."""

from __future__ import annotations

import json
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

from typer.testing import CliRunner

from novafabric.cli.cost import app
from novafabric.cost import clickhouse_store
from novafabric.cost.pricing_catalog import cost_for_model_call_record, load_merged_catalog
from novafabric.evidence_fabric.duckdb_accumulator import DuckDBAccumulator
from novafabric.lineage.analytics.insights import _cost_from_duckdb
from novafabric.policy._budget import budget_block_from_capsule
from novafabric.query.executor import run_query
from novafabric.query.parser import plan_from_query_object
from novafabric.serve.app import _cost_report_from_capsules
from novafabric.session.view import _member_cost

_CALL: dict[str, Any] = {
    "model_call_id": "a",
    "gen_ai.system": "openai",
    "gen_ai.request.model": "gpt-4o",
    "gen_ai.usage.input_tokens": 10,
    "gen_ai.usage.output_tokens": 10,
}
_NO_USAGE = {**_CALL, "gen_ai.usage.input_tokens": 0, "gen_ai.usage.output_tokens": 0}


def _capsule(*records: dict[str, Any]) -> Path:
    directory = Path(tempfile.mkdtemp())
    lines = "".join(json.dumps(r) + "\n" for r in records)
    (directory / "model-calls.jsonl").write_text(lines, encoding="utf-8")
    return directory


def test_zero_zero_without_a_usage_block_is_unpriced() -> None:
    catalog = load_merged_catalog()
    assert cost_for_model_call_record(_CALL, catalog) is not None
    assert cost_for_model_call_record(_NO_USAGE, catalog) is None


def test_zero_zero_without_a_usage_block_leaves_budget_tokens_unmeasured() -> None:
    assert budget_block_from_capsule(_capsule(_CALL))["measured"]["tokens"] is True
    block = budget_block_from_capsule(_capsule(_CALL, _NO_USAGE))
    assert block["tokens"] is None
    assert block["measured"]["tokens"] is False


def test_budget_total_counts_anthropic_cache_tokens() -> None:
    record = {
        **_CALL,
        "gen_ai.system": "anthropic",
        "nova.usage": {
            "input_tokens": 10,
            "output_tokens": 10,
            "cached_tokens": 900,
            "cache_write_tokens": 50,
        },
    }
    assert budget_block_from_capsule(_capsule(record))["tokens"]["total_tokens"] == 970
    openai = {**record, "gen_ai.system": "openai"}  # cached is inside input there
    assert budget_block_from_capsule(_capsule(openai))["tokens"]["total_tokens"] == 20


def test_estimate_says_when_calls_are_in_no_total() -> None:
    def run(*records: dict[str, Any], fmt: str) -> str:
        result = CliRunner().invoke(app, ["estimate", str(_capsule(*records)), "--format", fmt])
        assert result.exit_code == 0, result.output
        return result.output

    assert json.loads(run(_CALL, fmt="json"))["unpriced_calls"] == 0
    assert "partial:" not in run(_CALL, fmt="table")
    assert json.loads(run(_CALL, _NO_USAGE, fmt="json"))["unpriced_calls"] == 1
    assert "partial: 1 of 2 call(s)" in run(_CALL, _NO_USAGE, fmt="table")


def test_session_member_counts_calls_without_a_recorded_cost() -> None:
    priced = {**_CALL, "nova.cost": {"amount": 1.0, "currency": "USD"}}
    assert _member_cost(_capsule(priced)) == ({"USD": 1.0}, 0)
    assert _member_cost(_capsule(priced, _CALL)) == ({"USD": 1.0}, 1)


def test_query_does_not_add_different_currencies() -> None:
    def rows(*currencies: str) -> dict[str, Any]:
        root = Path(tempfile.mkdtemp())
        for index, currency in enumerate(currencies):
            capsule = root / f"r{index}"
            capsule.mkdir()
            (capsule / "capsule.yaml").write_text(
                f"run_id: r{index}\ncreated_at: '2026-12-01T00:00:00Z'\n", encoding="utf-8"
            )
            record = {**_CALL, "nova.cost": {"amount": 100, "currency": currency}}
            (capsule / "model-calls.jsonl").write_text(json.dumps(record) + "\n")
        plan = plan_from_query_object({}, select="sum(cost) AS spend")
        return run_query(plan, root, use_cache=False)

    same = rows("USD", "USD")
    assert same["rows"] == [{"spend": 200.0}]
    assert "mixed_currency_aggregates" not in same
    mixed = rows("USD", "JPY")
    assert mixed["rows"] == [{"spend": None}]
    assert mixed["mixed_currency_aggregates"][0]["currencies"] == ["JPY", "USD"]


def test_cut_stream_usage_is_not_complete() -> None:
    catalog = load_merged_catalog()
    input_only = {
        **_CALL,
        "gen_ai.usage.output_tokens": 0,
        "nova.usage": {"input_tokens": 10},
    }
    marked_cut = {**_CALL, "extensions": {"io.novafabric.stream_complete": False}}
    for record in (input_only, marked_cut):
        assert cost_for_model_call_record(record, catalog) is None
        assert budget_block_from_capsule(_capsule(record))["measured"]["tokens"] is False
    embeddings = {**input_only, "nova.usage": {"input_tokens": 10, "total_tokens": 10}}
    assert cost_for_model_call_record(embeddings, catalog) is not None


def test_duckdb_zero_zero_event_is_unpriced() -> None:
    def report(tokens: int) -> dict[str, Any]:
        with DuckDBAccumulator(Path(tempfile.mkdtemp()) / "e.duckdb") as accumulator:
            accumulator.ingest_capsule_events(
                [{"run_id": "x", "event_type": "model_call", "tenant": "default",
                  "model": "gpt-4o", "tokens_in": tokens, "tokens_out": tokens}]
            )
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            day = timedelta(days=1)
            return accumulator.query_cost_report("default", now - day, now + day)["gpt-4o"]

    assert report(10)["priced"] is True
    assert report(0)["priced"] is False
    assert report(0)["unpriced_calls"] == 1


def test_dashboard_capsule_report_counts_calls_without_tokens() -> None:
    def entry(record: dict[str, Any]) -> dict[str, Any]:
        root = Path(tempfile.mkdtemp())
        capsule = _capsule(record).rename(root / "r1")
        (capsule / "capsule.yaml").write_text("run_id: r1\n", encoding="utf-8")
        return _cost_report_from_capsules(root, 7, None)["gpt-4o"]

    now = datetime.now(timezone.utc).isoformat()
    assert entry({**_CALL, "started_at": now})["calls_without_tokens"] == 0
    assert entry({**_NO_USAGE, "started_at": now})["calls_without_tokens"] == 1


def test_clickhouse_export_marks_calls_without_tokens() -> None:
    client = MagicMock()
    client.query.return_value.result_rows = []
    capsule = _capsule(_CALL, {**_NO_USAGE, "model_call_id": "b"})
    with patch.object(clickhouse_store, "_get_client", return_value=client):
        clickhouse_store.ingest_capsule("r1", capsule)
    columns = client.insert.call_args.kwargs["column_names"]
    flags = [row[columns.index("tokens_reported")] for row in client.insert.call_args.args[1]]
    assert flags == [1, 0]


def test_cost_report_marks_unpriced_calls() -> None:
    def report(unpriced: int) -> Any:
        client = MagicMock()

        def query(sql: str, parameters: Any = None) -> Any:
            rows: list[list[Any]] = [["m", "2026-12-01", 0.0, 0, 0, 3]]
            if "countIf" in sql:
                rows = [["m", "2026-12-01", unpriced, 0]]
            return MagicMock(result_rows=rows)

        client.query.side_effect = query
        client.command.return_value = 0  # no unread run
        env = {"NOVA_CLICKHOUSE_URL": "http://localhost:8123/nova"}
        with patch.object(clickhouse_store, "_get_client", return_value=client):
            return CliRunner().invoke(app, ["report", "--format", "json"], env=env)

    assert "Warning" not in report(0).stderr
    partial = report(3)
    assert json.loads(partial.stdout)[0]["unpriced_calls"] == 3
    assert "3 call(s) have no price" in partial.stderr


def test_insights_says_when_tokens_are_unknown() -> None:
    def hotspot(event_type: str = "model_call", **fields: Any) -> dict[str, Any]:
        path = Path(tempfile.mkdtemp()) / "e.duckdb"
        with DuckDBAccumulator(path) as accumulator:
            accumulator.ingest_capsule_events(
                [{"run_id": "x", "event_type": event_type, "model": "gpt-4o", **fields}]
            )
        hotspots, _ = _cost_from_duckdb(path)
        assert hotspots is not None
        return hotspots[0]

    assert hotspot(tokens_in=5, tokens_out=5)["calls_without_usage"] == 0
    assert hotspot()["calls_without_usage"] == 1
    # What `nova capture --emit-spool` sends is a model call under another name.
    captured = hotspot("ModelCallCompleted", payload={"input_tokens": 5, "output_tokens": 0})
    assert (captured["estimated_tokens"], captured["calls_without_usage"]) == (5, 0)
