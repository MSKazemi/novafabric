"""The ClickHouse accumulator sends each event's own time. No server is used."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any
from unittest.mock import MagicMock

import pytest

pytest.importorskip("clickhouse_connect")

from novafabric.evidence_fabric.clickhouse_accumulator import (  # noqa: E402
    ClickHouseAccumulator,
)


def _sent(*times: Any) -> list[datetime]:
    client = MagicMock()
    base = {"run_id": "r1", "event_type": "model_call", "tenant": "default"}
    ClickHouseAccumulator(client=client).ingest_events(
        [base if ts is None else {**base, "ts": ts} for ts in times]
    )
    args, kwargs = client.insert.call_args
    index = kwargs["column_names"].index("ts")
    return [row[index] for row in args[1]]


def test_event_time_is_sent_as_aware_utc() -> None:
    # Aware: clickhouse-connect reads a naive datetime as the host's local time.
    expected = datetime(2025, 3, 4, 3, 6, 7, tzinfo=timezone.utc)
    sent = _sent("2025-03-04T05:06:07+02:00", "2025-03-04T03:06:07Z", "2025-03-04T03:06:07")
    assert sent == [expected] * 3
    assert all(ts.utcoffset() is not None for ts in sent)


def test_missing_time_is_ingest_time_without_a_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    before = datetime.now(timezone.utc)
    with caplog.at_level(logging.WARNING):
        (sent,) = _sent(None)
    assert before <= sent <= datetime.now(timezone.utc)
    assert "unreadable ts" not in caplog.text


def test_unusable_time_is_ingest_time_and_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # 1899 and 2300 are outside what DateTime64(3) can hold.
    before = datetime.now(timezone.utc)
    with caplog.at_level(logging.WARNING):
        sent = _sent("soon", "1899-12-31T23:59:59Z", "2300-01-01T00:00:00Z")
    assert all(before <= ts <= datetime.now(timezone.utc) for ts in sent)
    assert "3 event(s) with an unreadable ts" in caplog.text


def test_edge_time_is_sent_as_aware_utc_and_unusable_ones_are_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    client = MagicMock()
    base = {"from_ref": "a", "to_ref": "b", "edge_type": "derived_from"}
    before = datetime.now(timezone.utc)
    with caplog.at_level(logging.WARNING):
        ClickHouseAccumulator(client=client).ingest_edges(
            [{**base, "created_at": "2025-03-04T05:06:07+02:00"}, base, {**base, "created_at": "soon"}]
        )
    args, kwargs = client.insert.call_args
    index = kwargs["column_names"].index("created_at")
    kept, missing, unreadable = (row[index] for row in args[1])
    assert kept == datetime(2025, 3, 4, 3, 6, 7, tzinfo=timezone.utc)
    assert kept.utcoffset() is not None
    assert before <= missing <= datetime.now(timezone.utc)
    assert before <= unreadable <= datetime.now(timezone.utc)
    assert "1 edge(s) with an unreadable created_at" in caplog.text
