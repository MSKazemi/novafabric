"""SQLite-to-Postgres migration logic for ``nova migrate-to-postgres``.

Reads all rows from the registry tables in a source SQLite database (assets,
eval results, the lineage index, and the append-only ``asset_status_history``
that ``nova rollback`` reads) and writes them into a target Postgres database
via psycopg3 using ``INSERT … ON CONFLICT DO NOTHING`` (idempotent upsert
semantics).

Design constraints
------------------
- No ORM: raw SQL via ``sqlite3`` (source) and ``psycopg3`` (target).
- Source SQLite is never modified or deleted.
- Migration is idempotent: a second run after a partial run adds only the
  missing rows.
- ``--dry-run`` reads from SQLite and reports what would be written without
  opening a Postgres connection.

Exit-code conventions (used by the CLI layer)
---------------------------------------------
0 — success (all row counts verified, every source row found by primary key,
    and a status-history row found there equal in every column)
1 — verification failure (row counts do not match, or a source row was skipped
    on a collision with another row and is not in Postgres)
2 — connection / import error
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

# ── Column definitions per table ─────────────────────────────────────────────
# The order must match the SELECT order used in _read_table().

_TABLE_COLUMNS: dict[str, tuple[str, ...]] = {
    "assets": (
        "id",
        "name",
        "asset_type",
        "version",
        "status",
        "spec_json",
        "git_commit_sha",
        "created_at",
        "promoted_at",
        "promoted_by",
        "forced_promotion",
    ),
    "eval_results": (
        "id",
        "asset_id",
        "suite_name",
        "passed",
        "score_json",
        "run_at",
    ),
    "lineage_nodes": (
        "node_id",
        "kind",
        "ref",
        "first_seen_capsule_run_id",
        "payload",
    ),
    "lineage_edges": (
        "edge_id",
        "edge_type",
        "source_id",
        "target_id",
        "capsule_run_id",
        "confidence",
        "created_at",
        "payload",
    ),
    # Append-only lifecycle history (registry/store.py). The SQLite row ids are
    # copied as-is: they are the conflict key that makes a re-run add nothing,
    # and they carry the order of the transitions.
    "asset_status_history": (
        "id",
        "asset_name",
        "version",
        "from_status",
        "to_status",
        "changed_at",
        "changed_by",
        "via",
        "asset_id",
        "spec_sha256",
    ),
}

# Nullable columns added to a table after it first shipped. A source registry
# from before the column existed is read with NULL in its place: the source is
# opened read-only, so the registry's own ALTER TABLE never runs on it.
_ADDITIVE_NULLABLE_COLUMNS: dict[str, frozenset[str]] = {
    "asset_status_history": frozenset({"asset_id", "spec_sha256"}),
}

# Primary key of each migrated table: the key a source row must be found under in
# Postgres after the write. ``ON CONFLICT DO NOTHING`` also skips a row that
# collides on another unique key (``assets(name, version)``,
# ``lineage_nodes(kind, ref)``); such a row is not in Postgres, yet the target's
# own rows can keep its count at or above the source's.
_TABLE_PRIMARY_KEY: dict[str, str] = {
    "assets": "id",
    "eval_results": "id",
    "lineage_nodes": "node_id",
    "lineage_edges": "edge_id",
    "asset_status_history": "id",
}

# Tables whose primary key is a sequence number of one database: a second registry
# numbers its rows 1..N too, so the key does not say that the row there is this one
# and the whole row is compared. Their rows are append-only, so a re-run finds each
# one unchanged.
_KEY_IS_A_SEQUENCE: frozenset[str] = frozenset({"asset_status_history"})

# Rows are read in this order, so the target receives them in the source's order.
_TABLE_ORDER_BY: dict[str, str] = {
    "asset_status_history": "id",
}

# Tables that must be inserted *before* tables with FK dependencies.
_TABLE_ORDER = (
    "assets",
    "eval_results",
    "lineage_nodes",
    "lineage_edges",
    "asset_status_history",
)

#: Source tables that are deliberately not migrated, and why. Every *other*
#: table holding rows fails the migration (review storage-backup-11: label
#: protections, maker-checker approvals and comments were silently left behind
#: while the run reported "verified").
_NOT_MIGRATED_BY_DESIGN: dict[str, str] = {
    "runs_cache": "a derived index, rebuilt from the capsules",
    "alembic_version": "schema bookkeeping of the source database",
    "alembic_version_metadata": "the source's MetadataStore schema bookkeeping",
    "schema_version": "the source registry's own schema bookkeeping",
}


# ── Result types ─────────────────────────────────────────────────────────────


@dataclass
class TableMigrationResult:
    table: str
    rows_read: int
    rows_written: int
    status: str  # "ok" | "skipped" | "error"
    error: str | None = None

    def as_jsonl_record(self) -> str:
        record: dict[str, Any] = {
            "table": self.table,
            "rows_read": self.rows_read,
            "rows_written": self.rows_written,
            "status": self.status,
        }
        if self.error is not None:
            record["error"] = self.error
        return json.dumps(record)


@dataclass
class MigrationSummary:
    dry_run: bool
    table_results: list[TableMigrationResult] = field(default_factory=list)
    # sqlite_counts[table] = count read from SQLite
    sqlite_counts: dict[str, int] = field(default_factory=dict)
    # postgres_counts[table] = count confirmed in Postgres after write
    postgres_counts: dict[str, int] = field(default_factory=dict)
    verification_passed: bool | None = None  # None in dry-run mode
    # not_migrated[table] = rows in a source table this migration does not carry
    not_migrated: dict[str, int] = field(default_factory=dict)
    # not_landed[table] = source rows the insert skipped that are not in Postgres
    # (they collided with a different row): lost rows that the count comparison
    # alone cannot see.
    not_landed: dict[str, int] = field(default_factory=dict)

    def exit_code(self) -> int:
        """Return the appropriate process exit code.

        1 whenever source rows would be (or were) left behind — a dry run too,
        since previewing that is what it is for — or the counts do not verify.
        """
        if self.not_migrated:
            return 1
        if self.dry_run:
            return 0
        if self.verification_passed is False:
            return 1
        return 0


# ── Failures ─────────────────────────────────────────────────────────────────


class SourceUnreadableError(RuntimeError):
    """The source database could not be read to the end. Nothing was migrated."""


class TargetWriteError(RuntimeError):
    """Postgres failed after the connection was made."""


def source_read_problem(exc: sqlite3.Error) -> str:
    """The text of *exc* without the row data SQLite quotes in it."""
    # "Could not decode to UTF-8 column 'x' with text '<the value>'"
    return str(exc).split(" with text ", 1)[0]


def postgres_problem(exc: Exception) -> str:
    """The first line of a psycopg error. Its DETAIL can quote the whole row."""
    primary = getattr(getattr(exc, "diag", None), "message_primary", None)
    text = primary or (str(exc).splitlines() or [""])[0]
    return f"{type(exc).__name__}: {text}"


# ── SQLite read helpers ───────────────────────────────────────────────────────


def _open_sqlite(source: Path) -> sqlite3.Connection:
    """Open a read-only connection to the source SQLite file.

    ``as_uri()`` percent-encodes the path. Pasted raw after ``file:``, a ``#``
    or ``?`` in a directory name ended the path early and dropped ``mode=ro``:
    SQLite created an empty database at the shorter path, and the migration
    read zero rows from it and reported success.
    """
    conn = sqlite3.connect(f"{Path(source).resolve().as_uri()}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    return conn


def _table_exists(conn: sqlite3.Connection, table: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
    ).fetchone()
    return row is not None


def _read_table(
    conn: sqlite3.Connection, table: str
) -> tuple[int, list[tuple[Any, ...]]]:
    """Return (row_count, rows) for *table*, or (0, []) if the table is absent."""
    if not _table_exists(conn, table):
        return 0, []
    present = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    additive = _ADDITIVE_NULLABLE_COLUMNS.get(table, frozenset())
    cols = ", ".join(
        col if col in present or col not in additive else f"NULL AS {col}"
        for col in _TABLE_COLUMNS[table]
    )
    order_by = _TABLE_ORDER_BY.get(table)
    order = f" ORDER BY {order_by}" if order_by else ""
    rows_raw = conn.execute(
        f"SELECT {cols} FROM {table}{order}"  # noqa: S608
    ).fetchall()
    rows = [tuple(r) for r in rows_raw]
    return len(rows), rows


# ── Postgres write helpers ────────────────────────────────────────────────────


def _ensure_postgres_schema(pg_conn: Any, table: str) -> None:
    """Create the table if it does not exist (idempotent)."""
    ddl_map: dict[str, str] = {
        "assets": """
            CREATE TABLE IF NOT EXISTS assets (
                id               TEXT PRIMARY KEY,
                name             TEXT NOT NULL,
                asset_type       TEXT NOT NULL,
                version          TEXT NOT NULL,
                status           TEXT NOT NULL DEFAULT 'development',
                spec_json        TEXT NOT NULL,
                git_commit_sha   TEXT,
                created_at       TEXT NOT NULL,
                promoted_at      TEXT,
                promoted_by      TEXT,
                forced_promotion INTEGER NOT NULL DEFAULT 0,
                UNIQUE(name, version)
            )
        """,
        "eval_results": """
            CREATE TABLE IF NOT EXISTS eval_results (
                id         TEXT PRIMARY KEY,
                asset_id   TEXT NOT NULL,
                suite_name TEXT NOT NULL,
                passed     INTEGER NOT NULL,
                score_json TEXT,
                run_at     TEXT NOT NULL
            )
        """,
        "lineage_nodes": """
            CREATE TABLE IF NOT EXISTS lineage_nodes (
                node_id                   TEXT PRIMARY KEY,
                kind                      TEXT NOT NULL,
                ref                       TEXT NOT NULL,
                first_seen_capsule_run_id TEXT,
                payload                   TEXT NOT NULL,
                UNIQUE(kind, ref)
            )
        """,
        "lineage_edges": """
            CREATE TABLE IF NOT EXISTS lineage_edges (
                edge_id        TEXT PRIMARY KEY,
                edge_type      TEXT NOT NULL,
                source_id      TEXT NOT NULL,
                target_id      TEXT NOT NULL,
                capsule_run_id TEXT NOT NULL,
                confidence     TEXT,
                created_at     TEXT NOT NULL,
                payload        TEXT NOT NULL
            )
        """,
        # No identity default: every row arrives with its SQLite id, and that
        # id is the ON CONFLICT key. asset_id/spec_sha256 are NULL on rows
        # written before the registration binding existed.
        "asset_status_history": """
            CREATE TABLE IF NOT EXISTS asset_status_history (
                id          BIGINT PRIMARY KEY,
                asset_name  TEXT NOT NULL,
                version     TEXT NOT NULL,
                from_status TEXT,
                to_status   TEXT NOT NULL,
                changed_at  TEXT NOT NULL,
                changed_by  TEXT NOT NULL,
                via         TEXT NOT NULL,
                asset_id    TEXT,
                spec_sha256 TEXT
            )
        """,
    }
    pg_conn.execute(ddl_map[table])


def _write_table(
    pg_conn: Any, table: str, rows: list[tuple[Any, ...]]
) -> tuple[int, int]:
    """Insert *rows* into *table* using ON CONFLICT DO NOTHING.

    Returns ``(written, not_landed)``: the rows actually inserted, and the skipped
    rows that are not in *table* afterwards. A row skipped because its primary key
    is already there (a re-run) has landed; one skipped because it collides on
    another unique key has not, and is counted. Where the key is a sequence number
    (``_KEY_IS_A_SEQUENCE``), the row under it must also be equal, column by column.
    """
    if not rows:
        return 0, 0

    cols = _TABLE_COLUMNS[table]
    placeholders = ", ".join("%s" for _ in cols)
    col_list = ", ".join(cols)
    sql = (
        f"INSERT INTO {table} ({col_list}) VALUES ({placeholders}) "  # noqa: S608
        "ON CONFLICT DO NOTHING"
    )
    key = _TABLE_PRIMARY_KEY[table]
    key_index = cols.index(key)
    present_sql = f"SELECT COUNT(*) FROM {table} WHERE {key} = %s"  # noqa: S608
    stored_sql = f"SELECT {col_list} FROM {table} WHERE {key} = %s"  # noqa: S608
    written = 0
    not_landed = 0
    for row in rows:
        cur = pg_conn.execute(sql, row)
        if cur.rowcount > 0:
            written += cur.rowcount
            continue
        if table in _KEY_IS_A_SEQUENCE:
            stored = pg_conn.execute(stored_sql, (row[key_index],)).fetchone()
            landed = stored is not None and tuple(stored) == row
        else:
            found = pg_conn.execute(present_sql, (row[key_index],)).fetchone()
            landed = found is not None and bool(found[0])
        if not landed:
            not_landed += 1
    return written, not_landed


def _count_table(pg_conn: Any, table: str) -> int:
    """Return the row count for *table* in Postgres."""
    row = pg_conn.execute(
        f"SELECT COUNT(*) FROM {table}"  # noqa: S608
    ).fetchone()
    if row is None:
        return 0
    return int(row[0])


# ── Public API ────────────────────────────────────────────────────────────────


def run_migration(
    source: Path,
    target_dsn: str,
    *,
    dry_run: bool = False,
    log_path: Path | None = None,
) -> MigrationSummary:
    """Run the SQLite-to-Postgres migration.

    Parameters
    ----------
    source:
        Path to the source SQLite database (read-only; never modified).
    target_dsn:
        Postgres connection string.  Ignored when *dry_run* is ``True``.
    dry_run:
        If ``True``, read from SQLite and compute what would be written but do
        not open a Postgres connection.
    log_path:
        Optional path for the JSONL migration log (one record per table).

    Returns
    -------
    MigrationSummary
        Contains per-table results, row counts, and a verification verdict.
        Call ``.exit_code()`` to get the appropriate process exit code.

    Raises
    ------
    SealedCapsuleError
        A capsule's seal covers *log_path*.  Nothing is migrated.
    SourceUnreadableError
        The source is damaged, or a registry table lacks a column.  Nothing is migrated.
    TargetWriteError
        Postgres refused a row or failed during the write.
    """
    if log_path is not None:
        from novafabric.capsule._manifest_write import check_export_target  # noqa: PLC0415

        check_export_target(log_path)
    try:
        sqlite_conn = _open_sqlite(source)
    except sqlite3.Error as exc:
        raise SourceUnreadableError(
            f"the source database cannot be opened: {source_read_problem(exc)}"
        ) from None
    try:
        return _execute_migration(
            sqlite_conn=sqlite_conn,
            target_dsn=target_dsn,
            dry_run=dry_run,
            log_path=log_path,
        )
    finally:
        sqlite_conn.close()


def _execute_migration(
    sqlite_conn: sqlite3.Connection,
    target_dsn: str,
    *,
    dry_run: bool,
    log_path: Path | None,
) -> MigrationSummary:
    summary = MigrationSummary(dry_run=dry_run)

    # Phase 1: read from SQLite
    table_data: dict[str, tuple[int, list[tuple[Any, ...]]]] = {}
    reading = "the list of tables"
    try:
        summary.not_migrated = _tables_left_behind(sqlite_conn)
        for table in _TABLE_ORDER:
            reading = f"table {table}"
            count, rows = _read_table(sqlite_conn, table)
            table_data[table] = (count, rows)
            summary.sqlite_counts[table] = count
    except sqlite3.Error as exc:
        # ``from None``: the original text can quote the value it could not decode.
        raise SourceUnreadableError(
            f"the source database cannot be read ({reading}): {source_read_problem(exc)}. "
            "Nothing was migrated."
        ) from None

    if dry_run:
        for table in _TABLE_ORDER:
            count, rows = table_data[table]
            result = TableMigrationResult(
                table=table,
                rows_read=count,
                rows_written=0,
                status="skipped",
            )
            summary.table_results.append(result)
        _write_log(summary, log_path)
        return summary

    # Phase 2: write to Postgres
    try:
        import psycopg
    except ImportError as exc:
        raise RuntimeError(
            "Postgres migration requires 'novafabric[server]'. "
            "Run: pip install 'novafabric[server]'"
        ) from exc

    from novafabric._dsn import connect_bounds  # noqa: PLC0415

    try:
        pg_conn = psycopg.connect(target_dsn, **connect_bounds(target_dsn))
    except Exception as exc:
        from novafabric.storage._postgres import connect_failure  # noqa: PLC0415

        # libpq quotes the part of the DSN it cannot parse, password included.
        raise ConnectionError(connect_failure(psycopg, target_dsn, exc)) from None

    pg_error = getattr(psycopg, "Error", None)
    writing: str | None = None
    try:
        with pg_conn:
            for table in _TABLE_ORDER:
                writing = table
                count, rows = table_data[table]
                _ensure_postgres_schema(pg_conn, table)
                written, not_landed = _write_table(pg_conn, table, rows)
                result = TableMigrationResult(
                    table=table,
                    rows_read=count,
                    rows_written=written,
                    status="ok",
                )
                if not_landed:
                    summary.not_landed[table] = not_landed
                    result.status = "error"
                    taken = (
                        "under its id (ids are numbered per source database)"
                        if table in _KEY_IS_A_SEQUENCE
                        else "on a unique key"
                    )
                    result.error = (
                        f"{not_landed} source row(s) not in Postgres after the write: "
                        f"each collided with a different row {taken}"
                    )
                summary.table_results.append(result)

            writing = None

            # Phase 3: verify row counts
            for table in _TABLE_ORDER:
                summary.postgres_counts[table] = _count_table(pg_conn, table)
    except Exception as exc:
        if not (isinstance(pg_error, type) and isinstance(exc, pg_error)):
            raise
        problem = postgres_problem(exc)
        if writing is None:  # the commit itself may have failed: claim no outcome
            raise TargetWriteError(
                f"Postgres failed at the end of the migration: {problem}. Run it again: "
                "rows that are already there are skipped."
            ) from None
        # One transaction covers every table, so this rolled all of them back.
        raise TargetWriteError(
            f"Postgres refused the rows of {writing}: {problem}. Nothing was migrated."
        ) from None
    finally:
        pg_conn.close()

    # Verification: every Postgres count must be >= SQLite count, and every source
    # row must be in Postgres under its primary key. (Postgres may have *more*
    # rows if rows were added by other means; the invariant is that nothing was
    # lost — and with extra rows a count alone cannot show that.)
    all_ok = all(
        summary.postgres_counts.get(t, 0) >= summary.sqlite_counts.get(t, 0)
        for t in _TABLE_ORDER
    )
    summary.verification_passed = (
        all_ok and not summary.not_landed and not summary.not_migrated
    )

    _write_log(summary, log_path)
    return summary


def _tables_left_behind(conn: sqlite3.Connection) -> dict[str, int]:
    """Source tables with rows that this migration does not carry, by row count."""
    names = [
        str(row[0]) for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        )
    ]
    left: dict[str, int] = {}
    for name in sorted(names):
        if name in _TABLE_ORDER or name in _NOT_MIGRATED_BY_DESIGN:
            continue
        quoted = '"' + name.replace('"', '""') + '"'
        (count,) = conn.execute(f"SELECT COUNT(*) FROM {quoted}").fetchone()  # noqa: S608
        if count:
            left[name] = int(count)
    return left


def _write_log(summary: MigrationSummary, log_path: Path | None) -> None:
    if log_path is None:
        return
    from novafabric.capture._line_append import append_to_log  # noqa: PLC0415

    lines = "".join(result.as_jsonl_record() + "\n" for result in summary.table_results)
    append_to_log(log_path, lines.encode("utf-8"))
