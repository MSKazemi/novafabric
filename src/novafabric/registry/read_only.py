# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Read the registry database without creating or changing it.

:func:`~novafabric.registry.store.get_read_connection` is for a command: it opens an
existing registry for writing and its caller creates the tables it needs. A caller that
must change nothing uses :func:`read_registry`: a missing file, and a table the file does
not have, read as empty and are not created.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeVar

from novafabric._sqlite_snapshot import CopyLimit, read_without_writing
from novafabric._sqlite_util import database_is_absent

__all__ = [
    "RowLimit",
    "open_in_use",
    "read_registry",
    "reading",
    "stored_bytes",
    "stored_rows",
]

_T = TypeVar("_T")
#: Creates the tables one module keeps in the registry.
Schema = Callable[[sqlite3.Connection], None]

#: How long one read waits for another process's lock.
_BUSY_SECONDS = 2.0
#: The largest registry read from a copy, which takes its size on disk and in memory.
_MOST_COPIED_BYTES = 64 * 1024 * 1024


@dataclass
class RowLimit:
    """How much one answer reads: *rows* of each list, and *size* bytes of them all."""

    rows: int
    size: int
    #: Whether a row was left out.
    cut: bool = False

    @property
    def is_full(self) -> bool:
        """Whether a row was left out for its size. No later row is read then."""
        return self.size < 0


def stored_bytes(conn: sqlite3.Connection, table: str, rowid: int) -> int:
    """The size of the texts of one row of *table*, which are not read."""
    columns = [column[0] for column in conn.execute(f"SELECT * FROM {table} LIMIT 0").description]
    kinds = conn.execute(
        f"SELECT {', '.join(f'typeof({name})' for name in columns)} FROM {table} WHERE rowid = ?",
        (rowid,),
    ).fetchone()
    size = 0
    for name, kind in zip(columns, kinds or (), strict=False):
        if kind in ("text", "blob"):  # a number has no size and cannot be opened
            with conn.blobopen(table, name, rowid, readonly=True) as stored:
                size += len(stored)
    return size


def stored_rows(
    conn: sqlite3.Connection,
    table: str,
    which: str,
    params: tuple[Any, ...],
    limit: RowLimit | None,
    *,
    every_row: bool = False,
) -> Iterator[sqlite3.Row]:
    """The rows of *table* that the SQL *which* selects, in its order, up to *limit*.

    The first row over *limit* ends the list and is not read. *every_row* leaves only the
    limit on the size.
    """
    if limit is None:
        yield from conn.execute(f"SELECT * FROM {table} {which}", params).fetchall()
        return
    most = -1 if every_row else limit.rows + 1  # -1: no limit
    # In their order without their texts, which a sort would hold.
    found = conn.execute(f"SELECT rowid FROM {table} {which} LIMIT ?", (*params, most)).fetchall()
    for number, (rowid,) in enumerate(found):
        if every_row or number < limit.rows:
            limit.size -= 0 if limit.is_full else stored_bytes(conn, table, rowid)
        if limit.is_full or (number == limit.rows and not every_row):
            limit.cut = True
            return
        yield conn.execute(f"SELECT * FROM {table} WHERE rowid = ?", (rowid,)).fetchone()


@contextmanager
def reading(
    conn: sqlite3.Connection | None, open_own: Callable[[], sqlite3.Connection]
) -> Iterator[sqlite3.Connection]:
    """*conn*, left open, or else a connection from *open_own*, closed afterwards."""
    if conn is not None:
        yield conn
        return
    with closing(open_own()) as own:
        yield own


def read_registry(
    db_path: Path,
    schemas: tuple[Schema, ...],
    query: Callable[[sqlite3.Connection], _T],
    *,
    deadline: float | None = None,
) -> _T:
    """``query(connection)`` on the registry at *db_path*, which is not changed.

    The connection cannot write. *schemas* create the tables that *query* names; each one
    the registry lacks is an empty temporary table of this connection. *query* sees one
    committed state and must be safe to repeat.

    A connection to an idle WAL database creates its ``-wal`` and ``-shm`` files, also
    with ``mode=ro``. So that is used only while both exist, which is the case as long as
    a server or another command has the registry open, and
    :mod:`novafabric._sqlite_snapshot` reads it otherwise. A copy that it needs, and
    the wait for one that another thread makes, stop at *deadline*, a ``time.monotonic()``.

    Raises:
        TimeoutError: a copy was not made by *deadline*.
        SnapshotTooLargeError: only a copy can be read now, and it would be too large.
        OSError, sqlite3.Error: the registry cannot be read this way.
    """
    with closing(sqlite3.connect(":memory:", isolation_level=None)) as empty:
        empty.row_factory = sqlite3.Row
        for create in schemas:
            create(empty)
        if database_is_absent(db_path):
            empty.execute("PRAGMA query_only=ON")
            return query(empty)

        def prepared(conn: sqlite3.Connection) -> _T:
            conn.execute(f"PRAGMA busy_timeout={_BUSY_SECONDS * 1000:.0f}")
            _add_missing_tables(conn, empty)
            conn.execute("BEGIN")
            return query(conn)

        live = open_in_use(db_path)
        if live is not None:
            with closing(live):
                return prepared(live)
        limit = CopyLimit(_MOST_COPIED_BYTES, deadline)
        return read_without_writing(db_path, prepared, limit=limit)


def open_in_use(db_path: Path) -> sqlite3.Connection | None:
    """A read-only connection to a WAL database that is in use; ``None`` if it is not."""
    db = db_path.resolve()
    if not all(Path(f"{db}{suffix}").exists() for suffix in ("-wal", "-shm")):
        return None
    try:
        conn = sqlite3.connect(
            # readonly_shm: opened without the flag, a -shm removed meanwhile is created.
            f"{db.as_uri()}?mode=ro&readonly_shm=1",
            uri=True,
            timeout=_BUSY_SECONDS,
        )
    except sqlite3.OperationalError:
        return None
    try:
        conn.execute("SELECT 1 FROM main.sqlite_master LIMIT 1").fetchone()
    except sqlite3.OperationalError:  # the last writer closed it since the check
        conn.close()
        return None
    return conn


def _add_missing_tables(conn: sqlite3.Connection, empty: sqlite3.Connection) -> None:
    """Give *conn* an empty temporary table for each table that only *empty* has."""
    conn.row_factory = sqlite3.Row
    conn.isolation_level = None
    conn.execute("PRAGMA query_only=OFF")  # it stops temporary tables too; mode=ro stays
    conn.execute("PRAGMA temp_store=MEMORY")
    tables = "SELECT name FROM main.sqlite_master WHERE type = 'table'"
    present = {row["name"] for row in conn.execute(tables)}
    for (name,) in empty.execute(tables).fetchall():
        if name in present or name.startswith("sqlite_"):
            continue
        columns = ", ".join(
            f'"{column["name"]}"' for column in empty.execute(f'PRAGMA table_info("{name}")')
        )
        conn.execute(f'CREATE TEMP TABLE IF NOT EXISTS "{name}" ({columns})')
    conn.execute("PRAGMA query_only=ON")
