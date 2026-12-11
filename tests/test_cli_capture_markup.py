"""``nova capture`` prints runner errors and paths as text, not as Rich markup."""
from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

runner = CliRunner()


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.chdir(tmp_path)
    return tmp_path / "runs"


def test_runner_error_with_markup_is_printed_as_written(store: Path) -> None:
    result = runner.invoke(app, ["capture", "-o", str(store), "--", "no-such-foo[/x]"])

    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 127
    assert "command not found: no-such-foo[/x]" in result.output.replace("\n", "")


def test_capsule_path_with_brackets_is_printed_whole(tmp_path: Path, store: Path) -> None:
    result = runner.invoke(app, ["capture", "-o", "r[bold]", "--", "true"])

    assert result.exit_code == 0, result.output
    assert "r[bold]" in result.output.replace("\n", "")
