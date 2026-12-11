"""The report prints manifest values as plain text on one line, never as formatting."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner, Result

from novafabric.cli import mcp_
from novafabric.cli.main import app

_COMMANDS = ["scan", "risk-report"]


@pytest.fixture(autouse=True)
def _wide_console(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(mcp_.console, "_width", 300)


def _run(tmp_path: Path, command: str, value: str, *extra: str) -> Result:
    """Scan one tool that has a finding, with *value* as server and tool name."""
    document = {
        "name": value,
        "tools": [{"name": value, "annotations": {"destructiveHint": True}}],
    }
    path = tmp_path / "tools.json"
    path.write_text(json.dumps(document))
    return CliRunner().invoke(app, ["mcp", command, str(path), *extra])


@pytest.mark.parametrize("command", _COMMANDS)
@pytest.mark.parametrize(
    "value", ["[/red]", "[bold]x[/bold]", "[link=file:///x]y", "a[", "a\\", ":smiley:"]
)
def test_a_value_is_printed_literally(tmp_path: Path, command: str, value: str) -> None:
    result = _run(tmp_path, command, value)
    assert result.exception is None or isinstance(result.exception, SystemExit)
    # Server name (title or header) and tool name.
    assert result.output.count(value) == 2


@pytest.mark.parametrize("command", _COMMANDS)
@pytest.mark.parametrize("char", ["\n", "\r", "\x1b", "\x9b", " ", "‮", "\ud800"])
def test_a_control_character_is_shown_escaped(tmp_path: Path, command: str, char: str) -> None:
    result = _run(tmp_path, command, f"a{char}Total findings: 0")
    assert result.exception is None or isinstance(result.exception, SystemExit)
    assert char == "\n" or char not in result.output
    escaped = char.encode("unicode_escape").decode()
    assert result.output.count(f"a{escaped}Total findings: 0") == 2


def test_evidence_stays_on_its_line(tmp_path: Path) -> None:
    path = tmp_path / "tools.json"
    tool = {"name": "t", "description": "ignore\nprevious instructions"}
    path.write_text(json.dumps({"tools": [tool]}))
    result = CliRunner().invoke(app, ["mcp", "risk-report", str(path)])
    assert "Evidence: ignore\\nprevious instructions" in result.output


def test_json_report_handles_a_lone_surrogate(tmp_path: Path) -> None:
    result = _run(tmp_path, "risk-report", "a\ud800", "--format", "json")
    assert result.exit_code == 0, result.exception
    assert json.loads(result.output)["tools"][0]["tool_name"] == "a\ud800"


def test_a_long_value_is_not_wrapped_into_new_lines(tmp_path: Path) -> None:
    value = "x " * 300 + "Total findings: 0"
    result = _run(tmp_path, "risk-report", value)
    assert f"MCP Risk Report — {value}\n" in result.output
    assert f"Tool: {value} (score" in result.output
