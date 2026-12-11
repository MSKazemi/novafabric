"""Synthetic application-scoped clock, RNG and id source for corpus scenario S14.

The *application* owns these three sources. Their inputs are literals, so a replay that
sees different inputs does so on purpose, never by chance. Nothing here patches ``time``,
``random``, ``uuid`` or ``os.urandom``.

Expected values and verdicts are registered in ``PREREGISTRATION-S14.md``.
"""

from __future__ import annotations

import random
import uuid
from collections.abc import Collection
from datetime import datetime

SOURCES = ("clock", "rng", "uuid")

#: The inputs of each source as the recorded run saw them, and as a later run would.
RECORDED_INPUTS: dict[str, str | int] = {
    "clock": "2030-01-01T00:00:00+00:00",
    "rng": 1111,
    "uuid": "11111111-1111-4111-8111-111111111111",
}
CHANGED_INPUTS: dict[str, str | int] = {
    "clock": "2031-06-15T12:34:56+00:00",
    "rng": 2222,
    "uuid": "22222222-2222-4222-8222-222222222222",
}


def draw(changed: Collection[str]) -> dict[str, object]:
    """One reading of every source; the sources named in *changed* get the later inputs."""
    unknown = set(changed) - set(SOURCES)
    if unknown:
        raise ValueError(f"unknown source(s): {sorted(unknown)}")

    def pick(source: str) -> str | int:
        return (CHANGED_INPUTS if source in changed else RECORDED_INPUTS)[source]

    rng = random.Random(pick("rng"))
    return {
        "clock": datetime.fromisoformat(str(pick("clock"))).isoformat(),
        "rng": [rng.randrange(1_000_000) for _ in range(3)],
        "uuid": str(uuid.UUID(str(pick("uuid")))),
    }
