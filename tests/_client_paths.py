"""Whether anything was opened, listed or connected to under a name that a test sent."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

__all__ = ["MARK", "watched"]

#: In every path and host a test sends, and in nothing else.
MARK = "not-to-be-opened"
_EVENTS = frozenset(
    {"open", "os.listdir", "os.scandir", "socket.connect", "socket.getaddrinfo"}
)
_seen: list[str] | None = None
_hooked = False


def _record(event: str, args: tuple[Any, ...]) -> None:
    if _seen is not None and event in _EVENTS and MARK in repr(args):
        _seen.append(event)


@contextmanager
def watched() -> Iterator[list[str]]:
    """The events that named :data:`MARK` while the block ran."""
    global _seen, _hooked
    if not _hooked:
        sys.addaudithook(_record)  # it cannot be removed again
        _hooked = True
    _seen = found = []
    try:
        yield found
    finally:
        _seen = None
