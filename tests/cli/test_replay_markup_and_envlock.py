"""``nova replay`` prints reports and messages as written; any ``env.lock`` shape is handled."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.replay._engine import ReplayEngine
from novafabric.replay._intervention import InterventionError

runner = CliRunner()

TAG = "x[/x]"


def _capsule(tmp_path: Path, env_lock: str | None = None, tool: str = "t") -> Path:
    capsule = tmp_path / "run-markup-1"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(
        yaml.dump({"run_id": "run-markup-1", "command": ["python", "-c", "pass"]})
    )
    (capsule / "model-calls.jsonl").write_text("")
    (capsule / "tool-calls.jsonl").write_text(
        json.dumps({"tool_name": tool, "call_id": "c1", "arguments": {}}) + "\n"
    )
    if env_lock is not None:
        (capsule / "env.lock").write_text(env_lock)
    return capsule


def _replay(tmp_path: Path, *args: str) -> Any:
    result = runner.invoke(
        app,
        ["replay", *args, "--output-dir", str(tmp_path / "out")],
        env={"COLUMNS": "400"},
    )
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(
        result.exception
    )
    return result


def test_dry_run_report_is_printed_as_written(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, tool=TAG)
    result = _replay(tmp_path, str(capsule), "--dry-run")
    report = next((tmp_path / "out").glob("*/dry_run_report.txt")).read_text()
    assert TAG in report
    for line in report.splitlines():
        assert line.strip() in result.output


def test_env_warning_is_printed_as_written(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, env_lock=f"python:\n  version: '{TAG}'\n")
    result = _replay(tmp_path, str(capsule), "--mode", "forensic")
    assert f"Python version changed: {TAG}" in result.output


def test_unknown_capsule_reference_is_printed_as_written(tmp_path: Path) -> None:
    result = _replay(tmp_path, TAG)
    assert result.exit_code == 1, result.output
    assert TAG in result.output


def test_intervention_error_is_printed_as_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _raise(self: ReplayEngine) -> None:
        raise InterventionError(f"bad intervention {TAG}")

    monkeypatch.setattr(ReplayEngine, "run", _raise)
    result = _replay(tmp_path, str(_capsule(tmp_path)))
    assert result.exit_code == 1, result.output
    assert TAG in result.output


@pytest.mark.parametrize("env_lock", ["- a\n- b\n", "just text\n", "42\n", "a: [\n"])
@pytest.mark.parametrize("mode", ["forensic", "exact", "mocked"])
def test_non_mapping_env_lock_warns_in_every_mode(
    tmp_path: Path, env_lock: str, mode: str
) -> None:
    result = _replay(tmp_path, str(_capsule(tmp_path, env_lock)), "--mode", mode)
    assert "env.lock env.lock" not in result.output
    assert "env.lock is not a mapping" in result.output, result.output


def test_replay_written_path_is_printed_as_written(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path)
    out = tmp_path / TAG
    out.mkdir(parents=True)
    result = runner.invoke(
        app,
        ["replay", str(capsule), "--mode", "forensic", "--output-dir", str(out)],
        env={"COLUMNS": "400"},
    )
    assert result.exception is None, repr(result.exception)
    assert str(out) in result.output.replace("\n", "")
