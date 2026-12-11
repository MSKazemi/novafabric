"""An event's ``ts`` string is stored, as UTC, not replaced by the ingest time."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("duckdb")

from novafabric.evidence_fabric.duckdb_accumulator import (  # noqa: E402
    DuckDBAccumulator,
)


def _stored_ts(**event: Any) -> datetime:
    with DuckDBAccumulator(Path(":memory:")) as acc:
        acc.ingest_capsule_events(
            [{"run_id": "r1", "event_type": "model_call", "tenant": "default", **event}]
        )
        return acc.export_arrow("capsule_events").column("ts")[0].as_py()


def _utc_now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


@pytest.mark.parametrize(
    ("ts", "expected"),
    [
        ("2025-03-04T05:06:07", datetime(2025, 3, 4, 5, 6, 7)),  # no offset: UTC
        ("2025-03-04T05:06:07Z", datetime(2025, 3, 4, 5, 6, 7)),
        ("2025-03-04T05:06:07.5+02:00", datetime(2025, 3, 4, 3, 6, 7, 500_000)),
        ("2025-03-04T05:06:07-05:30", datetime(2025, 3, 4, 10, 36, 7)),
        (
            datetime(2025, 3, 4, 5, tzinfo=timezone(timedelta(hours=1))),
            datetime(2025, 3, 4, 4),
        ),
        (datetime(2025, 3, 4, 5), datetime(2025, 3, 4, 5)),
    ],
)
def test_event_time_is_kept_as_utc(ts: object, expected: datetime) -> None:
    assert _stored_ts(ts=ts) == expected


@pytest.mark.parametrize(
    "ts", ["yesterday", "", "0001-01-01T00:00:00+01:00", 1_741_064_767, None]
)
def test_unusable_time_falls_back_to_ingest_time_and_is_logged(
    ts: object, caplog: pytest.LogCaptureFixture
) -> None:
    before = _utc_now()
    with caplog.at_level(logging.WARNING):
        assert before <= _stored_ts(ts=ts) <= _utc_now()
    assert ("1 event(s) with an unreadable ts" in caplog.text) is (ts is not None)


def test_missing_time_is_ingest_time_without_a_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    before = _utc_now()
    with caplog.at_level(logging.WARNING):
        assert before <= _stored_ts() <= _utc_now()
    assert "unreadable ts" not in caplog.text


def _stored_created_at(**edge: Any) -> datetime:
    with DuckDBAccumulator(Path(":memory:")) as acc:
        acc.ingest_edges(
            [
                {
                    "from_ref": "a",
                    "to_ref": "b",
                    "edge_type": "derived_from",
                    "tenant": "default",
                    **edge,
                }
            ]
        )
        return acc.export_arrow("lineage_edges").column("created_at")[0].as_py()


def test_edge_time_string_is_kept_as_utc() -> None:
    assert _stored_created_at(created_at="2025-03-04T05:06:07+02:00") == datetime(
        2025, 3, 4, 3, 6, 7
    )


def test_unreadable_edge_time_is_ingest_time_and_is_logged(
    caplog: pytest.LogCaptureFixture,
) -> None:
    before = _utc_now()
    with caplog.at_level(logging.WARNING):
        assert before <= _stored_created_at(created_at="soon") <= _utc_now()
    assert "1 edge(s) with an unreadable created_at" in caplog.text
