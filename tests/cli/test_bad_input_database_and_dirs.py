"""A --db-path, --session-dir or --data-dir that is not usable: refused, never a traceback."""

from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

_DB_COMMANDS = [
    ["search", "x"],
    ["rollback", "my-agent"],  # spells the option --db
    ["server", "api-key", "list"],
    ["server", "list-scim-events"],
    ["server", "usage", "export"],
    ["server", "usage", "reconcile"],
]


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home" / "nf"))
    monkeypatch.chdir(tmp_path)


def _db_option(command: list[str]) -> str:
    return "--db" if command[0] == "rollback" else "--db-path"


def _refused(args: list[str], *words: str) -> None:
    result = runner.invoke(app, args)
    assert result.exit_code == 2, result.output
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception
    for word in words:
        assert word in result.output


@pytest.mark.parametrize("command", _DB_COMMANDS, ids=" ".join)
@pytest.mark.parametrize(
    ("data", "word"), [(b"\xff\xfegarbage", "not a SQLite database"), (None, "cannot be read")]
)
def test_a_database_that_is_not_sqlite_is_refused(
    command: list[str], data: bytes | None, word: str, tmp_path: Path
) -> None:
    db = tmp_path / "r.db"
    if data is None:
        db.mkdir()
    else:
        db.write_bytes(data)
    _refused([*command, _db_option(command), str(db)], word)


@pytest.mark.parametrize("command", _DB_COMMANDS, ids=" ".join)
def test_a_new_database_is_still_accepted(command: list[str], tmp_path: Path) -> None:
    result = runner.invoke(app, [*command, _db_option(command), str(tmp_path / "new.db")])
    assert "not a SQLite database" not in result.output
    assert "cannot be read" not in result.output
    assert result.exception is None or isinstance(result.exception, SystemExit), result.exception


@pytest.mark.parametrize("command", [["session", "list"], ["session", "import", "b.zip"]])
def test_a_session_dir_that_is_a_file_is_refused(command: list[str], tmp_path: Path) -> None:
    (tmp_path / "b.zip").write_bytes(b"")
    (tmp_path / "afile").write_bytes(b"")
    _refused([*command, "--session-dir", "afile"], "not a directory")


def test_session_list_accepts_a_root_that_does_not_exist_yet(tmp_path: Path) -> None:
    result = runner.invoke(app, ["session", "list", "--session-dir", str(tmp_path / "later")])
    assert result.exit_code == 0, result.output


@pytest.mark.parametrize("name", ["report", "bundle", "map", "coverage"])
def test_audit_refuses_a_data_dir_that_is_not_there(name: str, tmp_path: Path) -> None:
    (tmp_path / "afile").write_bytes(b"")
    for bad in ("nope", "afile"):
        _refused(["audit", name, "--data-dir", bad], "not a directory")
    assert not (tmp_path / "audit-bundle.zip").exists()


def test_audit_report_accepts_an_empty_data_dir(tmp_path: Path) -> None:
    result = runner.invoke(app, ["audit", "report", "--data-dir", str(tmp_path)])
    assert result.exit_code == 0, result.output


@pytest.mark.parametrize("command", [["list"], ["report"], ["inspect", "x@1"]], ids=" ".join)
def test_another_applications_database_is_refused(
    command: list[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "theirs.db"
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE assets (something TEXT)")
    conn.commit()
    conn.close()
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(db))
    _refused(command, "cannot use a database", "no such column")

