"""A policy ``--db`` that is a database address without a scheme is not made a file."""

from __future__ import annotations

from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from novafabric.cli._path_arg import policy_db_to_read, policy_db_to_write
from novafabric.cli.policy import app

# Built from two pieces so no scanner takes it for a real credential.
_SECRET = "hunter" + "2"
_ADDRESS = f"admin:{_SECRET}@dbhost"


@pytest.mark.parametrize("command", ["list", "sign"])
def test_policy_command_refuses_the_address(
    command: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    extra = (
        ["--key", "k.pem", "--cert", "c.pem", "--proposer-subjects", "a",
         "--approver-subjects", "b"]
        if command == "sign"
        else []
    )
    result = CliRunner().invoke(app, [command, "--db", _ADDRESS, *extra])
    assert result.exit_code == 2
    assert _SECRET not in result.output
    assert "dbhost" not in result.output and "admin" not in result.output
    # The option takes no URL, so the message must not advise one.
    assert "://" not in result.output and "postgres" not in result.output
    assert "./" in result.output and "local path" in " ".join(result.output.split())
    assert list(tmp_path.iterdir()) == []


def test_a_file_name_is_still_accepted(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    assert policy_db_to_write("policy.db") == Path("policy.db")
    # "./" says the name is a file.
    assert policy_db_to_write(f"./{_ADDRESS}") == Path(_ADDRESS)


def test_an_existing_file_of_that_name_is_read_not_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    Path(_ADDRESS).touch()
    assert policy_db_to_read(_ADDRESS) == Path(_ADDRESS)
    with pytest.raises(typer.BadParameter) as refused:
        policy_db_to_write(_ADDRESS)
    assert _SECRET not in str(refused.value)
