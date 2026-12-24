"""``--assert-no-regressions`` says what failed it, in text and in JSON."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app

SCHEMAS = (
    Path(__file__).parents[1] / "schemas" / "diff-report.schema.json",
    Path(__file__).parents[1] / "src/novafabric/schemas/diff-report.schema.json",
)


def _capsule(root: Path, name: str, output: str = "same\n") -> str:
    capsule = root / name
    (capsule / "inputs").mkdir(parents=True)
    (capsule / "outputs").mkdir()
    manifest = {"schema_version": "0.1.0", "run_id": name, "status": "success"}
    (capsule / "capsule.yaml").write_text(yaml.dump(manifest))
    (capsule / "env.lock").write_text(yaml.dump({"python": {"version": "3.12.3"}}))
    (capsule / "model-calls.jsonl").write_text("")
    (capsule / "tool-calls.jsonl").write_text("")
    (capsule / "outputs" / "stdout.txt").write_text(output)
    return str(capsule)


def _diff(*args: str) -> Any:
    return CliRunner().invoke(app, ["diff", *args])


def _document(result: Any) -> dict[str, Any]:
    document: dict[str, Any] = json.loads(result.stdout)
    for schema in SCHEMAS:
        jsonschema.validate(document, json.loads(schema.read_text()))
    return document


def test_text_names_the_section_on_stderr(tmp_path: Path) -> None:
    a, b = _capsule(tmp_path, "A"), _capsule(tmp_path, "B", "other\n")
    result = _diff(a, b, "--assert-no-regressions")
    assert result.exit_code == 1
    line = "--assert-no-regressions: failed: the two sides differ in outputs (1 changed)"
    assert line in " ".join(result.stderr.split())
    assert "--assert-no-regressions" not in result.stdout


def test_json_names_the_section(tmp_path: Path) -> None:
    a, b = _capsule(tmp_path, "A"), _capsule(tmp_path, "B", "other\n")
    result = _diff(a, b, "--assert-no-regressions", "--output-format", "json")
    assert result.exit_code == 1
    gate = _document(result)["assert_no_regressions"]
    assert gate["result"] == "fail"
    assert gate["failed_on"] == [
        {"section": "outputs", "changed": 1, "added": 0, "removed": 0}
    ]
    assert result.stderr == ""


def test_a_pass_names_nothing(tmp_path: Path) -> None:
    a, b = _capsule(tmp_path, "A"), _capsule(tmp_path, "B")
    text = _diff(a, b, "--assert-no-regressions")
    assert (text.exit_code, text.stderr) == (0, "")
    result = _diff(a, b, "--assert-no-regressions", "--output-format", "json")
    assert result.exit_code == 0
    gate = _document(result)["assert_no_regressions"]
    assert (gate["result"], gate["failed_on"]) == ("pass", [])


def test_a_side_that_cannot_be_read_is_not_a_regression(tmp_path: Path) -> None:
    a, b = _capsule(tmp_path, "A"), _capsule(tmp_path, "B")
    (Path(b) / "model-calls.jsonl").write_text("{not json\n")
    result = _diff(a, b, "--assert-no-regressions", "--output-format", "json")
    assert result.exit_code not in (0, 1)
    gate = _document(result)["assert_no_regressions"]
    assert gate["result"] == "cannot_compare"
    assert gate["reason"]


def test_the_key_is_absent_without_the_flag(tmp_path: Path) -> None:
    a, b = _capsule(tmp_path, "A"), _capsule(tmp_path, "B", "other\n")
    result = _diff(a, b, "--output-format", "json")
    assert result.exit_code == 0
    assert "assert_no_regressions" not in _document(result)
    assert "--assert-no-regressions" not in _diff(a, b).output
