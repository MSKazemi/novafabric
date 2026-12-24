"""``nova migrate-to-postgres`` and ``nova db migrate-to-postgres`` on a bad source or output."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest
from click.testing import Result
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.registry.store import get_connection, init_schema

runner = CliRunner()

_ROW_DATA = "private-row-text"
_NODE = "INSERT INTO lineage_nodes (node_id, kind, ref, payload) VALUES ('n', 'k', 'r', ?)"
_NOT_UTF8 = "INSERT INTO lineage_nodes (node_id, kind, ref, payload) VALUES " + (
    "('n', 'k', 'r', CAST(? AS TEXT))"
)


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home" / "nf"))
    monkeypatch.chdir(tmp_path)


def _registry(path: Path, *statements: tuple[str, tuple[Any, ...]]) -> Path:
    with closing(get_connection(path)) as conn:
        init_schema(conn)
        conn.execute(
            "CREATE TABLE lineage_nodes "
            "(node_id, kind, ref, first_seen_capsule_run_id, payload TEXT)"
        )
        for sql, params in statements:
            conn.execute(sql, params)
        conn.commit()
    return path


def _metadata(path: Path, columns: str = "run_id TEXT, tenant_id TEXT", rows: int = 1) -> Path:
    with closing(sqlite3.connect(path)) as conn:
        conn.execute(f"CREATE TABLE runs ({columns})")
        marks = ", ".join("?" for _ in columns.split(","))
        for n in range(rows):
            conn.execute(f"INSERT INTO runs VALUES ({marks})", [f"r{n}"] * marks.count("?"))
        conn.commit()
    return path


def _damage(path: Path) -> None:
    """Overwrite the last pages, which hold rows, as a bad disk or a torn copy would."""
    data = path.read_bytes()
    lost = 8 * 4096
    assert len(data) > 2 * lost
    path.write_bytes(data[:-lost] + b"\xa5" * lost)


def _refused(result: Result, *words: str) -> None:
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "PASS" not in result.output
    for word in words:
        assert word in result.output


def _migrate(source: Path, *extra: str) -> Result:
    return runner.invoke(app, ["migrate-to-postgres", "--source", str(source), *extra])


def _db_migrate(source: Path, *extra: str) -> Result:
    target = ["--target", "postgresql://h/db"]
    return runner.invoke(app, ["db", "migrate-to-postgres", "--source", str(source), *target, *extra])


@pytest.fixture
def target(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    """A Postgres that accepts everything, so only the command can refuse."""
    psycopg = pytest.importorskip("psycopg")
    connection = MagicMock()
    monkeypatch.setattr(psycopg, "connect", lambda *_a, **_k: connection)
    connection.__exit__.return_value = False
    return connection


def test_a_damaged_registry_is_reported(tmp_path: Path) -> None:
    source = _registry(tmp_path / "registry.db", (_NODE, ("x" * 60000,)))
    _damage(source)
    _refused(_migrate(source, "--dry-run"), "cannot be read", "Nothing was migrated")


def test_a_registry_table_with_other_columns_is_reported(tmp_path: Path) -> None:
    source = tmp_path / "registry.db"
    with closing(sqlite3.connect(source)) as conn:
        conn.execute("CREATE TABLE assets (a)")
    _refused(_migrate(source, "--dry-run"), "table assets", "no such column")


def test_text_that_is_not_utf8_is_reported_without_quoting_it(tmp_path: Path) -> None:
    value = _ROW_DATA.encode() + b"\xff\xfe"
    source = _registry(tmp_path / "registry.db", (_NOT_UTF8, (value,)))
    result = _migrate(source, "--dry-run")
    _refused(result, "table lineage_nodes", "UTF-8")
    assert _ROW_DATA not in result.output


def test_a_database_without_a_registry_table_is_refused(tmp_path: Path) -> None:
    source = tmp_path / "other.db"
    with closing(sqlite3.connect(source)) as conn:
        conn.execute("CREATE TABLE unrelated (a)")
    _refused(_migrate(source, "--dry-run"), "holds no registry table")


def test_a_row_postgres_refuses_is_reported_without_its_data(
    tmp_path: Path, target: MagicMock
) -> None:
    import psycopg

    def execute(sql: str, *_params: object) -> MagicMock:
        if sql.startswith("INSERT INTO lineage_nodes"):
            raise psycopg.DataError(f"no NUL bytes\nDETAIL: {_ROW_DATA}")
        return MagicMock()

    target.execute.side_effect = execute
    source = _registry(tmp_path / "registry.db", (_NODE, ("a",)))
    result = _migrate(source, "--target", "postgresql://h/db")
    _refused(result, "lineage_nodes", "no NUL bytes", "Nothing was migrated")
    assert _ROW_DATA not in result.output


@pytest.mark.parametrize("log", ["source", "loop", "dir", "missing/log.jsonl"])
def test_a_log_that_cannot_be_written_is_refused_before_the_migration(
    tmp_path: Path, target: MagicMock, log: str
) -> None:
    source = _registry(tmp_path / "source", (_NODE, ("a",)))
    (tmp_path / "loop").symlink_to("loop")
    (tmp_path / "dir").mkdir()
    before = source.read_bytes()
    _refused(
        _migrate(source, "--target", "postgresql://h/db", "--log", log), "--log cannot be written"
    )
    assert source.read_bytes() == before
    target.execute.assert_not_called()


def test_a_log_reached_through_a_dangling_link_is_still_written(tmp_path: Path) -> None:
    source = _registry(tmp_path / "source")
    (tmp_path / "log").symlink_to("real.jsonl")
    assert _migrate(source, "--dry-run", "--log", "log").exit_code == 0
    assert (tmp_path / "real.jsonl").read_text()


@pytest.mark.parametrize("report", ["source", "loop", "dir", "missing/report.json"])
def test_db_migrate_refuses_the_report_before_the_migration(
    tmp_path: Path, target: MagicMock, report: str
) -> None:
    source = _metadata(tmp_path / "source")
    (tmp_path / "loop").symlink_to("loop")
    (tmp_path / "dir").mkdir()
    before = source.read_bytes()
    _refused(_db_migrate(source, "--report", report), "--report cannot be written")
    assert source.read_bytes() == before
    target.execute.assert_not_called()


def test_db_migrate_reports_a_damaged_source(tmp_path: Path, target: MagicMock) -> None:
    source = _metadata(tmp_path / "source", rows=4000)
    _damage(source)
    _refused(_db_migrate(source), "FAIL runs", "the source cannot be read")


def test_db_migrate_reports_a_table_with_other_columns(tmp_path: Path, target: MagicMock) -> None:
    source = _metadata(tmp_path / "source", columns="a TEXT")
    _refused(_db_migrate(source), "FAIL runs", "no such column: run_id, tenant_id")
