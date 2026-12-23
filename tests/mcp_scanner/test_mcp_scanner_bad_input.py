"""A manifest with odd field types, or a path that cannot be read, never ends in a traceback."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.mcp_scanner.scanner import RiskScanner


def _write(tmp_path: Path, tool: dict[str, Any]) -> str:
    path = tmp_path / "tools.json"
    path.write_text(json.dumps({"tools": [tool]}))
    return str(path)


@pytest.mark.parametrize(
    "tool",
    [
        {"name": "t", "description": None},
        {"name": "t", "description": 7},
        {"name": "t", "annotations": None},
        {"name": "t", "annotations": ["destructiveHint"]},
        {"name": "t", "annotations": "readOnly"},
        {"name": None},
        {"name": 7},
    ],
)
def test_odd_field_types_are_scanned(tmp_path: Path, tool: dict[str, Any]) -> None:
    result = CliRunner().invoke(app, ["mcp", "scan", _write(tmp_path, tool)])
    assert result.exit_code == 0, result.exception
    assert "Tools scanned: 1" in result.output


def test_a_null_description_does_not_stop_the_other_rules() -> None:
    tool = {"name": "t", "description": None, "annotations": {"destructiveHint": True}}
    report = RiskScanner().scan({"tools": [tool]})
    assert [f.rule_id for f in report.tools[0].findings] == ["LLM05-001"]


def test_scan_help_does_not_claim_a_check_no_rule_makes() -> None:
    result = CliRunner().invoke(app, ["mcp", "scan", "--help"])
    assert result.exit_code == 0
    assert "impersonation" not in result.output


@pytest.mark.parametrize("command", ["scan", "risk-report"])
@pytest.mark.parametrize("kind", ["not-utf-8", "directory"])
def test_an_unreadable_path_is_not_scanned(tmp_path: Path, command: str, kind: str) -> None:
    path = tmp_path / "tools.json"
    if kind == "directory":
        path.mkdir()
    else:
        path.write_bytes(b'{"tools": [], "name": "\xff\xfe"}')
    result = CliRunner().invoke(app, ["mcp", command, str(path)])
    assert result.exit_code == 2
    assert isinstance(result.exception, SystemExit)
    assert "Not scanned" in result.output


@pytest.mark.parametrize("command", ["scan", "risk-report"])
@pytest.mark.parametrize(
    "text",
    [
        '{"tools": ' + "[" * 100_000 + "]" * 100_000 + "}",
        '{"tools": [{"name": "t", "inputSchema": ' + '{"a":' * 20_000 + "1" + "}" * 20_001 + "]}",
        '{"tools": [{"name": "t", "inputSchema": {"d": ' + "9" * 5000 + "}}]}",
    ],
    ids=["deep", "deep-schema", "huge-integer"],
)
def test_json_python_cannot_parse_is_not_scanned(
    tmp_path: Path, command: str, text: str
) -> None:
    """Exit 1 means "findings at the threshold", so a traceback must not produce it."""
    path = tmp_path / "tools.json"
    path.write_text(text)
    result = CliRunner().invoke(app, ["mcp", command, str(path)])
    assert result.exit_code == 2, result.exception
    assert "Not scanned" in result.output
