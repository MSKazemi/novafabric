"""Where a reconnecting event-stream client left off.

A standard client repeats the last ``id:`` it saw in a ``Last-Event-ID`` request header.
Shared by the numbered streams of ``nova serve`` and ``nova server``.
"""

from __future__ import annotations

__all__ = ["next_event_index"]

#: Longer than any stream counts, and short enough that ``int`` and ``str`` accept it.
_MAX_DIGITS = 18


def next_event_index(last_event_id: str | None) -> int:
    """The index after *last_event_id*; 0, the start, for none or one no stream sent."""
    if (
        last_event_id is None
        or len(last_event_id) > _MAX_DIGITS
        or not (last_event_id.isascii() and last_event_id.isdigit())
    ):
        return 0
    return int(last_event_id) + 1
