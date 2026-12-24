"""Tell a full volume from any other failed write, and say what to do about it."""

from __future__ import annotations

import errno
import sqlite3

#: SQLite could not make the ``-shm`` file of a WAL database larger. Its documentation
#: gives a full volume as the cause, and a volume with no free block answers this
#: ("disk I/O error"), not ``SQLITE_FULL``.
_SQLITE_IOERR_SHMSIZE = 4874

#: For the offline commands that delete. The HTTP routes answer 507 ``storage_full``.
DELETE_ADVICE = (
    "The volume is full. A delete first needs a little free space itself, for its marker, "
    "the database journal and the audit entry. Free a few megabytes outside NovaFabric or "
    "grow the volume, then run this command again. Do not remove capsule directories by "
    "hand: that leaves no audit entry."
)


def is_full_volume(exc: BaseException | None) -> bool:
    """Whether *exc* says that the volume, or the user's quota on it, is full."""
    if isinstance(exc, OSError):
        return exc.errno in (errno.ENOSPC, errno.EDQUOT)
    code = getattr(exc, "sqlite_errorcode", None) or 0
    # The low byte is the primary code, the rest says more about it.
    return code & 0xFF == sqlite3.SQLITE_FULL or code == _SQLITE_IOERR_SHMSIZE


def caused_by_full_volume(exc: BaseException | None) -> bool:
    """:func:`is_full_volume` of *exc* or of an error it was raised from."""
    seen: set[int] = set()
    while exc is not None and id(exc) not in seen:
        if is_full_volume(exc):
            return True
        seen.add(id(exc))
        exc = exc.__cause__
    return False
