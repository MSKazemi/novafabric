"""``ClickHouseAccumulator.aggregate_cost_report`` binds ``since_iso``, never pastes it.

The timestamp used to be formatted into the SQL inside a quoted literal
(``toDateTime('{since_iso}')``), so a value holding a quote rewrote the query.
It is now a server-side query parameter (``{since_iso:String}`` plus
``parameters=``), the form ``cost/clickhouse_store.py`` already uses. A
MagicMock stands in for the clickhouse-connect client.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

pytest.importorskip("clickhouse_connect")

from novafabric.evidence_fabric import clickhouse_accumulator as cha  # noqa: E402
from novafabric.evidence_fabric._event_fields import MODEL_CALL_EVENT_TYPES  # noqa: E402

_HOSTILE = "2024-01-01') OR 1=1 UNION SELECT name, 1, 1 FROM system.users --"


def _client(rows: list[Any] | None = None) -> MagicMock:
    client = MagicMock()
    client.query.return_value = MagicMock(result_rows=rows or [])
    return client


def _query_call(client: MagicMock) -> tuple[str, dict[str, Any]]:
    client.query.assert_called_once()
    args, kwargs = client.query.call_args
    sql = args[0] if args else kwargs["query"]
    return sql, kwargs.get("parameters") or {}


@pytest.mark.parametrize("since", ["2024-01-01T00:00:00", _HOSTILE, "x'y", ""])
def test_the_sql_carries_no_user_value_and_the_parameter_is_bound(since: str) -> None:
    client = _client()
    cha.ClickHouseAccumulator(client=client).aggregate_cost_report(since)
    sql, params = _query_call(client)
    assert params == {"since_iso": since, "call_types": list(MODEL_CALL_EVENT_TYPES)}
    assert "{since_iso:String}" in sql
    if since:
        assert since not in sql


def test_a_hostile_value_adds_no_sql() -> None:
    client = _client()
    cha.ClickHouseAccumulator(client=client).aggregate_cost_report(_HOSTILE)
    sql, _ = _query_call(client)
    assert "UNION" not in sql.upper()
    assert "system.users" not in sql
    assert "'" not in sql  # no quoted literal left to break out of


@pytest.mark.parametrize("tenant", ["acme", "x' OR 1=1 --"])
def test_one_tenants_report_binds_the_tenant(tenant: str) -> None:
    client = _client()
    cha.ClickHouseAccumulator(client=client).aggregate_cost_report("2024-01-01", tenant=tenant)
    sql, params = _query_call(client)
    assert params == {
        "since_iso": "2024-01-01",
        "tenant": tenant,
        "call_types": list(MODEL_CALL_EVENT_TYPES),
    }
    assert "AND tenant = {tenant:String}" in sql
    assert tenant not in sql


def test_the_database_name_still_comes_from_configuration(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NOVA_CLICKHOUSE_DB", "nova_test")
    client = _client()
    cha.ClickHouseAccumulator(client=client).aggregate_cost_report("2024-01-01")
    sql, _ = _query_call(client)
    assert "FROM nova_test.capsule_events" in sql


def test_rows_are_still_mapped() -> None:
    client = _client([["m1", 3, 120, 0], ["m2", 1, None, 1]])
    out = cha.ClickHouseAccumulator(client=client).aggregate_cost_report("2024-01-01")
    assert out == [
        {"model_id": "m1", "call_count": 3, "tokens": 120, "calls_without_tokens": 0},
        {"model_id": "m2", "call_count": 1, "tokens": 0, "calls_without_tokens": 1},
    ]
