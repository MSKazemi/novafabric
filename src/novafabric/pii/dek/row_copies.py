"""The copies of key rows under ``<home>/dek-row-backups/``, at the time of an erasure.

``nova pii dek-rows`` copies a row, with its key, there before it repairs or removes it
(ADR-0417). Destroying the row in ``dek.db`` does not reach such a copy, so an erasure
deletes the copies of the subject's key, and counts those it cannot delete or cannot judge.
A copy is of the subject when it names the subject or holds the same key. A restore that
repeats an erasure takes only those that hold the key it destroys again.
"""

from __future__ import annotations

import os
import sqlite3
import stat
from collections.abc import Iterable
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from novafabric.pii.dek.dek_rows import BUSY_TIMEOUT_S, ROW_BACKUP_DIR


def row_copies_notice(count: int) -> str:
    """What an erasure says when *count* copies may still hold a key of the subject."""
    return (
        f"{count} file(s) in {ROW_BACKUP_DIR}/ of the NovaFabric home may still hold a key of "
        "this subject: each could not be read, shows no subject, or could not be deleted. Check "
        "them and delete them"
    )


@dataclass(frozen=True)
class RowCopy:
    """A copy that is of the subject."""

    path: Path
    #: None when the key or the time in the copy cannot be read.
    dek_hex: str | None
    created_at: str | None


@dataclass
class RowCopies:
    """The copies of a home, as they concern one subject."""

    matched: list[RowCopy] = field(default_factory=list)
    #: Files that may be a copy of the subject's key, and cannot be told or deleted.
    unchecked: int = 0
    #: With ``only_key``: files that name the subject and hold another key; they stay.
    other_key: int = 0

    def split(self, dek_hex: str | None) -> tuple[RowCopies, RowCopies]:
        """The copies that hold *dek_hex*, with the unchecked count; and all the others."""
        key = None if dek_hex is None else dek_hex.lower()
        same = [c for c in self.matched if key is not None and (c.dek_hex or "").lower() == key]
        rest = [c for c in self.matched if c not in same]
        return RowCopies(same, self.unchecked), RowCopies(rest)

    def delete(self) -> int:
        """Delete the matched copies; returns how many files may still hold the key."""
        left = self.unchecked
        for copy in self.matched:
            try:
                for side in ("-journal", "-wal", "-shm"):
                    copy.path.with_name(copy.path.name + side).unlink(missing_ok=True)
                copy.path.unlink(missing_ok=True)
            except OSError:
                left += 1
        if self.matched:
            try:  # a delete that is not on disk can come back after a crash
                fd = os.open(self.matched[0].path.parent, os.O_RDONLY)
                try:
                    os.fsync(fd)
                finally:
                    os.close(fd)
            except OSError:
                left += len(self.matched)
        return left


def _text(raw: object) -> str | None:
    if not isinstance(raw, bytes):
        return None
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def _is_key(raw: bytes | None) -> bool:
    return raw is not None and len(raw) == 64 and raw.isascii()


def _read(path: Path) -> list[tuple[str | None, bytes | None, str | None]]:
    """``(subject, key, created_at)`` of each row of *path*; nothing is written."""
    uri = f"file:{quote(str(path.absolute()))}?mode=ro"
    with closing(sqlite3.connect(uri, uri=True, timeout=BUSY_TIMEOUT_S)) as conn:
        rows = conn.execute(
            "SELECT typeof(subject_id), CAST(subject_id AS BLOB), CAST(dek_hex AS BLOB), "
            "CAST(created_at AS BLOB) FROM data_subject_deks"
        ).fetchall()
    return [
        ((_text(name) or None) if kind == "text" else None, key, _text(created))
        for kind, name, key, created in rows
    ]


def find_row_copies(
    home: Path,
    subject_id: str | bytes,
    dek_hex: object = None,
    *,
    other_keys: Iterable[object] = (),
    only_key: bool = False,
) -> RowCopies:
    """The copies under *home* of the key of *subject_id*, which is *dek_hex* when known.

    *other_keys* are the keys that ``dek.db`` holds for other subjects whose names can be read:
    a copy without a readable name that holds one of them is not of this subject.

    With *only_key*, a copy is matched by *dek_hex* alone, not by the name: the subject may
    have been captured again, and a copy of that later key can be the only one.
    """
    found = RowCopies()
    directory = home / ROW_BACKUP_DIR
    try:
        if not stat.S_ISDIR(directory.lstat().st_mode):
            found.unchecked = 1  # nothing is deleted through a link
            return found
        names = set(os.listdir(directory))
    except FileNotFoundError:
        return found
    except OSError:
        found.unchecked = 1
        return found
    own = dek_hex.lower().encode() if isinstance(dek_hex, str) else None
    others = {key.lower().encode() for key in other_keys if isinstance(key, str)}
    for name in sorted(names):
        path = directory / name
        base, dash, side = name.rpartition("-")
        if dash and side in ("journal", "wal", "shm"):
            if base not in names and side != "shm":
                found.unchecked += 1
            continue
        try:
            state = path.lstat()
            if stat.S_ISREG(state.st_mode) and state.st_size == 0:
                continue  # holds no key
            if not stat.S_ISREG(state.st_mode):
                found.unchecked += 1
                continue
            rows = _read(path)
        except (OSError, ValueError, sqlite3.Error):  # ValueError: a name not UTF-8
            found.unchecked += 1
            continue
        mine = [
            row for row in rows
            if (row[0] == subject_id and not only_key)
            or (own is not None and (row[1] or b"").lower() == own)
        ]
        named = [row for row in rows if only_key and row[0] == subject_id]
        if named and not mine:
            # "Another" only when both keys can be read: else it may be the one asked for.
            if own is not None and len(rows) == 1 and _is_key(named[0][1]):
                found.other_key += 1
            else:
                found.unchecked += 1
        elif mine and len(rows) == 1:  # more rows: not a copy of ours, others' keys are in it
            _, key, created = mine[0]
            found.matched.append(
                RowCopy(path, key.decode() if key and _is_key(key) else None, created)
            )
        elif mine or not rows or any(
            row[0] is None and (row[1] or b"").lower() not in others for row in rows
        ):
            found.unchecked += 1
    return found


def newest_creation(copies: list[RowCopy]) -> datetime | None:
    """When the newest of *copies* was made; None when that of one cannot be read.

    Raises:
        ValueError: a time is not a timestamp with a time zone.
    """
    times: list[datetime] = []
    for copy in copies:
        if copy.created_at is None:
            return None
        made = datetime.fromisoformat(copy.created_at)
        if made.tzinfo is None:
            raise ValueError("a time without a zone")
        times.append(made)
    return max(times)
