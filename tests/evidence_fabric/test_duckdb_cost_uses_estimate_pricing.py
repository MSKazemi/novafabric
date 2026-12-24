"""The DuckDB cost report prices as ``usd_cost_for_model_call_record`` does."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

duckdb = pytest.importorskip("duckdb")

from novafabric.cost.pricing_catalog import (  # noqa: E402
    load_merged_catalog,
    usd_cost_for_model_call_record,
)
from novafabric.evidence_fabric.duckdb_accumulator import (  # noqa: E402
    DuckDBAccumulator,
)

CACHED_MODEL = "claude-opus-4-8"


@pytest.fixture(autouse=True)
def _isolated_catalog(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    monkeypatch.chdir(tmp_path)
    return tmp_path / "xdg" / "novafabric"


def _event(model: str, **extra: Any) -> dict[str, Any]:
    return {
        "run_id": "r1",
        "event_type": "model_call",
        "tenant": "default",
        "model": model,
        **extra,
    }


def _report(acc: DuckDBAccumulator) -> dict[str, Any]:
    now = datetime.now(timezone.utc).replace(tzinfo=None)
    return acc.query_cost_report(
        "default", now - timedelta(days=1), now + timedelta(days=1)
    )


def _run(events: list[dict[str, Any]]) -> dict[str, Any]:
    with DuckDBAccumulator(Path(":memory:")) as acc:
        acc.ingest_capsule_events(events)
        return _report(acc)


def _expected(model: str, **usage: int) -> float:
    cost = usd_cost_for_model_call_record(
        {"gen_ai.response.model": model, "nova.usage": usage}, load_merged_catalog()
    )
    assert cost is not None
    return round(cost, 6)


def test_cache_reads_are_priced() -> None:
    row = _run(
        [
            _event(
                CACHED_MODEL,
                tokens_in=1000,
                tokens_out=1000,
                **{"nova.usage": {"cached_tokens": 100_000}},
            )
        ]
    )[CACHED_MODEL]
    assert row["cost_usd"] == _expected(
        CACHED_MODEL, input_tokens=1000, output_tokens=1000, cached_tokens=100_000
    )
    assert row["cost_usd"] == pytest.approx(0.005 + 0.025 + 0.05)
    assert row["priced"] is True and row["unpriced_calls"] == 0


def test_user_catalog_prices_a_model_the_builtin_table_lacks(
    _isolated_catalog: Path,
) -> None:
    _isolated_catalog.mkdir(parents=True)
    (_isolated_catalog / "pricing.yaml").write_text(
        'schema_version: "0.1.0"\n'
        "models:\n"
        "  - model_id: house-model\n"
        "    pricing:\n"
        "      input: {amount: 2.0, unit: per_1m}\n"
    )
    row = _run([_event("house-model", tokens_in=1_000_000, tokens_out=0)])["house-model"]
    assert row["cost_usd"] == pytest.approx(2.0)
    assert row["priced"] is True


def test_recorded_cost_wins_and_unusable_recorded_cost_is_unpriced() -> None:
    report = _run(
        [
            _event("gpt-4o", tokens_in=1000, **{"nova.cost": {"amount": 7.0}}),
            _event("gpt-4o", tokens_in=1000, tokens_out=0),
            _event(
                "gpt-4o",
                tokens_in=1000,
                **{"nova.cost": {"amount": 9.0, "currency": "EUR"}},
            ),
        ]
    )
    row = report["gpt-4o"]
    assert row["cost_usd"] == pytest.approx(7.0 + 0.0025)
    assert row["calls"] == 3 and row["unpriced_calls"] == 1
    assert row["priced"] is False


def test_unknown_model_and_call_without_usage_are_unpriced() -> None:
    report = _run([_event("no-such-model", tokens_in=10), _event("gpt-4o")])
    for model in ("no-such-model", "gpt-4o"):
        assert report[model]["priced"] is False
        assert report[model]["unpriced_calls"] == 1
        assert report[model]["cost_usd"] == 0.0


def test_malformed_cached_count_is_ignored() -> None:
    stated = {"input_tokens": 1000, "output_tokens": 0}
    for usage in ("nope", {**stated, "cached_tokens": -5}, {**stated, "cached_tokens": 2**70}):
        row = _run([_event(CACHED_MODEL, tokens_in=1000, tokens_out=0, **{"nova.usage": usage})])
        assert row[CACHED_MODEL]["cost_usd"] == pytest.approx(0.005)


def test_a_file_written_before_the_new_columns_still_reads_and_writes(
    tmp_path: Path,
) -> None:
    path = tmp_path / "old.duckdb"
    conn = duckdb.connect(str(path))
    conn.execute(
        "CREATE TABLE capsule_events (run_id TEXT NOT NULL, event_type TEXT NOT NULL,"
        " model TEXT, tool_name TEXT, tenant TEXT NOT NULL,"
        " ts TIMESTAMP DEFAULT now(), tokens_in INTEGER DEFAULT 0,"
        " tokens_out INTEGER DEFAULT 0)"
    )
    conn.execute("CREATE INDEX idx_capsule_events_run ON capsule_events(run_id)")
    conn.execute("CREATE INDEX idx_capsule_events_tenant ON capsule_events(tenant)")
    conn.execute(
        "INSERT INTO capsule_events (run_id, event_type, model, tenant, tokens_in)"
        " VALUES ('old', 'model_call', 'gpt-4o', 'default', 1000)"
    )
    # The column default is the local clock; the window below is UTC.
    conn.execute("UPDATE capsule_events SET ts = ?", [datetime.now(timezone.utc).replace(tzinfo=None)])
    conn.close()

    with DuckDBAccumulator(path) as acc:
        acc.ingest_capsule_events([_event("gpt-4o", tokens_in=1000, tokens_out=0)])
        row = _report(acc)["gpt-4o"]
    assert row["calls"] == 2 and row["unpriced_calls"] == 0
    assert row["cost_usd"] == pytest.approx(0.005)
