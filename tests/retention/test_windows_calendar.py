"""A month or year window is a calendar period, never a fixed number of days."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from novafabric.retention.windows import NEVER_DUE, compute_due_at, is_due


def _at(year: int, month: int, day: int, hour: int = 0) -> datetime:
    return datetime(year, month, day, hour, tzinfo=timezone.utc)


@pytest.mark.parametrize(
    ("window", "created", "due"),
    [
        ("P6M", _at(2026, 3, 1), _at(2026, 9, 1)),
        ("P1M", _at(2026, 1, 31), _at(2026, 3, 1)),
        ("P1M", _at(2028, 1, 31), _at(2028, 3, 1)),
        ("P1M", _at(2026, 2, 1), _at(2026, 3, 1)),
        ("P1Y", _at(2028, 2, 29, 9), _at(2029, 3, 1)),
        ("P4Y", _at(2027, 1, 1), _at(2031, 1, 1)),
        ("P1Y1M2DT3H", _at(2026, 1, 15), _at(2027, 2, 17, 3)),
    ],
)
def test_due_date_is_the_calendar_date(window: str, created: datetime, due: datetime) -> None:
    assert compute_due_at(window, created) == due
    assert is_due(window, created, due)
    assert not is_due(window, created, due - timedelta(seconds=1))


@pytest.mark.parametrize("window", ["P10000Y", "P120000M", "P7999Y12M", "P7973Y11M31D"])
def test_past_the_last_year_is_never_due(window: str) -> None:
    assert compute_due_at(window, _at(2026, 1, 31)) == NEVER_DUE
