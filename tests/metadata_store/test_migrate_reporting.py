"""What ``nova db migrate-to-postgres`` reports: batch size, rows written, verdict.

The target is a fake Postgres connection backed by in-memory SQLite, so
``ON CONFLICT DO NOTHING`` and ``rowcount`` behave as they would for real.
"""

from __future__ import annotations

import json
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
from click.testing import Result
from typer.testing import CliRunner

from novafabric.metadata_store.cli import metadata_db_app

_RUNS = 3


class _FakePostgres:
    """Just enough of a psycopg connection for the migration."""

    closed = False

    def __init__(self) -> None:
        self.db = sqlite3.connect(":memory:")

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Cursor:
        if "to_regclass" in sql:  # an existing table whose ids are not UUIDs: none here
            return self.db.execute("SELECT 1 WHERE 0")
        if "pg_constraint" in sql:  # the primary key of the table named in params
            return self.db.execute(
                "SELECT group_concat(name, ', ') FROM "
                "(SELECT name FROM pragma_table_info(?) WHERE pk > 0 ORDER BY pk)",
                params,
            )
        if sql.lstrip().startswith("DO $$"):  # re-keys an older table; these are new
            return self.db.execute("SELECT 1 WHERE 0")
        if sql.startswith("LOCK TABLE"):
            return self.db.execute("SELECT 1 WHERE 0")
        if sql.startswith("CREATE TEMP TABLE"):  # SQLite has no ON COMMIT DROP: commit() drops
            sql = sql.replace(" ON COMMIT DROP", "").replace(" WITH NO DATA", " WHERE 0")
        # The source's own key already keeps its rows distinct.
        sql = sql.replace("DISTINCT ON (run_id, tenant_id) ", "")
        return self.db.execute(sql.replace("%s", "?"), params)

    @contextmanager
    def transaction(self) -> Iterator[None]:
        yield

    def commit(self) -> None:
        self.db.execute("DROP TABLE IF EXISTS temp.nova_staged_runs")
        self.db.commit()

    def close(self) -> None:
        """Keep the data: a second run migrates into the same target."""


class _LosesTheSample(_FakePostgres):
    """Row counts add up, but the sampled primary key is not there."""

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Cursor:
        if sql.startswith("SELECT 1 FROM"):
            return self.db.execute("SELECT 1 WHERE 0")
        return super().execute(sql, params)


class _FailsAt(_FakePostgres):
    """Raises *error* at the first statement that starts with *prefix*."""

    def __init__(self, prefix: str, error: Exception, *, closes: bool) -> None:
        super().__init__()
        self.prefix, self.error, self.closes = prefix, error, closes

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> sqlite3.Cursor:
        if sql.startswith(self.prefix):
            self.closed = self.closes
            raise self.error
        return super().execute(sql, params)


@pytest.fixture
def source(tmp_path: Path) -> Path:
    path = tmp_path / "metadata.db"
    conn = sqlite3.connect(path)
    conn.execute(
        "CREATE TABLE runs (run_id TEXT, tenant_id TEXT, PRIMARY KEY (run_id, tenant_id))"
    )
    conn.executemany("INSERT INTO runs VALUES (?, 't')", [(f"r{i}",) for i in range(_RUNS)])
    conn.commit()
    conn.close()
    return path


def _migrate(
    monkeypatch: pytest.MonkeyPatch, target: _FakePostgres, source: Path, *extra: str
) -> Result:
    psycopg = pytest.importorskip("psycopg")
    monkeypatch.setattr(psycopg, "connect", lambda _dsn, **_kwargs: target)
    return CliRunner().invoke(
        metadata_db_app,
        ["migrate-to-postgres", "--source", str(source), "--target", "postgresql://h/db", *extra],
    )


@pytest.mark.parametrize("size", ["0", "-1"])
def test_a_batch_size_below_one_is_refused(
    monkeypatch: pytest.MonkeyPatch, source: Path, size: str
) -> None:
    result = _migrate(monkeypatch, _FakePostgres(), source, "--batch-size", size)

    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 2
    assert "PASS" not in result.output


def test_written_counts_inserted_rows_not_attempted_ones(
    monkeypatch: pytest.MonkeyPatch, source: Path, tmp_path: Path
) -> None:
    target = _FakePostgres()
    written = []
    for name in ("first.json", "second.json"):
        report = tmp_path / name
        result = _migrate(monkeypatch, target, source, "--report", str(report), "--batch-size", "2")
        assert result.exit_code == 0, result.output
        written.append(json.loads(report.read_text())["tables"]["runs"]["written"])

    assert written == [_RUNS, 0]


def test_a_checksum_sample_miss_fails_the_run(
    monkeypatch: pytest.MonkeyPatch, source: Path, tmp_path: Path
) -> None:
    report = tmp_path / "report.json"

    result = _migrate(monkeypatch, _LosesTheSample(), source, "--report", str(report))

    assert result.exit_code == 1, result.output
    assert "PASS" not in result.output
    assert json.loads(report.read_text())["verification_passed"] is False


@pytest.mark.parametrize("statement", ["INSERT INTO runs", "SELECT COUNT(*)", "SELECT 1 FROM runs"])
def test_a_lost_connection_is_not_reported_as_a_refused_row(
    monkeypatch: pytest.MonkeyPatch, source: Path, statement: str
) -> None:
    psycopg = pytest.importorskip("psycopg")
    lost = psycopg.OperationalError("the connection is lost")

    result = _migrate(monkeypatch, _FailsAt(statement, lost, closes=True), source)

    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 2, result.output
    assert "lost the connection to Postgres while migrating runs" in result.output
    assert "refused a row" not in result.output and "PASS" not in result.output


def test_a_server_that_shuts_down_is_a_lost_connection(
    monkeypatch: pytest.MonkeyPatch, source: Path
) -> None:
    """The error can arrive before the driver has seen the socket close."""
    psycopg = pytest.importorskip("psycopg")
    ended = psycopg.errors.AdminShutdown("terminating connection")

    result = _migrate(monkeypatch, _FailsAt("INSERT INTO runs", ended, closes=False), source)

    assert result.exit_code == 2, result.output
    assert "lost the connection" in result.output


def test_a_refused_row_on_an_open_connection_still_exits_1(
    monkeypatch: pytest.MonkeyPatch, source: Path
) -> None:
    psycopg = pytest.importorskip("psycopg")
    refused = psycopg.errors.InvalidTextRepresentation("invalid input syntax for type uuid")

    result = _migrate(monkeypatch, _FailsAt("INSERT INTO runs", refused, closes=False), source)

    assert result.exit_code == 1, result.output
    assert "refused a row" in result.output
