"""A path the system refuses ends any command in one ``error:`` line, never a traceback."""

from __future__ import annotations

import errno
import os
from pathlib import Path

import pytest
import typer
from typer.testing import CliRunner

from novafabric.cli.main import _NovaGroup, app

runner = CliRunner()


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home" / "nf"))
    monkeypatch.chdir(tmp_path)


def _raises(exc: BaseException) -> typer.Typer:
    """An app on the real root group whose only command raises *exc*."""
    small = typer.Typer(cls=_NovaGroup)

    @small.callback()
    def _root() -> None:
        """Root."""

    @small.command("work")
    def _work() -> None:
        raise exc

    return small


@pytest.mark.parametrize(
    "args",
    [
        ["init", "--home", "x" * 300],
        ["events", "tail", "--log", "x" * 300],
        ["doctor", "--check-server", "--server-config", "x" * 300],
        ["init", "--home", "loop"],
        ["serve", "--no-open", "--capsule-dir", "loop"],
    ],
)
def test_a_name_too_long_or_a_link_loop_is_one_line(args: list[str], tmp_path: Path) -> None:
    (tmp_path / "loop").symlink_to("loop")
    result = runner.invoke(app, args)
    assert result.exit_code != 0, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "error" in result.output.lower()


def test_a_path_without_permission_is_named() -> None:
    exc = PermissionError(errno.EACCES, os.strerror(errno.EACCES), "/locked/file")
    result = runner.invoke(_raises(exc), ["work"])
    assert result.exit_code == 2, result.output
    assert result.output.strip() == "error: Permission denied: /locked/file"


def test_a_url_used_as_a_path_is_not_shown() -> None:
    password = "hunter" + "2pw"
    exc = FileNotFoundError(errno.ENOENT, "No such file", f"s3:/nova:{password}@bucket")
    result = runner.invoke(_raises(exc), ["work"])
    assert result.exit_code == 2, result.output
    assert password not in result.output
    assert "URL" in result.output


@pytest.mark.parametrize(
    "exc",
    [
        OSError(errno.ENOSPC, os.strerror(errno.ENOSPC)),
        ConnectionRefusedError(errno.ECONNREFUSED, "refused", "/run/socket"),
        RuntimeError("a defect"),
    ],
)
def test_an_error_that_is_not_about_a_path_still_surfaces(exc: Exception) -> None:
    assert runner.invoke(_raises(exc), ["work"]).exception is exc
