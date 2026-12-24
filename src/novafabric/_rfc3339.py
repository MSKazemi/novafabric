"""One answer to "is this text an RFC 3339 time?", for the envelope and the spool writer.

Go's reader refuses a whole event over a time it cannot parse, so what is accepted here is
within what Go reads. ``jsonschema`` checks ``date-time`` only when an
optional package is installed, so the schema alone accepted any text. Standard library only,
so the capture path can import it.
"""

from __future__ import annotations

import re
from datetime import datetime

_RFC3339_RE = re.compile(
    r"\d{4}-\d\d-\d\dT([01]\d|2[0-3]):[0-5]\d:[0-5]\d(\.\d+)?(Z|[+-]([01]\d|2[0-3]):[0-5]\d)",
    re.ASCII,
)


def is_rfc3339(value: str) -> bool:
    """Whether *value* is an RFC 3339 date-time that Python and Go both read.

    RFC 3339 also allows a lower-case ``t``/``z`` and a leap second (``:60``). Go refuses
    them, so they are refused here too.
    """
    if not _RFC3339_RE.fullmatch(value):
        return False
    try:
        datetime.fromisoformat(value)  # the calendar: no 30 February
    except ValueError:
        return False
    return True
