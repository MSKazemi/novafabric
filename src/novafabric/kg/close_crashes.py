"""The count of workers that crashed while closing a knowledge-graph store.

Kept in a small JSON file beside the store, so ``nova doctor``, another process
than the server that saw the crash, can report it. The store itself cannot hold
it: writing to the store is what crashed. A new store starts without one.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from novafabric._safe_path import atomic_write_bytes

logger = logging.getLogger(__name__)

#: Starts with the store's name, so what moves or restores the store takes it along.
_SUFFIX = ".close-crashes.json"
_MAX_BYTES = 4096


@dataclass(frozen=True)
class CloseCrashes:
    """How often a worker crashed closing this store, and when last."""

    count: int
    last_at: str


def _path(store_path: Path) -> Path:
    return store_path.with_name(store_path.name + _SUFFIX)


def read_close_crashes(store_path: Path) -> CloseCrashes | None:
    """The record beside *store_path*, or None when there is none.

    Raises:
        OSError: the file is there but cannot be read.
        ValueError: the file is not such a record.
    """
    try:
        with _path(store_path).open("rb") as file:
            raw = file.read(_MAX_BYTES + 1)
    except FileNotFoundError:
        return None
    if len(raw) > _MAX_BYTES:
        raise ValueError("the close-crash record is too large")
    data = json.loads(raw)
    count = data.get("count") if isinstance(data, dict) else None
    if type(count) is not int or count < 1:
        raise ValueError("the close-crash record has no count")
    return CloseCrashes(count=count, last_at=str(data.get("last_at", "")))


def record_close_crash(store_path: Path) -> int | None:
    """Count one more crash; return the new count, or None if it could not be written.

    Never raises: failing to count a crash must not lose the work that survived it.
    """
    try:
        try:
            before = read_close_crashes(store_path)
        except ValueError:
            before = None  # damaged: start again rather than never count
        count = (before.count if before else 0) + 1
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        data = json.dumps({"count": count, "last_at": now}).encode() + b"\n"
        atomic_write_bytes(_path(store_path), data, mode=0o600)
    except OSError as exc:
        logger.warning("Could not record the crash for `nova doctor`: %s", exc)
        return None
    return count


def forget_close_crashes(store_path: Path) -> None:
    """Remove the record of an earlier store: *store_path* is about to be created."""
    try:
        _path(store_path).unlink(missing_ok=True)
    except OSError as exc:
        logger.warning("Could not remove the crash record of an earlier store: %s", exc)
