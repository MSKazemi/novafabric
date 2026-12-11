"""`nova graph agent -o FILE` reports an unwritable FILE as an error, not a traceback."""

from __future__ import annotations

import json
from pathlib import Path

from typer.testing import CliRunner

from agent_graph.conftest import CapsuleFactory, model_call, span
from novafabric.cli.main import app

runner = CliRunner()

SP = "9b2d04dac8e91f3a"
MC = "01HXAY7M6FN9TQGE0V0M7PAY1Q"


def _capsule(make_capsule: CapsuleFactory) -> Path:
    return make_capsule(spans=[span(SP, None)], model_calls=[model_call(MC, SP)])


def test_output_into_missing_directory_fails_cleanly(
    make_capsule: CapsuleFactory, tmp_path: Path
) -> None:
    target = tmp_path / "no-such-dir" / "graph.json"
    result = runner.invoke(
        app, ["graph", "agent", str(_capsule(make_capsule)), "-o", str(target)]
    )
    assert isinstance(result.exception, SystemExit)
    assert result.exit_code == 1
    assert "Graph error: cannot write" in result.output
    assert "Wrote" not in result.output
    assert not target.exists()


def test_output_that_is_a_directory_fails_cleanly(
    make_capsule: CapsuleFactory, tmp_path: Path
) -> None:
    target = tmp_path / "a-directory"
    target.mkdir()
    result = runner.invoke(
        app,
        ["graph", "agent", str(_capsule(make_capsule)), "--digest", "-o", str(target)],
    )
    assert isinstance(result.exception, SystemExit)
    assert result.exit_code == 1
    assert "Graph error: cannot write" in result.output
    assert target.is_dir()


def test_writable_output_still_written(
    make_capsule: CapsuleFactory, tmp_path: Path
) -> None:
    target = tmp_path / "graph.json"
    result = runner.invoke(
        app, ["graph", "agent", str(_capsule(make_capsule)), "-o", str(target)]
    )
    assert result.exit_code == 0, result.output
    assert f"Wrote {target}" in result.output
    assert json.loads(target.read_text(encoding="utf-8"))["graph_digest"].startswith(
        "sha256:"
    )
