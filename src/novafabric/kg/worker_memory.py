"""How much memory a knowledge-graph worker may use, and how much it uses.

Kuzu can take memory without end while it closes a damaged store: over 1.3 GB in
about three seconds was measured. The server stops such a worker before the
machine runs out. The limit is on resident memory: Kuzu maps 8 TiB of address
space, so a limit on that would refuse every store.
"""
from __future__ import annotations

import os
from pathlib import Path

MAX_MEMORY_ENV = "NOVAFABRIC_KG_WORKER_MAX_MB"
#: A healthy worker needs about 170 MiB to read a store of 75 or 300 MB, and about
#: 0.9 MiB more for each edge it creates, which Kuzu frees only when it closes. It also
#: needs more with more cores, because Kuzu starts a thread for each: writing four edges to
#: an empty store peaked at 195 MiB with 1 thread, 213 with 12, 247 with 32, 294 with 64
#: and 330 with 96 (thread counts set by hand on a 12-core machine).
DEFAULT_MAX_MEMORY_MB = 4096
#: Below this a healthy worker would be stopped too.
MIN_MAX_MEMORY_MB = 512
#: An ingest over this share of the limit ends after the capsule it is at.
BATCH_SHARE = 4


class KGWorkerMemoryConfigError(ValueError):
    """``NOVAFABRIC_KG_WORKER_MAX_MB`` is not a whole number of MiB >= 512."""


def resolve_max_memory_mb() -> int:
    """The limit in MiB from ``NOVAFABRIC_KG_WORKER_MAX_MB``; the default when unset or blank.

    Raises:
        KGWorkerMemoryConfigError: the value is not a whole number, or is below the minimum.
    """
    text = os.environ.get(MAX_MEMORY_ENV, "").strip()
    if not text:
        return DEFAULT_MAX_MEMORY_MB
    if not (text.isascii() and text.isdigit() and len(text) <= 9):
        raise KGWorkerMemoryConfigError(
            f"{MAX_MEMORY_ENV}={text[:32]!r} is not a whole number of MiB "
            f"(minimum {MIN_MAX_MEMORY_MB}, default {DEFAULT_MAX_MEMORY_MB})"
        )
    value = int(text)
    if value < MIN_MAX_MEMORY_MB:
        raise KGWorkerMemoryConfigError(
            f"{MAX_MEMORY_ENV}={value} is below the minimum of {MIN_MAX_MEMORY_MB} MiB; "
            "there is no unbounded setting, set a larger number instead"
        )
    return value


def resident_mb(pid: int) -> int | None:
    """The resident memory of process *pid* in MiB, or None where it cannot be read.

    Only Linux has ``/proc/<pid>/statm``; elsewhere there is no limit.
    """
    try:
        pages = int(Path(f"/proc/{pid}/statm").read_bytes().split()[1])
    except (OSError, ValueError, IndexError):
        return None
    return pages * os.sysconf("SC_PAGE_SIZE") >> 20
