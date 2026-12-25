"""The call counts of a capsule manifest, as reports may add them up.

``capsule.yaml`` can hold anything under ``model_call_count``: the schema asks
for a non-negative integer, and nothing checks an edited or foreign manifest
before it is listed.
"""

from __future__ import annotations

#: Larger than any run's calls. A total over four million runs at this value is
#: still exact as a JSON number, and far inside SQLite's 64-bit ``SUM``.
MAX_COUNT = 2**31 - 1

#: Additive optional field of a report row and a runs total: how many of its runs
#: have a model or tool call count that is not in the total. Absent when none.
MISSING_COUNTS_FIELD = "runs_missing_counts"


def stored_count(value: object) -> int | None:
    """*value* as a call count, or ``None`` when it is not one.

    A count is a whole number from 0 to :data:`MAX_COUNT`; ``2.0`` is one, as it
    is to the schema, and ``True`` or ``"2"`` is not. ``None`` is never 0: a run
    whose count is unknown must not read as a run that made no calls.
    """
    if isinstance(value, float) and value.is_integer():  # never for inf or nan
        value = int(value)
    if isinstance(value, int) and not isinstance(value, bool) and 0 <= value <= MAX_COUNT:
        return value
    return None
