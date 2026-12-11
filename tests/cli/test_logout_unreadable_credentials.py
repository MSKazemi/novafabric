"""An unreadable credentials file is never read as "no credentials".

Before the fix `_load_credentials` returned ``{}`` for a corrupt or unreadable
file: `nova logout` printed "No credentials stored." and exited 0 with the file
(and its tokens) still on disk, `nova login` replaced it and dropped every other
server's entry, and a JSON list crashed `nova logout` and `get_token`.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest
import typer
from typer.testing import CliRunner

from novafabric.cli import login as login_mod

SERVER = "http://localhost:7433"

_app = typer.Typer()
_app.command("login")(login_mod.login_cmd)
_app.command("logout")(login_mod.logout_cmd)

runner = CliRunner()


@pytest.fixture()
def cred_path(tmp_path: Path) -> Iterator[Path]:
    path = tmp_path / "credentials.json"
    with (
        patch.object(login_mod, "_CRED_FILE", path),
        patch.object(login_mod, "_CRED_DIR", tmp_path),
    ):
        yield path


CORRUPT_CONTENTS = [
    pytest.param('{"http://localhost:7433": {"access_token": "tok', id="truncated-json"),
    pytest.param('["http://localhost:7433"]', id="json-list"),
    pytest.param("42", id="json-number"),
    pytest.param(b"\xff\xfe\x00garbage", id="not-utf8"),
]


def _write(path: Path, content: str | bytes) -> None:
    if isinstance(content, bytes):
        path.write_bytes(content)
    else:
        path.write_text(content, encoding="utf-8")
    path.chmod(0o600)


@pytest.mark.parametrize("content", CORRUPT_CONTENTS)
def test_logout_server_on_unreadable_file_exits_1_and_keeps_it(
    cred_path: Path, content: str | bytes
) -> None:
    _write(cred_path, content)
    before = cred_path.read_bytes()

    result = runner.invoke(_app, ["logout", "--server", SERVER])

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    assert "No credentials stored" not in result.output
    assert "nothing was removed" in result.stderr
    assert cred_path.read_bytes() == before


@pytest.mark.parametrize("content", CORRUPT_CONTENTS)
def test_logout_all_on_unreadable_file_clears_it(cred_path: Path, content: str | bytes) -> None:
    _write(cred_path, content)

    result = runner.invoke(_app, ["logout"])

    assert result.exit_code == 0, result.output
    assert "No credentials stored" not in result.output
    assert "Cleared an unreadable credentials file" in result.stdout
    assert json.loads(cred_path.read_text(encoding="utf-8")) == {}


def test_login_on_unreadable_file_exits_1_before_contacting_the_server(cred_path: Path) -> None:
    _write(cred_path, "not json")

    with patch("httpx.post") as post:
        result = runner.invoke(_app, ["login", "--server", SERVER])

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    post.assert_not_called()
    assert "Cannot read the credentials file" in result.stderr
    assert cred_path.read_text(encoding="utf-8") == "not json"


@pytest.mark.parametrize("content", CORRUPT_CONTENTS)
def test_get_token_on_unreadable_file_is_not_logged_in(
    cred_path: Path, content: str | bytes
) -> None:
    _write(cred_path, content)

    assert login_mod.get_token(SERVER) is None


def test_load_credentials_missing_file_is_empty_not_an_error(cred_path: Path) -> None:
    assert not cred_path.exists()

    assert login_mod._load_credentials() == {}


def test_logout_server_on_valid_file_still_removes_only_that_entry(cred_path: Path) -> None:
    _write(
        cred_path,
        json.dumps(
            {
                SERVER: {"access_token": "a", "server_url": SERVER},
                "http://other:7433": {"access_token": "b", "server_url": "http://other:7433"},
            }
        ),
    )

    result = runner.invoke(_app, ["logout", "--server", SERVER])

    assert result.exit_code == 0, result.output
    assert set(json.loads(cred_path.read_text(encoding="utf-8"))) == {"http://other:7433"}
