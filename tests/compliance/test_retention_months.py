"""Retention periods are calendar months: a day count lets some records go early."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from novafabric.compliance import _retention
from novafabric.pii.dek import store as dek_store


def _at(year: int, month: int, day: int, hour: int = 12) -> datetime:
    return datetime(year, month, day, hour, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    ("created", "ends"),
    [
        (_at(2026, 7, 1), _at(2027, 1, 1)),  # 184 days
        (_at(2026, 8, 29), _at(2027, 3, 1, 0)),  # through 28 February
        (_at(2027, 8, 29), _at(2028, 2, 29)),  # leap year has the day
        (_at(2027, 8, 31), _at(2028, 3, 1, 0)),
    ],
)
def test_six_calendar_months(created: datetime, ends: datetime) -> None:
    assert _retention.retention_ends(created, 6) == ends


def test_longest_six_months_is_184_days() -> None:
    assert _retention.longest_span_days(6) == 184


@pytest.mark.parametrize(("age_days", "deferred"), [(1, True), (-1, False)])
def test_the_erasure_gate_holds_a_key_for_calendar_months(
    tmp_path: Path, age_days: int, deferred: bool
) -> None:
    """A key one day short of six months is kept; one day past it is erased."""
    now = datetime.now(timezone.utc)
    # The newest creation time whose six months are over by now, give or take a day.
    created = now - timedelta(days=170)
    while _retention.retention_ends(created, 6) > now:
        created -= timedelta(days=1)
    created += timedelta(days=age_days)
    store = dek_store.DEKStore(tmp_path / "dek.db")
    store.get_or_create_dek("s@example.com")
    store._conn.execute("UPDATE data_subject_deks SET created_at = ?", (created.isoformat(),))
    store._conn.execute("UPDATE dek_last_used SET last_used_at = ?", (created.isoformat(),))
    store._conn.commit()

    receipt = store.erase_subject("s@example.com", capsule_ids=[], retention_months=6)

    assert isinstance(receipt, dek_store.ErasureDeferredReceipt) is deferred
