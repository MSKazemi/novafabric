"""Staging areas: one locked directory per running import or export, swept by the next.

A killed import leaves ``<store>/.import-staging/<import_id>/`` behind, and a killed export
``<evidence folder>/.export-staging/<export_id>/``. Each holds the same ``flock`` a live
capture does (:mod:`novafabric.capture._run_lock`) while it stages, so a later one can
remove what a dead one left without touching a running one.
"""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import time
from collections.abc import Callable
from pathlib import Path

from novafabric.capture import _run_lock

log = logging.getLogger(__name__)

IMPORT_STAGING = ".import-staging"
EXPORT_STAGING = ".export-staging"

#: A directory with no lock was left by a release that took none, or its owner could
#: not lock. Only age separates a dead one from a running one.
UNLOCKED_MIN_AGE_S = 24 * 60 * 60


def claim(folder: Path, name: str, *, area: str = IMPORT_STAGING) -> tuple[Path, int | None]:
    """Lock and name the staging directory *name* in *folder*, before it exists."""
    parent = folder / area
    # A store that cannot be written fails each member at unpack, with a receipt.
    with contextlib.suppress(OSError):
        parent.mkdir(parents=True, exist_ok=True)
    return parent / name, _run_lock.take(parent, name)


def discard(folder: Path, name: str, lock: int | None, *, area: str = IMPORT_STAGING) -> None:
    """Remove the staging directory *name* and let its lock go."""
    parent = folder / area
    shutil.rmtree(parent / name, ignore_errors=True)
    _run_lock.release(parent, name, lock)
    _remove_if_empty(parent)


def abandon(lock: int | None) -> None:
    """Let the lock go and leave the directory, for the next sweep to deal with."""
    if lock is not None:
        with contextlib.suppress(OSError):
            os.close(lock)


def sweep(
    folder: Path, *, area: str = IMPORT_STAGING, rescue: Callable[[Path], None] | None = None
) -> None:
    """Remove what dead owners left in *folder*. Best-effort: never fails the caller.

    *rescue* is called with each directory before it is removed. If it raises, the
    directory stays for the next sweep.
    """
    parent = folder / area
    if parent.is_symlink() or not parent.is_dir():
        return
    try:
        entries = list(parent.iterdir())
    except OSError:
        return
    names = {
        _run_lock.run_id_of(e) if e.name.endswith(_run_lock.LOCK_SUFFIX) else e.name
        for e in entries
        if not e.is_symlink()
    }
    for name in sorted(names - {"", ".", ".."}):
        _sweep_one(parent, name, rescue)
    _remove_if_empty(parent)


def _sweep_one(parent: Path, name: str, rescue: Callable[[Path], None] | None) -> None:
    staged = parent / name
    lock_file = _run_lock.lock_path(parent, name)
    if lock_file.exists():
        # Held by a running owner, or on a host whose lock this one cannot see.
        if _run_lock.is_held(lock_file) or _run_lock.is_detached(lock_file):
            return
    else:
        try:
            if time.time() - staged.lstat().st_mtime < UNLOCKED_MIN_AGE_S:
                return
        except OSError:
            return
    fd = _run_lock.take(parent, name)
    if fd is None:
        return  # cannot prove the owner is dead
    if staged.exists():
        if rescue is not None:
            try:
                rescue(staged)
            except Exception:  # noqa: BLE001 - a sweep never fails the caller
                log.exception("staging: %s is kept, it could not be dealt with", staged)
                abandon(fd)
                return
        log.warning("staging: removing what an unfinished run left in %s", staged)
    shutil.rmtree(staged, ignore_errors=True)
    _run_lock.release(parent, name, fd)


def _remove_if_empty(parent: Path) -> None:
    with contextlib.suppress(OSError):
        parent.rmdir()  # refuses a non-empty directory
