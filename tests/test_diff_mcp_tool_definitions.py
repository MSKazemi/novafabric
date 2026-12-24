"""``nova diff`` says when an MCP tool's definition differs between two runs.

It is information: no count, verdict or exit code changes. A definition that was
not recorded is "not known", never "same" and never "changed".
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from jsonschema import Draft202012Validator
from typer.testing import CliRunner

from novafabric.capture._tool_codec import MCP_TOOL_DEFINITION_EXT
from novafabric.cli.main import app
from novafabric.diff import DiffEngine

ROOT = Path(__file__).resolve().parents[1]
SCHEMAS = ["src/novafabric/schemas/diff-report.schema.json", "schemas/diff-report.schema.json"]
ONE, TWO = "sha256:" + "1" * 64, "sha256:" + "2" * 64
MISSING = "(no key)"


def _call(definition: str, *, name: str = "read", server: str = "files") -> dict[str, Any]:
    return {
        "tool_call_id": f"T-{name}",
        "tool_name": name,
        "tool_provider": f"mcp://{server}",
        "transport": "mcp",
        "arguments": {},
        "result": {"content": []},
        "status": "success",
        "extensions": {} if definition == MISSING else {MCP_TOOL_DEFINITION_EXT: definition},
    }


def _capsule(root: Path, run_id: str, *calls: dict[str, Any], **manifest: Any) -> Path:
    capsule = root / run_id
    (capsule / "outputs").mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(
        yaml.dump({"run_id": run_id, "status": "success", **manifest})
    )
    (capsule / "model-calls.jsonl").write_text("")
    (capsule / "tool-calls.jsonl").write_text("".join(json.dumps(c) + "\n" for c in calls))
    return capsule


def _names(found: dict[str, Any], kind: str) -> list[str]:
    return [entry["tool_name"] for entry in found[kind]]


def _nova(*args: object) -> Any:
    return CliRunner().invoke(app, ["diff", *map(str, args)])


def test_a_changed_definition_is_said_and_fails_nothing(tmp_path: Path) -> None:
    a, b = _capsule(tmp_path, "A", _call(ONE)), _capsule(tmp_path, "B", _call(TWO))

    text = _nova(a, b, "--assert-no-regressions")
    assert text.exit_code == 0, text.output
    assert "MCP tool definitions (information, not counted):" in text.output
    assert "read (mcp://files): sha256:111111111111 → sha256:222222222222" in text.output
    assert "changed=0" in text.output
    assert "No differences found in the runs; an MCP tool definition differs." in text.output

    result = _nova(a, b, "--assert-no-regressions", "--output-format", "json")
    assert result.exit_code == 0
    document = json.loads(result.stdout)
    assert (document["has_changes"], document["complete"]) == (False, True)
    assert document["tool_definitions"] == {
        "changed": [{
            "server": "files", "tool_name": "read", "before": [ONE], "after": [TWO],
            "unknown_calls": {"a": 0, "b": 0},
        }],
        "same": [],
        "not_known": [],
    }
    for schema in SCHEMAS:
        Draft202012Validator(json.loads((ROOT / schema).read_text())).validate(document)

    github = _nova(a, b, "--output-format", "github-annotation").output
    assert "::notice title=NovaFabric Diff::MCP tool definition: read (mcp://files)" in github
    assert "::error" not in github


@pytest.mark.parametrize("absent", ["unknown", MISSING, "sha256:short", ""])
@pytest.mark.parametrize("other", [ONE, "unknown", MISSING])
def test_what_was_not_recorded_is_not_known(tmp_path: Path, absent: str, other: str) -> None:
    a, b = _capsule(tmp_path, "A", _call(absent)), _capsule(tmp_path, "B", _call(other))
    for left, right in ((a, b), (b, a)):
        report = DiffEngine().compare(left, right)
        found = report.tool_definitions
        assert (found["changed"], found["same"]) == ([], [])
        assert _names(found, "not_known") == ["read"]
        assert not report.has_changes and report.is_complete
    assert "not known, so not compared: read" in _nova(a, b).output


def test_the_same_definition_is_only_in_the_json(tmp_path: Path) -> None:
    a = _capsule(tmp_path, "A", _call("unknown"), _call(ONE))
    b = _capsule(tmp_path, "B", _call(ONE))
    found = DiffEngine().compare(a, b).tool_definitions
    assert _names(found, "same") == ["read"]
    assert found["same"][0]["unknown_calls"] == {"a": 1, "b": 0}
    output = _nova(a, b).output
    assert "MCP tool definitions" not in output


def test_a_definition_that_changed_during_one_run_differs(tmp_path: Path) -> None:
    a = _capsule(tmp_path, "A", _call(ONE), _call(ONE))
    b = _capsule(tmp_path, "B", _call(ONE), _call(TWO))
    changed = DiffEngine().compare(a, b).tool_definitions["changed"]
    assert [(entry["before"], entry["after"]) for entry in changed] == [([ONE], [ONE, TWO])]


def test_only_the_same_tool_of_the_same_server_is_compared(tmp_path: Path) -> None:
    a = _capsule(tmp_path, "A", _call(ONE), _call(ONE, name="only-a"))
    b = _capsule(tmp_path, "B", _call(TWO, server="other"), _call(TWO, name="only-b"))
    assert DiffEngine().compare(a, b).tool_definitions == {}
    assert "tool_definitions" not in DiffEngine().compare(a, b).as_dict()


@pytest.mark.parametrize("servers", [("files", "unknown"), ("unknown", "unknown")])
def test_a_server_that_gave_no_name_cannot_be_told_apart(
    tmp_path: Path, servers: tuple[str, str]
) -> None:
    a = _capsule(tmp_path, "A", _call(ONE, server=servers[0]))
    b = _capsule(tmp_path, "B", _call(TWO, server=servers[1]))
    found = DiffEngine().compare(a, b).tool_definitions
    assert found["changed"] == found["same"] == []
    assert set(_names(found, "not_known")) == {"read"}


def test_a_replay_capsule_holds_copies_so_nothing_is_known(tmp_path: Path) -> None:
    """Its records name what the original run was offered, not what the replay was."""
    a = _capsule(tmp_path, "A", _call(ONE))
    b = _capsule(tmp_path, "B", _call(ONE), replay_mode="mocked", replay_of_run_id="A")
    found = DiffEngine().compare(a, b).tool_definitions
    assert _names(found, "not_known") == ["read"]
    assert found["same"] == []


def test_a_tool_that_is_not_mcp_has_no_line(tmp_path: Path) -> None:
    call = {**_call(MISSING), "transport": "python", "tool_provider": "python"}
    a, b = _capsule(tmp_path, "A", call), _capsule(tmp_path, "B", call)
    assert DiffEngine().compare(a, b).tool_definitions == {}
    assert "definition" not in _nova(a, b).output


def test_a_tool_name_cannot_forge_a_line(tmp_path: Path) -> None:
    name = "read\n::error::forged"
    a = _capsule(tmp_path, "A", _call(ONE, name=name))
    b = _capsule(tmp_path, "B", _call(TWO, name=name))
    for fmt in ("text", "github-annotation"):
        lines = _nova(a, b, "--output-format", fmt).output.splitlines()
        assert not any(line.startswith("::error") for line in lines), fmt
