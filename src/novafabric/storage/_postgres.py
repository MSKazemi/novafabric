from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from novafabric._dsn import connect_bounds, libpq_args, redact_dsn
from novafabric.storage._base import StorageInfo

_KNOWN_TABLES = (
    "assets",
    "eval_results",
    "lineage_nodes",
    "lineage_edges",
)


class PostgresUnavailableError(RuntimeError):
    """Postgres could not be reached or read, or its DSN could not be parsed.

    The message names the target as ``host/dbname`` (:func:`redact_dsn`) and never
    carries the DSN or the password. Except for a DSN-parse error (dropped), it
    keeps libpq's own text with those replaced by ``***``, and that text can name
    the role (``password authentication failed for user "…"``) and the server
    address. ``nova doctor --check-storage`` prints it and ``nova support-bundle``
    stores it.
    """


class PostgresBackend:
    """Postgres storage backend.

    Requires ``novafabric[server]``: ``pip install 'novafabric[server]'``.
    psycopg3 is LGPL-3.0 (Tier B under ADR-0024); used only in this optional group.
    """

    def __init__(self, dsn: str) -> None:
        self._dsn = dsn

    def info(self) -> StorageInfo:
        """Describe the database.

        Raises:
            RuntimeError: psycopg is not installed.
            PostgresUnavailableError: the connection failed, the DSN is malformed, or
                a read failed for any reason other than a missing table; the message
                never contains the DSN or its password.
        """
        try:
            import psycopg
        except ImportError as exc:
            raise RuntimeError(
                "Postgres backend requires 'novafabric[server]'. "
                "Run: pip install 'novafabric[server]'"
            ) from exc

        try:
            connection = psycopg.connect(self._dsn, **connect_bounds(self._dsn))
        except Exception as exc:  # noqa: BLE001 — any failure is reported, scrubbed
            # ``from None``: the original exception's text is exactly what must not
            # reach a log or a traceback.
            raise PostgresUnavailableError(connect_failure(psycopg, self._dsn, exc)) from None

        try:
            with connection as conn:
                schema_version = _read_schema_version(conn)
                row_counts = _read_row_counts(conn)
        except Exception as exc:  # noqa: BLE001 — reported, scrubbed, like a connect failure
            raise PostgresUnavailableError(_read_failure(self._dsn, exc)) from None

        return StorageInfo(
            backend="postgres",
            db_path=None,
            schema_version=schema_version,
            row_counts=row_counts,
            migration_pending=_check_migration_pending(self._dsn),
        )


def _dsn_secrets(dsn: str) -> list[str] | None:
    """Every spelling of *dsn*'s password plus the DSN itself, longest first.

    ``None`` when the DSN cannot be parsed, so its password cannot be located.
    """
    try:
        _, env = libpq_args(dsn)
        raw_url_password = (
            urlsplit(dsn).netloc.rpartition("@")[0].partition(":")[2] if "://" in dsn else ""
        )
    except ValueError:
        return None
    secrets = {dsn, env.get("PGPASSWORD", ""), raw_url_password}
    return sorted((s for s in secrets if s), key=len, reverse=True)


def connect_failure(psycopg: Any, dsn: str, exc: Exception) -> str:
    """A message for a failed ``psycopg.connect`` that never echoes the DSN.

    libpq's DSN-parse errors (psycopg raises them as ``ProgrammingError``) quote the
    offending token -- ``invalid percent-encoded token: "<password>"`` for a URL
    password with a bare ``%``, ``missing "=" after "<rest>"`` for an unquoted
    keyword password with a space -- so their text is dropped. Any other error
    keeps its text with the DSN and every spelling of its password replaced by
    ``***``; if the DSN cannot be parsed, the text is dropped too.
    """
    target = redact_dsn(dsn)
    kind = type(exc).__name__
    programming_error = getattr(psycopg, "ProgrammingError", None)
    if isinstance(programming_error, type) and isinstance(exc, programming_error):
        return (
            f"Postgres DSN for {target} could not be parsed ({kind}); the error is not "
            "shown because it quotes the DSN, which may contain the password"
        )
    secrets = _dsn_secrets(dsn)
    if secrets is None:
        return f"cannot connect to Postgres at {target} ({kind}); the DSN is malformed"
    message = str(exc)
    for secret in secrets:
        message = message.replace(secret, "***")
    return f"cannot connect to Postgres at {target}: {kind}: {message}"


def _check_migration_pending(dsn: str) -> bool | None:
    """Registry postgres-track head comparison via the shared comparator (ADR-0211).

    Previously hardcoded ``None`` ("not determinable"); the comparator makes
    the answer real. Same mapping as the SQLite backend: True = behind head or
    never stamped; False = at head; None = unknown / foreign stamp.
    """
    from novafabric.server import schema_skew  # noqa: PLC0415

    status = schema_skew.compare_revisions("postgres", dsn).status
    if status == schema_skew.STATUS_OK:
        return False
    if status in (schema_skew.STATUS_BEHIND, schema_skew.STATUS_UNSTAMPED):
        return True
    return None


#: SQLSTATE ``undefined_table``: the only query error that means "absent".
_UNDEFINED_TABLE = "42P01"


def _is_undefined_table(exc: BaseException) -> bool:
    """True for psycopg's ``UndefinedTable`` (read by SQLSTATE, so no import is needed)."""
    return getattr(exc, "sqlstate", None) == _UNDEFINED_TABLE


def _read_failure(dsn: str, exc: BaseException) -> str:
    """A message for a failed read that names the target only and never the DSN."""
    target = redact_dsn(dsn)
    kind = type(exc).__name__
    secrets = _dsn_secrets(dsn)
    if secrets is None:
        return f"Postgres at {target} could not be read ({kind})"
    message = str(exc)
    for secret in secrets:
        message = message.replace(secret, "***")
    return f"Postgres at {target} could not be read: {kind}: {message}"


def _read_schema_version(conn: Any) -> int | None:
    """``MAX(version)`` of ``schema_version``; ``None`` if the table does not exist.

    Any other failure (permission denied, a dropped connection) is re-raised: a
    database that could not be read is unknown, not "not initialised".
    """
    try:
        row: Any = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
    except Exception as exc:
        _rollback(conn)
        if _is_undefined_table(exc):
            return None
        raise
    if row and row[0] is not None:
        return int(row[0])
    return None


def _read_row_counts(conn: Any) -> dict[str, int]:
    """Row count per known table; only a table that does not exist is left out."""
    counts: dict[str, int] = {}
    for table in _KNOWN_TABLES:
        try:
            row: Any = conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()  # noqa: S608
        except Exception as exc:
            _rollback(conn)
            if _is_undefined_table(exc):
                continue
            raise
        if row:
            counts[table] = int(row[0])
    return counts


def _rollback(conn: Any) -> None:
    """End a transaction a failed query aborted, so the next query can run.

    psycopg runs these in one implicit transaction: without this, one missing
    table made every later count raise ``InFailedSqlTransaction`` and the whole
    report read ``{}`` (review storage-backup-18).
    """
    try:
        conn.rollback()
    except Exception:  # noqa: BLE001 — the connection itself may be gone
        pass
