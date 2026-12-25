"""Bounds for filtering stored UTC timestamps as text.

The indexes and report tables hold ISO 8601 text in UTC, written with ``+00:00``
or ``Z`` and with or without a fraction, and are filtered with ``>=`` / ``<=``.
A caller's bound compared as it was typed is wrong: a date-only upper bound sorts
before every time on that day, and another offset is compared digit by digit.
These helpers turn a bound into text that orders correctly against every UTC
spelling. A value that is not ISO 8601 is returned unchanged.
"""

from __future__ import annotations

from datetime import UTC, date, datetime

#: Sorts after every character an ISO 8601 timestamp can contain.
_AFTER_ANY = "~"


def _utc_text(value: str) -> str | None:
    """*value* as UTC ``YYYY-MM-DDTHH:MM:SS[.ffffff]`` without a suffix; naive is UTC."""
    try:
        moment = datetime.fromisoformat(value)
        if moment.tzinfo is not None:
            moment = moment.astimezone(UTC).replace(tzinfo=None)
    except (ValueError, OverflowError):
        return None
    return moment.isoformat()


def _is_date(value: str) -> bool:
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def stored_time(value: object) -> object:
    """A manifest timestamp as the run lists and the runs index hold it.

    YAML reads an unquoted timestamp as a ``datetime`` or ``date`` (or a bare
    number), which JSON cannot write and cannot be compared with the text of a
    quoted one. Any other value is returned unchanged.
    """
    if isinstance(value, date):  # a datetime is a date
        return value.isoformat()
    if isinstance(value, int | float):
        try:
            return str(value)
        except ValueError:  # an integer past Python's digit limit: it names no time
            return value
    return value


def lower_bound(value: str) -> str:
    """Text for ``stored >= bound``."""
    if _is_date(value):
        return value
    return _utc_text(value) or value


def upper_bound(value: str) -> str:
    """Text for ``stored <= bound``: a date covers its whole day, a time its whole second."""
    text = value if _is_date(value) else _utc_text(value)
    return value if text is None else text + _AFTER_ANY
