"""What counts as a number when a stored value can decide a gate."""

from __future__ import annotations

import math


def finite_number(value: object) -> float | None:
    """*value* as a finite float, else None.

    None for a string, a bool (an ``int`` subclass, so ``True`` would read as 1.0), NaN,
    an infinity, or an integer too large for a float. Every comparison with NaN is False,
    so a gate that does not refuse it can be passed by it.
    """
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None
