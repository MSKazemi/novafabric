"""``nova db`` prints paths, keys and hints as written, not as Rich markup."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.metadata_store import cli


def _joined(output: str) -> str:
    """Rich folds a long line anywhere, so compare without the white space."""
    return "".join(output.split())


def test_a_source_path_that_looks_like_markup_is_named_as_written(tmp_path: Path) -> None:
    pytest.importorskip("psycopg")
    source = tmp_path / "a[" / "x]" / "other.db"
    source.parent.mkdir(parents=True)
    conn = sqlite3.connect(source)
    conn.execute("CREATE TABLE unrelated (id TEXT)")
    conn.commit()
    conn.close()

    result = CliRunner().invoke(
        cli.metadata_db_app,
        ["migrate-to-postgres", "--source", str(source), "--target", "postgresql://h/db"],
    )

    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 2, result.output
    assert "a[/x]/other.db" in _joined(result.output)


def test_a_target_database_name_that_looks_like_markup_is_shown(tmp_path: Path) -> None:
    pytest.importorskip("psycopg")
    source = tmp_path / "empty.db"
    sqlite3.connect(source).close()

    result = CliRunner().invoke(
        cli.metadata_db_app,
        ["migrate-to-postgres", "--source", str(source), "--target", "host=h dbname=[/x]"],
    )

    assert isinstance(result.exception, SystemExit), result.exception
    assert "h/[/x]" in _joined(result.output)


def test_the_install_hint_keeps_the_name_of_the_extra(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(cli._nf_paths.METADATA_DB_PATH_ENV, str(tmp_path / "metadata.db"))
    monkeypatch.setattr(cli, "_missing_migration_modules", lambda: [])

    def _not_found(*_args: Any, **_kwargs: Any) -> None:
        raise FileNotFoundError("alembic")

    monkeypatch.setattr("subprocess.run", _not_found)

    result = CliRunner().invoke(cli.metadata_db_app, ["upgrade"])

    assert result.exit_code == 2, result.output
    assert "novafabric[server]" in _joined(result.output)
