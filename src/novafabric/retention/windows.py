# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Retention-window parsing and due-date computation (ADR-0134, stdlib only).

A ``window`` is either an ISO-8601 duration (``P1825D``) measured from the
item's ``created_at``, or an absolute RFC 3339 date (``2031-01-01``).
Years and months are calendar years and months, counted the same way as the PII
erasure gate and the EU AI Act Art. 12 floor
(:func:`~novafabric.compliance._retention.retention_ends`); the rest of the
duration is added after them. All computation is UTC.

A duration too large for :class:`~datetime.timedelta` is a :class:`WindowParseError`.
A due date past the last representable instant (``created_at`` plus a long window
such as ``P10000Y``) is :data:`NEVER_DUE`: the item is never due, so nothing is
ever acted on because of an overflow.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone

from novafabric.compliance._retention import retention_ends

_DURATION_RE = re.compile(
    r"^P(?!\Z)(?:(?P<years>[0-9]+)Y)?(?:(?P<months>[0-9]+)M)?(?:(?P<weeks>[0-9]+)W)?"
    r"(?:(?P<days>[0-9]+)D)?"
    r"(?:T(?!\Z)(?:(?P<hours>[0-9]+)H)?(?:(?P<minutes>[0-9]+)M)?(?:(?P<seconds>[0-9]+)S)?)?\Z"
)
_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")

#: Due date of a window that ends after ``datetime.max``: never reached, never due.
NEVER_DUE = datetime.max.replace(tzinfo=timezone.utc)


class WindowParseError(ValueError):
    """Raised when a retention window or duration string is malformed."""


def parse_iso_duration(value: str) -> timedelta:
    """Parse an ISO-8601 duration (``P30D``, ``P1Y6M``, ``PT12H``) into a timedelta.

    Years count as 365 days and months as 30 days here, because a
    :class:`~datetime.timedelta` has no calendar. Use this to validate a
    duration; :func:`compute_due_at` counts calendar years and months.

    Raises:
        WindowParseError: if *value* is not a valid non-empty ISO-8601 duration,
            or is too large for a :class:`~datetime.timedelta` (more than
            999,999,999 days, or a number Python will not convert).
    """
    m = _DURATION_RE.match(value)
    if m is None:
        raise WindowParseError(f"invalid ISO-8601 duration: {value!r}")
    try:
        parts = {k: int(v) for k, v in m.groupdict().items() if v is not None}
        if not parts:
            raise WindowParseError(f"empty ISO-8601 duration: {value!r}")
        return timedelta(
            days=parts.get("years", 0) * 365
            + parts.get("months", 0) * 30
            + parts.get("weeks", 0) * 7
            + parts.get("days", 0),
            hours=parts.get("hours", 0),
            minutes=parts.get("minutes", 0),
            seconds=parts.get("seconds", 0),
        )
    except WindowParseError:
        raise
    except (OverflowError, ValueError) as exc:
        # OverflowError: timedelta's 999,999,999-day limit. ValueError: int()'s
        # digit limit. Both used to escape the RetentionBinding validator as a
        # traceback instead of a malformed-binding error.
        raise WindowParseError(
            f"ISO-8601 duration out of range: {value[:64]!r}"
            + ("..." if len(value) > 64 else "")
        ) from exc


def parse_window(value: str) -> timedelta | date:
    """Parse a binding ``window``: an ISO-8601 duration or an absolute date.

    Raises:
        WindowParseError: if *value* is neither form.
    """
    if _DATE_RE.match(value):
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise WindowParseError(f"invalid absolute date: {value!r}") from exc
    return parse_iso_duration(value)


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def compute_due_at(window: str, created_at: datetime) -> datetime:
    """Return the UTC datetime at which an item created at *created_at* becomes due.

    Duration windows are measured from ``created_at``; absolute dates are due
    at 00:00:00 UTC on that date. A due date beyond ``datetime.max`` (a long
    window such as ``P10000Y``, or a far-future ``created_at`` in a manifest) is
    :data:`NEVER_DUE` rather than an ``OverflowError``: one such item used to
    abort the whole ``nova retention`` plan with a traceback.
    """
    parsed = parse_window(window)
    if isinstance(parsed, timedelta):
        match = _DURATION_RE.match(window)
        assert match is not None  # parse_window accepted it as a duration
        years, months = int(match["years"] or 0), int(match["months"] or 0)
        rest = parsed - timedelta(days=years * 365 + months * 30)
        try:
            return retention_ends(_as_utc(created_at), years * 12 + months) + rest
        except (OverflowError, ValueError):  # past datetime.max
            return NEVER_DUE
    return datetime(parsed.year, parsed.month, parsed.day, tzinfo=timezone.utc)


def is_due(window: str, created_at: datetime, now: datetime) -> bool:
    """True when ``now (UTC) >= due_at`` for the given window and creation time."""
    return _as_utc(now) >= compute_due_at(window, created_at)
