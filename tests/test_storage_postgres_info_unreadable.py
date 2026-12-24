"""A Postgres database that cannot be read is not reported as empty.

``PostgresBackend.info`` caught every exception while reading ``schema_version`` and
the row counts. A role without SELECT on those tables, or a connection dropped
mid-check, therefore produced ``schema_version=None`` and ``row_counts={}``: ``nova
doctor --check-storage`` printed "not initialised" / "No tables found" and exited 0.
Only SQLSTATE ``42P01`` (undefined_table) now means absent; any other read failure
raises ``PostgresUnavailableError``, scrubbed like a connection failure.
"""

from __future__ import annotations

import sys
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.storage import _postgres
from novafabric.storage._postgres import PostgresBackend, PostgresUnavailableError

PASSWORD = "s3cret-pw"
DSN = f"postgresql://nova:{PASSWORD}@db.example:5432/novadb"


class _PgError(Exception):
    """Carries a SQLSTATE like ``psycopg.Error``."""

    def __init__(self, message: str, sqlstate: str | None) -> None:
        super().__init__(message)
        self.sqlstate = sqlstate


class _Cur:
    def __init__(self, value: int) -> None:
        self.value = value

    def fetchone(self) -> tuple[int]:
        return (self.value,)


class _Conn:
    """Fails each query whose text contains a key of *failures* with that error."""

    def __init__(self, failures: dict[str, Exception]) -> None:
        self.failures = failures
        self.rollbacks = 0

    def execute(self, sql: str) -> Any:
        for needle, error in self.failures.items():
            if needle in sql:
                raise error
        return _Cur(7)

    def rollback(self) -> None:
        self.rollbacks += 1

    def __enter__(self) -> _Conn:
        return self

    def __exit__(self, *exc: object) -> None:
        return None


def _denied(table: str) -> _PgError:
    return _PgError(f"permission denied for table {table}", "42501")


def _missing(table: str) -> _PgError:
    return _PgError(f'relation "{table}" does not exist', "42P01")


def _install(monkeypatch: pytest.MonkeyPatch, conn: _Conn) -> None:
    fake = SimpleNamespace(connect=lambda dsn, **_: conn, ProgrammingError=type("PE", (Exception,), {}))
    monkeypatch.setitem(sys.modules, "psycopg", fake)
    monkeypatch.setattr(_postgres, "_check_migration_pending", lambda dsn: None)


# -- the readers -----------------------------------------------------------


def test_missing_schema_version_is_none_and_rolled_back() -> None:
    conn = _Conn({"schema_version": _missing("schema_version")})
    assert _postgres._read_schema_version(conn) is None
    assert conn.rollbacks == 1


@pytest.mark.parametrize(
    "error",
    [
        _PgError("permission denied for table schema_version", "42501"),
        _PgError("server closed the connection unexpectedly", "08006"),
        _PgError("no sqlstate at all", None),
        RuntimeError("connection reset"),
    ],
)
def test_other_schema_version_failures_raise_after_rollback(error: Exception) -> None:
    conn = _Conn({"schema_version": error})
    with pytest.raises(type(error)):
        _postgres._read_schema_version(conn)
    assert conn.rollbacks == 1


def test_a_missing_table_is_left_out_of_the_counts() -> None:
    conn = _Conn({"FROM eval_results": _missing("eval_results")})
    counts = _postgres._read_row_counts(conn)
    assert "eval_results" not in counts
    assert counts == {t: 7 for t in _postgres._KNOWN_TABLES if t != "eval_results"}


def test_a_denied_count_raises() -> None:
    conn = _Conn({"FROM lineage_nodes": _denied("lineage_nodes")})
    with pytest.raises(_PgError, match="permission denied"):
        _postgres._read_row_counts(conn)
    assert conn.rollbacks == 1


# -- info() ----------------------------------------------------------------


def test_info_of_an_unreadable_database_raises_scrubbed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    error = _PgError(f"permission denied (dsn {DSN}, password {PASSWORD})", "42501")
    _install(monkeypatch, _Conn({"schema_version": error}))

    with pytest.raises(PostgresUnavailableError) as info:
        PostgresBackend(DSN).info()

    message = str(info.value)
    assert "could not be read" in message
    assert "db.example/novadb" in message
    assert "permission denied" in message
    assert PASSWORD not in message
    assert DSN not in message
    assert info.value.__cause__ is None
    assert info.value.__suppress_context__ is True


def test_info_with_only_missing_tables_still_succeeds(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    failures: dict[str, Exception] = {"schema_version": _missing("schema_version")}
    failures.update({f"FROM {t}": _missing(t) for t in _postgres._KNOWN_TABLES})
    _install(monkeypatch, _Conn(failures))

    info = PostgresBackend(DSN).info()

    assert info.schema_version is None
    assert info.row_counts == {}


# -- CLI -------------------------------------------------------------------


def test_doctor_check_storage_fails_on_an_unreadable_database(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from novafabric.cli.main import app

    _install(monkeypatch, _Conn({"FROM assets": _denied("assets")}))

    result = CliRunner().invoke(
        app,
        ["doctor", "--check-storage", "--backend", "postgres", "--postgres-dsn", DSN],
        env={"COLUMNS": "200"},
    )

    assert isinstance(result.exception, SystemExit), result.output
    assert result.exit_code == 1, result.output
    assert "could not be read" in result.output
    assert PASSWORD not in result.output
    assert "not initialised" not in result.output
