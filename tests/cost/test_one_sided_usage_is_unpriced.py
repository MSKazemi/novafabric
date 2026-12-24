"""A call with one of its two token counts has no price that may be shown as complete."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from typer.testing import CliRunner

from novafabric.cli.cost import app
from novafabric.cost import clickhouse_store
from novafabric.cost.pricing_catalog import (
    cost_for_model_call_record,
    load_merged_catalog,
    usage_incomplete,
)
from novafabric.policy._budget import budget_block_from_capsule
from novafabric.serve.app import _cost_report_from_capsules

IN, OUT = "gen_ai.usage.input_tokens", "gen_ai.usage.output_tokens"

#: Every way a record says it has one count and not the other.
ONE_SIDED: list[dict[str, Any]] = [
    {IN: 10},
    {OUT: 10},
    {IN: 10, "nova.usage": {"input_tokens": 10}},
    {OUT: 10, "nova.usage": {"output_tokens": 10}},
    {IN: 10, OUT: 0, "nova.usage": {"input_tokens": 10}},
    {IN: 0, OUT: 10, "nova.usage": {"output_tokens": 10}},
    {"nova.usage": {"input_tokens": 10, "total_tokens": 25}},
    {"nova.usage": {"cached_tokens": 10}},
]


def _call(usage: dict[str, Any]) -> dict[str, Any]:
    return {
        "model_call_id": "a",
        "started_at": datetime.now(timezone.utc).isoformat(),
        "gen_ai.system": "openai",
        "gen_ai.request.model": "gpt-4o",
        **usage,
    }


WHOLE: dict[str, Any] = {IN: 10, OUT: 10}


@pytest.fixture(autouse=True)
def _isolated_catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.chdir(tmp_path)


def _capsule(root: Path, *records: dict[str, Any]) -> Path:
    directory = root / "capsules" / "run"
    directory.mkdir(parents=True)
    lines = "".join(json.dumps(r) + "\n" for r in records)
    (directory / "model-calls.jsonl").write_text(lines, encoding="utf-8")
    return directory


def _amount(usage: dict[str, Any]) -> float:
    cost = cost_for_model_call_record(_call(usage), load_merged_catalog())
    assert cost is not None
    return float(cost["amount"])


@pytest.mark.parametrize("usage", ONE_SIDED)
def test_the_call_is_left_out_everywhere_a_cost_is_shown(
    usage: dict[str, Any], tmp_path: Path
) -> None:
    record = _call(usage)
    assert usage_incomplete(record)
    assert cost_for_model_call_record(record, load_merged_catalog()) is None

    capsule = _capsule(tmp_path, _call(WHOLE), {**record, "model_call_id": "b"})
    result = CliRunner().invoke(app, ["estimate", str(capsule), "--format", "json"])
    payload = json.loads(result.output)
    assert payload["unpriced_calls"] == 1
    assert payload["totals"][0]["amount"] == pytest.approx(round(_amount(WHOLE), 6))

    entry = _cost_report_from_capsules(tmp_path / "capsules", days=1)["gpt-4o"]
    assert (entry["unpriced_calls"], entry["priced"]) == (1, False)
    assert entry["calls_without_tokens"] == 1

    assert budget_block_from_capsule(capsule)["measured"]["tokens"] is False


@pytest.mark.parametrize("usage", ONE_SIDED)
def test_clickhouse_stores_it_as_unpriced(usage: dict[str, Any], tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, _call(usage))
    client = MagicMock()
    client.query.return_value.result_rows = []
    with patch.object(clickhouse_store, "_get_client", return_value=client):
        clickhouse_store.ingest_capsule("run", capsule)
    (insert,) = [c for c in client.insert.call_args_list if c.args[0] == "nova.cost_events"]
    stored = dict(zip(insert.kwargs["column_names"], insert.args[1][0], strict=True))
    assert (stored["priced"], stored["cost_usd"], stored["tokens_reported"]) == (0, 0.0, 0)


@pytest.mark.parametrize(
    "usage",
    [
        {IN: 10, OUT: 0},
        {IN: 10, "gen_ai.operation.name": "embeddings"},
        {IN: 10, "nova.usage": {"input_tokens": 10, "total_tokens": 10}},
        {IN: 10, OUT: 0, "nova.usage": {"input_tokens": 10, "total_tokens": 10}},
    ],
)
def test_an_embeddings_call_is_still_priced(usage: dict[str, Any]) -> None:
    assert not usage_incomplete(_call(usage))
    assert _amount(usage) == pytest.approx(10 * 2.5e-6)


def test_a_count_only_the_older_field_states_is_priced() -> None:
    split = {IN: 10, OUT: 10, "nova.usage": {"input_tokens": 10}}
    assert _amount(split) == pytest.approx(_amount(WHOLE))


@pytest.mark.parametrize("counts", [{"tokens_in": 1000}, {"tokens_out": 1000}])
def test_the_duckdb_report_leaves_the_event_out(counts: dict[str, int]) -> None:
    pytest.importorskip("duckdb")
    from novafabric.evidence_fabric.duckdb_accumulator import DuckDBAccumulator

    event = {"run_id": "r", "event_type": "model_call", "tenant": "default", "model": "gpt-4o"}
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    window = (now - timedelta(days=1), now + timedelta(days=1))
    with DuckDBAccumulator(Path(":memory:")) as acc:
        acc.ingest_capsule_events([{**event, "tokens_in": 1000, "tokens_out": 0}])
        whole = acc.query_cost_report("default", *window)["gpt-4o"]
        acc.ingest_capsule_events([{**event, **counts}])
        both = acc.query_cost_report("default", *window)["gpt-4o"]
    assert whole["priced"] is True
    assert both["cost_usd"] == whole["cost_usd"]
    assert (both["unpriced_calls"], both["calls_without_tokens"]) == (1, 1)
