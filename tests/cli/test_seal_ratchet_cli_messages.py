"""``nova seal ratchet`` reports damaged state and prints node ids as written."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.seal_propose import seal_app

runner = CliRunner()


@pytest.fixture(autouse=True)
def state_dir(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    directory = tmp_path / "ratchet"
    monkeypatch.setenv("NOVAFABRIC_RATCHET_DIR", str(directory))
    return directory


def _ratchet(command: str, node_id: str, exit_code: int = 0) -> Any:
    result = runner.invoke(
        seal_app, ["ratchet", command, "--node-id", node_id], env={"COLUMNS": "400"}
    )
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(
        result.exception
    )
    assert result.exit_code == exit_code, result.output
    return result


def test_status_with_a_damaged_registry_exits_1(state_dir: Path) -> None:
    _ratchet("init", "node-a")
    (state_dir / "epoch-registry.jsonl").write_text("not json\n")
    result = _ratchet("status", "node-a", exit_code=1)
    assert "corrupt epoch registry" in result.output


@pytest.mark.parametrize("command", ["init", "rotate", "status"])
def test_refused_node_id_exits_with_a_message(command: str) -> None:
    result = _ratchet(command, "x[/b]", exit_code=1)
    assert "invalid node_id" in result.output


def test_node_id_is_printed_as_written_on_success() -> None:
    node = "n[bold]"
    for command in ("init", "rotate", "status"):
        assert node in _ratchet(command, node).output
