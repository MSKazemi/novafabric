"""A URL given where a path belongs may hold a password: refused, never shown or created."""

from __future__ import annotations

import sqlite3
from contextlib import closing
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

_PASSWORD = "hunter" + "2pw"
_URL = f"postgresql://nova:{_PASSWORD}@db.example/nova"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home" / "nf"))
    monkeypatch.chdir(tmp_path)


@pytest.mark.parametrize(
    ("args", "option"),
    [
        (["events", "tail", "--log", _URL], "--log"),
        (["support-bundle", "-o", _URL], "--output"),
        (["collector", "rebuild", "--target", _URL], "--target"),
        (["collector", "rebuild", "--target", "out", "--report", _URL], "--report"),
        (["migrate-to-postgres", "--dry-run", "--source", _URL], "--source"),
        (["migrate-to-postgres", "--dry-run", "--log", _URL], "--log"),
        (["db", "migrate-to-postgres", "--target", "x", "--source", _URL], "--source"),
        (
            ["db", "migrate-to-postgres", "--target", "x", "--source", "s", "--report", _URL],
            "--report",
        ),
    ],
)
def test_a_url_is_refused_without_being_shown(
    args: list[str], option: str, tmp_path: Path
) -> None:
    result = runner.invoke(app, args)
    assert result.exit_code == 2, result.output
    # Typer draws the message in a box and wraps it at the terminal's width.
    shown = " ".join(result.output.replace("│", " ").split())
    assert option in shown
    assert "must be a local path, not a URL" in shown
    assert _PASSWORD not in "".join(shown.split())
    assert not [p for p in tmp_path.rglob("*") if _PASSWORD in str(p)]


def test_a_url_in_the_events_log_variable_is_not_shown(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVA_EVENTS_LOG", _URL)
    result = runner.invoke(app, ["events", "tail"])
    assert result.exit_code == 2, result.output
    assert "NOVA_EVENTS_LOG must be a local path" in result.output
    assert _PASSWORD not in result.output


@pytest.mark.parametrize(
    "dsn",
    [
        f"mysql://nova:{_PASSWORD}@db.example/nova",
        f"postgresql://nova:pw {_PASSWORD}@db.example/nova",
        f"host=127.0.0.1 password=pw {_PASSWORD} dbname=nova",
    ],
)
def test_a_dsn_the_driver_cannot_parse_is_not_quoted(
    dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("psycopg")
    from novafabric.registry.store import get_connection, init_schema

    db = tmp_path / "registry.db"
    with closing(get_connection(db)) as conn:
        init_schema(conn)
    monkeypatch.setenv("NOVAFABRIC_POSTGRES_DSN", dsn)
    result = runner.invoke(app, ["migrate-to-postgres", "--source", str(db)])
    assert result.exit_code == 2, result.output
    assert "Connection error" in result.output
    assert _PASSWORD not in result.output


def test_db_migrate_does_not_quote_an_unparsable_dsn(tmp_path: Path) -> None:
    pytest.importorskip("psycopg")
    db = tmp_path / "metadata.db"
    with closing(sqlite3.connect(db)) as conn:
        conn.execute("CREATE TABLE runs (run_id TEXT, tenant_id TEXT)")
    dsn = f"mysql://nova:{_PASSWORD}@db.example/nova"
    args = ["db", "migrate-to-postgres", "--source", str(db), "--target", dsn]
    result = runner.invoke(app, args)
    assert result.exit_code == 2, result.output
    assert "could not be parsed" in result.output
    assert _PASSWORD not in result.output
