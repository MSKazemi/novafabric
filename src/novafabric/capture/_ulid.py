from __future__ import annotations

import itertools
import os
import time

from ulid import ULID

#: Orders the ids of one process within a millisecond. It starts somewhere in the lower
#: half of its 40 bits, so it never runs out of them.
_sequence = itertools.count(int.from_bytes(os.urandom(5), "big") >> 1)


def new_ulid() -> str:
    """A new ULID string (26 characters, time-sortable), as used for run ids.

    It takes no lock. ``ULID()`` takes a non-reentrant one, and a capture released by the
    collector while this thread held it, wanting an id of its own, would wait for ever.
    """
    milliseconds = time.time_ns() // 1_000_000
    return str(ULID.from_bytes(
        milliseconds.to_bytes(6, "big")
        + next(_sequence).to_bytes(5, "big")
        + os.urandom(5)
    ))


def new_span_id() -> str:
    """A new random span id: 16 lowercase hex characters (8 random bytes)."""
    return os.urandom(8).hex()
