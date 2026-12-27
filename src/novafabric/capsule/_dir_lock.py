"""The capsule directories whose ``flock`` this thread has.

``flock`` conflicts between two descriptors of one process, so a thread that has a
capsule directory locked and locks it again waits for itself. The locks that are held
around writes of a capsule's files (the score turn and the relist lock) are one lock,
and each asks here first.
"""

from __future__ import annotations

import os
import threading

_held = threading.local()


def held_directories() -> set[tuple[int, int]]:
    """What this thread has locked, as :func:`directory_key`; the holder adds and drops."""
    held: set[tuple[int, int]] = _held.__dict__.setdefault("directories", set())
    return held


def directory_key(descriptor: int) -> tuple[int, int]:
    """``(st_dev, st_ino)`` of the open directory, the same by whichever path it came."""
    info = os.fstat(descriptor)
    return (info.st_dev, info.st_ino)
