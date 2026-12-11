"""``nova capture`` refuses a ``--timeout`` no runner can use."""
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


@pytest.mark.parametrize("value", ["inf", "-inf", "nan", "0", "-1"])
@pytest.mark.parametrize("backend", ["local", "slurm", "lsf", "pbs"])
def test_unusable_timeout_is_a_usage_error(store: Path, backend: str, value: str) -> None:
    result = runner.invoke(app, [
        "capture", "--runner", backend, "--runner-option", "partition=p",
        f"--timeout={value}", "-o", str(store), "--", "true",
    ])

    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit)
    assert "--timeout" in result.output
    assert not store.exists()  # refused before any capsule is made


def test_fractional_timeout_is_accepted(store: Path) -> None:
    result = runner.invoke(app, ["capture", "--timeout", "30.5", "-o", str(store), "--", "true"])

    assert result.exit_code == 0, result.output
