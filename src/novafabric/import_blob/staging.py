"""The import staging area: one locked directory per running import, swept by the next.

A killed import leaves ``<store>/.import-staging/<import_id>/`` behind. Each import holds
the same ``flock`` a live capture does (:mod:`novafabric.capture._run_lock`) while it
stages, so a later import can remove what a dead one left without touching a running one.
"""

from __future__ import annotations

import contextlib
import logging
import shutil
import time
from pathlib import Path

from novafabric.capture import _run_lock

log = logging.getLogger(__name__)

STAGING_DIR_NAME = ".import-staging"

#: A directory with no lock was left by a release that took none, or its importer could
#: not lock. Only age separates a dead one from a running one.
UNLOCKED_MIN_AGE_S = 24 * 60 * 60


def claim(store: Path, import_id: str) -> tuple[Path, int | None]:
    """Lock and name the staging directory of *import_id*, before it exists."""
    parent = store / STAGING_DIR_NAME
    # A store that cannot be written fails each member at unpack, with a receipt.
    with contextlib.suppress(OSError):
        parent.mkdir(parents=True, exist_ok=True)
    return parent / import_id, _run_lock.take(parent, import_id)


def discard(store: Path, import_id: str, lock: int | None) -> None:
    """Remove the staging directory of *import_id* and let its lock go."""
    parent = store / STAGING_DIR_NAME
    shutil.rmtree(parent / import_id, ignore_errors=True)
    _run_lock.release(parent, import_id, lock)
    _remove_if_empty(parent)


def sweep(store: Path) -> None:
    """Remove what dead imports left in *store*. Best-effort: never fails an import."""
    parent = store / STAGING_DIR_NAME
    if parent.is_symlink() or not parent.is_dir():
        return
    try:
        entries = list(parent.iterdir())
    except OSError:
        return
    ids = {
        _run_lock.run_id_of(e) if e.name.endswith(_run_lock.LOCK_SUFFIX) else e.name
        for e in entries
        if not e.is_symlink()
    }
    for import_id in sorted(ids - {"", ".", ".."}):
        _sweep_one(parent, import_id)
    _remove_if_empty(parent)


def _sweep_one(parent: Path, import_id: str) -> None:
    staged = parent / import_id
    lock_file = _run_lock.lock_path(parent, import_id)
    if lock_file.exists():
        # Held by a running import, or on a host whose lock this one cannot see.
        if _run_lock.is_held(lock_file) or _run_lock.is_detached(lock_file):
            return
    else:
        try:
            if time.time() - staged.lstat().st_mtime < UNLOCKED_MIN_AGE_S:
                return
        except OSError:
            return
    fd = _run_lock.take(parent, import_id)
    if fd is None:
        return  # cannot prove the import is dead
    if staged.exists():
        log.warning("import: removing staging left by an unfinished import %s", import_id)
    shutil.rmtree(staged, ignore_errors=True)
    _run_lock.release(parent, import_id, fd)


def _remove_if_empty(parent: Path) -> None:
    with contextlib.suppress(OSError):
        parent.rmdir()  # refuses a non-empty directory
