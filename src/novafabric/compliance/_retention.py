"""Calendar-month retention periods, shared by the erasure gate and the Art. 12 report."""

from __future__ import annotations

import calendar
import math
from datetime import datetime, timedelta, timezone


def retention_ends(created_at: datetime, months: int) -> datetime:
    """The instant a retention of *months* calendar months from *created_at* is over.

    Same day and time, *months* later. Where that month has no such day (29 August
    plus six months), the period lasts through the month's last day, never less:
    a fixed number of days would let some records go too early.
    """
    start = created_at.astimezone(timezone.utc)
    year, month = divmod(start.year * 12 + start.month - 1 + months, 12)
    last = calendar.monthrange(year, month + 1)[1]
    if start.day <= last:
        return start.replace(year=year, month=month + 1)
    end = datetime(year, month + 1, last, tzinfo=timezone.utc)
    return end + timedelta(days=1)


def longest_span_days(months: int) -> int:
    """The most days *months* calendar months can cover, from any start date.

    A retention declared in days meets the period for every record only from this
    many days up. Four years of start dates include a leap day.
    """
    first = datetime(2023, 1, 1, tzinfo=timezone.utc)
    return max(
        math.ceil((retention_ends(day, months) - day) / timedelta(days=1))
        for day in (first + timedelta(days=n) for n in range(4 * 365 + 1))
    )
