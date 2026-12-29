"""A tool-call record may leave out what its source did not report, and every reader
takes that as unknown."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest

import novafabric
from novafabric.capture._tool_codec import unservable_tool_record_reason
from novafabric.capture.schema_validation import compute_verdict

ROOT = Path(__file__).parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "tool-calls"
UNREPORTED = (
    "started_at", "finished_at", "duration_ms", "transport", "mutates", "arguments", "result",
)
SCHEMAS = [
    Path(novafabric.__file__).parent / "schemas" / "tool-call.schema.json",
    ROOT / "schemas" / "tool-call.schema.json",
    ROOT / "ui" / "dashboard" / "src" / "data" / "schemas" / "tool-call.schema.json",
]


def _lines(name: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (FIXTURES / name).read_text().splitlines()]


def _errors(record: dict[str, Any], schema: Path) -> list[str]:
    validator = jsonschema.Draft202012Validator(
        json.loads(schema.read_text()), format_checker=jsonschema.FormatChecker()
    )
    # The 1.0 target differs from the schema in force in the version it asks for.
    if schema.parent == ROOT / "schemas":
        record = {**record, "schema_version": "1.0.0"}
    return [error.message for error in validator.iter_errors(record)]


@pytest.mark.parametrize("schema", SCHEMAS, ids=["in-force", "v1-target", "dashboard"])
def test_an_imported_record_without_the_unreported_fields_is_valid(schema: Path) -> None:
    for record in _lines("imported-valid.jsonl"):
        assert _errors(record, schema) == []


@pytest.mark.parametrize("schema", SCHEMAS, ids=["in-force", "v1-target", "dashboard"])
@pytest.mark.parametrize("record", _lines("imported-invalid.jsonl"),
                         ids=["mutates-text", "transport", "null-arguments", "no-name", "mcp"])
def test_a_wrong_value_is_still_invalid(schema: Path, record: dict[str, Any]) -> None:
    assert _errors(record, schema)


def _served(**changed: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "tool_name": "t", "transport": "mcp", "status": "success",
        "arguments": {}, "result": {"content": []},
    }
    record.update(changed)
    return {k: v for k, v in record.items() if v is not ...}


@pytest.mark.parametrize("absent", ["arguments", "result"])
def test_a_record_without_the_call_or_its_answer_is_not_servable(absent: str) -> None:
    assert unservable_tool_record_reason(_served(**{absent: ...})) is not None


@pytest.mark.parametrize("record", [
    _served(),
    _served(result=None),
    _served(status="error", result=...),
    _served(arguments=..., extensions={"io.novafabric.arguments_digest": "sha256:x"}),
], ids=["as-captured", "null-result", "failed-without-result", "digest-only"])
def test_a_captured_record_stays_servable(record: dict[str, Any]) -> None:
    assert unservable_tool_record_reason(record) is None


@pytest.mark.parametrize("target", ["arguments", "result"])
def test_an_absent_value_is_not_judged_against_its_declared_schema(
    tmp_path: Path, target: str
) -> None:
    (tmp_path / "s.json").write_text('{"type": "object"}')
    verdict = compute_verdict(
        {"status": "success", f"{target}_schema_ref": "s.json"}, schema_base_dir=tmp_path
    )
    assert verdict is not None
    assert verdict[f"{target}_valid"] is None
    assert verdict["errors"] == []
