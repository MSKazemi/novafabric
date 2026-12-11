"""``nova toolschema`` prints input as written, and says when nothing was checked."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from typer.testing import CliRunner

from novafabric.cli.toolschema import app

runner = CliRunner()

TAG = "x[/b]"
SCHEMA = {"type": "object", "properties": {"a": {"type": "string"}}}


def _run(*args: str, exit_code: int = 0) -> str:
    result = runner.invoke(app, list(args), env={"COLUMNS": "400"})
    assert result.exception is None or isinstance(result.exception, SystemExit), repr(
        result.exception
    )
    assert result.exit_code == exit_code, result.output
    return result.output


def _json(path: Path, value: Any) -> str:
    path.write_text(json.dumps(value))
    return str(path)


def test_impact_prints_the_tool_id(tmp_path: Path) -> None:
    doc = _json(tmp_path / "calls.json", {"tool_id": TAG, "tool_calls": []})
    assert TAG in _run("impact", doc, "--new-schema", _json(tmp_path / "s.json", SCHEMA))


def test_impact_with_no_checked_calls_says_so(tmp_path: Path) -> None:
    doc = _json(tmp_path / "calls.json", {"tool_calls": [{"run_id": "r1"}]})
    output = _run("impact", doc, "--new-schema", _json(tmp_path / "s.json", SCHEMA))
    assert "nothing checked" in output
    assert "no runs break" not in output


def test_impact_with_a_checked_call_still_says_no_runs_break(tmp_path: Path) -> None:
    doc = _json(
        tmp_path / "calls.json", {"tool_calls": [{"run_id": "r1", "arguments": {"a": "b"}}]}
    )
    output = _run("impact", doc, "--new-schema", _json(tmp_path / "s.json", SCHEMA))
    assert "no runs break" in output


def test_impact_missing_paths(tmp_path: Path) -> None:
    schema = _json(tmp_path / "s.json", SCHEMA)
    assert TAG in _run("impact", str(tmp_path / TAG), "--new-schema", schema, exit_code=2)
    doc = _json(tmp_path / "calls.json", {"tool_calls": []})
    assert TAG in _run("impact", doc, "--new-schema", str(tmp_path / TAG), exit_code=2)


def test_track_missing_schema_path(tmp_path: Path) -> None:
    schema = _json(tmp_path / "s.json", SCHEMA)
    output = _run(
        "track", "--tool", "t", "--from-schema", str(tmp_path / TAG), "--to-schema", schema,
        exit_code=2,
    )
    assert TAG in output


def test_track_prints_tool_id_and_property_names(tmp_path: Path) -> None:
    new = {"type": "object", "properties": {"a": {"type": "string"}, TAG: {"type": "string"}}}
    output = _run(
        "track", "--tool", TAG,
        "--from-schema", _json(tmp_path / "a.json", SCHEMA),
        "--to-schema", _json(tmp_path / "b.json", new),
    )
    assert output.count(TAG) >= 2, output


def test_deprecations_prints_options_and_run_ids(tmp_path: Path) -> None:
    capsule = tmp_path / "capsules" / "c1"
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(f"run_id: '{TAG}'\ncreated_at: '2026-01-01T00:00:00Z'\n")
    calls = [{"tool_name": TAG, "tool_version": TAG, "run_id": TAG}]
    (capsule / "tool-calls.jsonl").write_text("\n".join(json.dumps(c) for c in calls) + "\n")
    output = _run(
        "deprecations", "--capsules", str(tmp_path / "capsules"), "--tool", TAG,
        "--version", TAG, "--deprecated-at", "2026-01-01", "--successor", TAG,
    )
    assert output.count(TAG) >= 4, output
