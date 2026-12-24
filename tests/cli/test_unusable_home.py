"""A home that is missing, read-only or a file: work, or one clear line and exit 2.

``nova list`` on a new machine created ``NOVAFABRIC_HOME`` and an empty registry only to
say that there is nothing in it, and every command that opens a SQLite store ended in an
``sqlite3.OperationalError`` traceback when the home could not be written.
"""
from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()

#: Commands that only read, with their exit code when nothing is stored.
READS: dict[str, int] = {
    "list": 0,
    "report": 0,
    "insights": 0,
    "inspect x": 1,
    "search x": 0,
    "prompt list": 0,
    "prompt get x": 1,
    "prompt history x": 1,
    "prompt compose x": 1,
    "prompt tree x": 1,
    "label list x": 0,
    "label get x production": 1,
    "label history x": 0,
    "label status x": 0,
    "eval score config list": 0,
    "eval score config get x": 1,
    "eval score config show x": 1,
    "annotate queue list": 0,
    "annotate queue show x": 1,
    "incident list": 0,
    "incident status x": 1,
    "incident export x --format nis2": 1,
    "dashboard list": 0,
    "dashboard show x": 1,
    "dashboard export x": 1,
    "lineage metrics": 0,
    "lineage export-graph": 0,
    "lineage provenance x": 1,
    "lineage blast-radius x": 1,
    "lineage replay-chain x": 0,
    "lineage root-cause x": 1,
    "server api-key list": 0,
    "server list-scim-events": 0,
    "server usage export": 0,
}

#: Commands whose first run stores something in the home.
FIRST_WRITES: tuple[str, ...] = (
    "init",
    "db upgrade",
    "db upgrade --track registry",
    "eval score config add --name x --value-type boolean --description x",
    "label protect x production",
    "hold create x --reason y",
    "session new",
)


def _run(command: str) -> tuple[int, str]:
    result = runner.invoke(app, command.split())
    assert result.exception is None or isinstance(result.exception, SystemExit), (
        command,
        result.exception,
    )
    assert "Traceback" not in result.output
    return result.exit_code, result.output


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in list(os.environ):
        if name.startswith("NOVAFABRIC_"):
            monkeypatch.delenv(name)
    path = tmp_path / "nova"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(path))
    monkeypatch.chdir(tmp_path)
    return path


@pytest.fixture
def read_only_home(home: Path) -> Iterator[Path]:
    home.mkdir()
    home.chmod(0o555)
    if os.access(home, os.W_OK):
        pytest.skip("this user may write anywhere (root)")
    yield home
    home.chmod(0o755)


@pytest.mark.parametrize("command", READS)
def test_a_read_does_not_create_a_missing_home(command: str, home: Path) -> None:
    code, output = _run(command)

    assert code == READS[command], output
    assert not home.exists()


@pytest.mark.parametrize("command", READS)
def test_a_read_works_in_an_empty_home_it_may_not_write(
    command: str, read_only_home: Path
) -> None:
    code, output = _run(command)

    assert code == READS[command], output


@pytest.mark.parametrize("command", READS)
def test_a_read_says_that_the_home_is_a_file(command: str, home: Path) -> None:
    home.write_text("a file, not a folder")

    code, output = _run(command)

    assert code == 2, output
    assert output.startswith("error: ") and str(home) in output
    assert len(output.splitlines()) == 1


@pytest.mark.parametrize("command", FIRST_WRITES)
def test_a_first_write_creates_a_missing_home(command: str, home: Path) -> None:
    code, output = _run(command)

    assert code == 0, output
    assert any(home.iterdir())


@pytest.mark.parametrize("command", FIRST_WRITES)
def test_a_first_write_names_the_home_it_may_not_write(
    command: str, read_only_home: Path
) -> None:
    code, output = _run(command)

    assert code == 2, output
    assert str(read_only_home) in output


def test_revoking_a_token_that_was_never_issued_is_not_found(home: Path) -> None:
    pytest.importorskip("jwt")
    code, output = _run("server revoke-token x")

    assert code == 1
    assert "not found in audit log" in output
    assert not home.exists()


def test_a_registry_that_may_not_be_written_is_one_line(home: Path) -> None:
    """The home and its registry exist, and belong to somebody else."""
    assert _run("label protect x production")[0] == 0
    paths = [*home.iterdir(), home]
    for path in paths:
        path.chmod(path.stat().st_mode & 0o555)
    try:
        if os.access(home, os.W_OK):
            pytest.skip("this user may write anywhere (root)")
        code, output = _run("label protect y production")
    finally:
        for path in reversed(paths):
            path.chmod(path.stat().st_mode | 0o700)

    assert code == 2, output
    assert output.startswith("error: ") and str(home) in output


@pytest.mark.parametrize("command", ["list", "inspect x", "lineage metrics", "label list x"])
def test_a_damaged_registry_is_one_line(command: str, home: Path) -> None:
    home.mkdir(parents=True, exist_ok=True)
    (home / "registry.db").write_bytes(b"this is not a database" * 100)

    code, output = _run(command)

    assert code == 2, output
    assert output.startswith("error: ") and str(home) in output
    assert "file is not a database" in output


def test_a_damaged_alias_table_is_one_line(home: Path, tmp_path: Path) -> None:
    damaged = tmp_path / "alias.db"
    damaged.write_bytes(b"this is not a database" * 100)

    code, output = _run(f"kg alias list x --alias-db {damaged}")

    assert code == 2, output
    assert "is not a SQLite database" in output
