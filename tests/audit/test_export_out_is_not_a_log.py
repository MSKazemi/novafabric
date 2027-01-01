"""``nova audit-log export --out`` must not open an audit log as its output.

Naming the log emptied it before it was read.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from novafabric.cli.main import app

_LINE = '{"ts": "2026-01-01T00:00:00Z"}\n'


@pytest.fixture
def log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "audit.jsonl"
    path.write_text(_LINE)
    return path


def _run(*args: str) -> Result:
    return CliRunner().invoke(app, ["audit-log", *args])


@pytest.mark.parametrize("command", ["export", "tail"])
@pytest.mark.parametrize("source", ["audit", "dashboard"])
def test_out_naming_the_log_is_refused(log: Path, command: str, source: str) -> None:
    """The other source's export must not overwrite it either."""
    result = _run(command, "--source", source, "--out", str(log))
    assert result.exit_code == 2, result.output
    assert log.read_text() == _LINE


def test_another_name_of_the_log_is_refused(log: Path, tmp_path: Path) -> None:
    link = tmp_path / "copy.jsonl"
    os.link(log, link)
    result = _run("export", "--out", str(link))
    assert result.exit_code == 2, result.output
    assert log.read_text() == _LINE


def test_out_naming_a_missing_log_is_refused(log: Path) -> None:
    log.unlink()
    result = _run("export", "--out", str(log))
    assert result.exit_code == 2, result.output
    assert not log.exists()


@pytest.mark.parametrize("out", ["missing/x.jsonl", "."])
def test_unwritable_out_is_reported(log: Path, out: str) -> None:
    result = _run("export", "--out", out)
    assert result.exit_code == 2, result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)


@pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="needs a mode the user obeys"
)
@pytest.mark.parametrize("command", ["export", "tail"])
def test_out_in_a_directory_that_cannot_be_searched_is_reported(
    log: Path, tmp_path: Path, command: str
) -> None:
    """``Path.exists`` raises there before Python 3.14."""
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0)
    try:
        result = _run(command, "--out", str(locked / "x.jsonl"))
    finally:
        locked.chmod(0o700)
    assert result.exit_code == 2, result.output
    assert result.exception is None or isinstance(result.exception, SystemExit)
