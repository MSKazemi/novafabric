"""The holds, WORM locks and records that a ``restore --force`` target already has.

The target's files are never overwritten: they are newer than the set. Leaving the
set's copy unread is not enough either, because it can hold what the target lost, and
a restore that reports success must have applied the set. So the files that can only
grow are merged (legal holds, WORM locks, erasure requests), and every other file
that differs is reported as not applied.
"""

from __future__ import annotations

import hashlib
import shutil
import sqlite3
import tempfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from novafabric._oneline import printable
from novafabric.backup._archive import open_set
from novafabric.backup.coverage import ERASURE_QUEUE_DB, REGISTRIES_DIR
from novafabric.backup.models import BackupMember
from novafabric.capsule._manifest_write import SealedCapsuleError
from novafabric.pii.erasure_queue import merge_queue
from novafabric.retention.actions import bounded_names
from novafabric.retention.holds import (
    HOLDS_FILENAME,
    WORM_DB_FILENAME,
    HoldStoreError,
    merge_ledger,
)
from novafabric.storage._local_worm import WormDatabaseUnreadableError, merge_worm_database

#: The lock of one ledger: it carries nothing that could be applied.
_LEDGER_LOCK = ".holds.lock"


@dataclass
class LiveStateMerge:
    """What became of the set's copies of files that the target home already has."""

    #: What the merge added or left as it was, one sentence each.
    applied: list[str] = field(default_factory=list)
    #: ``<member path>: <why>`` for everything of the set that is not in the home now.
    not_applied: list[str] = field(default_factory=list)


def merge_live_state(
    set_path: Path, home: Path, members: list[BackupMember], *, taken_at: str
) -> LiveStateMerge:
    """Merge the set's *members*, which *home* already has, into the files of *home*.

    *taken_at* is when the set was made: a hold released later stays released.
    """
    result = LiveStateMerge()
    differing = [
        m
        for m in members
        if PurePosixPath(m.path).name != _LEDGER_LOCK and not _same(home / m.path, m.sha256)
    ]
    if not differing:
        return result
    with open_set(set_path) as tar, tempfile.TemporaryDirectory(prefix="nova-restore-live-") as tmp:
        for index, member in enumerate(differing):
            live = home / member.path
            fh = tar.extractfile(member.path)
            if fh is None or not live.is_file():
                why = "is not in the archive" if fh is None else "is not a regular file here"
                result.not_applied.append(f"{printable(member.path)}: {why}")
                continue
            copy = Path(tmp) / f"{index}-{live.name}"
            with fh, copy.open("wb") as out:
                shutil.copyfileobj(fh, out)
            try:
                _merge_one(member.path, copy, live, taken_at, result)
            except (
                OSError,
                ValueError,
                TypeError,
                sqlite3.Error,
                HoldStoreError,
                SealedCapsuleError,
                WormDatabaseUnreadableError,
            ) as exc:
                result.not_applied.append(
                    f"{printable(member.path)}: cannot be merged "
                    f"({type(exc).__name__}: {printable(str(exc))})"
                )
    return result


def _merge_one(
    path: str, copy: Path, live: Path, taken_at: str, result: LiveStateMerge
) -> None:
    parts = PurePosixPath(path).parts
    shown = printable(path)
    in_registry = len(parts) == 3 and parts[0] == REGISTRIES_DIR
    if in_registry and parts[2] == HOLDS_FILENAME:
        ledger = merge_ledger(
            live, parts[1], copy.read_text(encoding="utf-8"), taken_at=taken_at
        )
        for ids, what in (
            (ledger.added, "added from the set, active here"),
            (ledger.released_since, "released after the set was taken, left released"),
            (ledger.stays_active, "released in the set only, left active"),
        ):
            if ids:
                result.applied.append(
                    f"{shown}: {len(ids)} hold(s) {what} ({bounded_names(list(ids))})"
                )
    elif in_registry and parts[2] == WORM_DB_FILENAME:
        added, extended, other_bytes = merge_worm_database(copy, live)
        if added or extended:
            result.applied.append(f"{shown}: {added} WORM lock(s) added, {extended} extended")
        if other_bytes:
            result.not_applied.append(
                f"{shown}: the stored bytes of {bounded_names(other_bytes)} differ; the home's "
                "are kept (the locks are merged)"
            )
    elif path == ERASURE_QUEUE_DB:
        queue = merge_queue(copy, live)
        if queue.added or queue.finished:
            result.applied.append(
                f"{shown}: {queue.added} erasure request(s) added, "
                f"{queue.finished} open one(s) finished"
            )
        if queue.conflicts:
            result.not_applied.append(
                f"{shown}: the home says otherwise about request(s) "
                f"{bounded_names(queue.conflicts)}"
            )
    else:
        result.not_applied.append(f"{shown}: the home has a different file, which is kept")


def _same(path: Path, sha256: str) -> bool:
    """Whether the regular file at *path* has the digest *sha256*; False when unknown."""
    try:
        if not path.is_file():  # never open a pipe
            return False
        with path.open("rb") as fh:
            digest = hashlib.sha256()
            for block in iter(lambda: fh.read(1 << 20), b""):
                digest.update(block)
    except OSError:
        return False
    return digest.hexdigest() == sha256.removeprefix("sha256:")
