"""Date filters and audit periods must not lose records to the way a time is written."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from novafabric._time_bounds import lower_bound, upper_bound

_STORED = ("2026-01-31T10:00:00+00:00", "2026-01-31T10:00:00.5Z")


def test_bounds_order_against_every_utc_spelling() -> None:
    for stored in _STORED:
        assert lower_bound("2026-01-31") <= stored <= upper_bound("2026-01-31")
        assert lower_bound("2026-01-31T11:00:00+02:00") <= stored
        assert stored <= upper_bound("2026-01-31T12:00:00+02:00")
        assert stored <= upper_bound("2026-01-31T10:00:00Z")
        assert not stored <= upper_bound("2026-01-31T11:00:00+02:00")
        assert not stored >= lower_bound("2026-01-31T10:00:01Z")
    assert upper_bound("not a time") == "not a time"


def test_report_date_filter_keeps_the_last_day() -> None:
    from novafabric.serve.reports import _filter_by_date

    rows = [{"created_at": _STORED[0]}]
    assert _filter_by_date(rows, "2026-01-31", "2026-01-31") == rows
    assert _filter_by_date(rows, None, "2026-01-30") == []


def test_policy_audit_report_keeps_the_last_day(tmp_path: Path) -> None:
    from novafabric.serve.reports import report_policy_audit

    db = tmp_path / "r.db"
    with sqlite3.connect(db) as conn:
        conn.execute("CREATE TABLE policy_checks (policy_id, run_id, result, message, checked_at)")
        conn.execute("INSERT INTO policy_checks VALUES ('p','r','pass','',?)", (_STORED[0],))
    assert len(report_policy_audit(db, to_ts="2026-01-31")[1]) == 1
    assert report_policy_audit(db, to_ts="2026-01-30")[1] == []


def test_runs_cache_query_keeps_the_last_day(tmp_path: Path) -> None:
    from novafabric.registry.runs_cache import ensure_runs_cache, query_runs

    conn = sqlite3.connect(tmp_path / "c.db")
    conn.row_factory = sqlite3.Row
    ensure_runs_cache(conn)
    conn.execute("INSERT INTO runs_cache (run_id, created_at) VALUES ('r', ?)", (_STORED[0],))
    assert query_runs(conn, until="2026-01-31")[1] == 1
    assert query_runs(conn, until="2026-01-30")[1] == 0


def test_export_blob_until_date_is_inclusive() -> None:
    from novafabric.export_blob.service import _parse_ts

    created = datetime(2026, 7, 5, 9, tzinfo=timezone.utc)
    until = _parse_ts("2026-07-05", end_of_day=True)
    assert until is not None and created <= until
    before = _parse_ts("2026-07-04", end_of_day=True)
    assert before is not None and created > before
    assert _parse_ts("nonsense", end_of_day=True) is None


def test_audit_period_offset_is_converted_not_replaced() -> None:
    from novafabric.cli.export_examiner import _utc_instant
    from novafabric.serve.app import _iso_period

    expected = datetime(2025, 12, 31, 22, tzinfo=timezone.utc)
    assert _utc_instant("2026-01-01T00:00:00+02:00") == expected
    assert _iso_period("2026-01-01T00:00:00+02:00/2026-02-01")[0] == expected
    assert _utc_instant("2026-01-01") == datetime(2026, 1, 1, tzinfo=timezone.utc)


def test_pii_event_times_are_stored_as_utc(tmp_path: Path) -> None:
    pytest.importorskip("pyarrow")
    from novafabric.evidence_fabric.pii_table import LocalPIITable, PIIEvent

    local = datetime(2026, 1, 31, 12, tzinfo=timezone(timedelta(hours=2)))
    table = LocalPIITable(tmp_path / "pii.parquet")
    event = PIIEvent(
        run_id="r",
        tenant="t",
        detector="d",
        pii_type="email",
        redacted=True,
        pepper_hash="h",
        detected_at=local,
    )
    table.append(event)
    at = datetime(2026, 1, 31, 10, tzinfo=timezone.utc)
    second = timedelta(seconds=1)
    assert [e.detected_at for e in table.query("t", at - second, at + second)] == [
        datetime(2026, 1, 31, 10)
    ]
    assert table.query("t", at + second, at + 2 * second) == []
