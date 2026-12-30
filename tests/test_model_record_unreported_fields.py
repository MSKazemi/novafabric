"""An imported model-call record may leave out what its source did not report. Every
other record still needs those fields."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest

import novafabric

ROOT = Path(__file__).parents[1]
FIXTURES = ROOT / "tests" / "fixtures" / "model-calls"
UNREPORTED = (
    "started_at", "finished_at", "duration_ms", "gen_ai.system", "gen_ai.request.model",
    "gen_ai.response.model", "gen_ai.request.messages", "gen_ai.response.choices",
)
SCHEMAS = [
    Path(novafabric.__file__).parent / "schemas" / "model-call.schema.json",
    ROOT / "schemas" / "model-call.schema.json",
    ROOT / "ui" / "dashboard" / "src" / "data" / "schemas" / "model-call.schema.json",
]
IDS = ["in-force", "v1-target", "dashboard"]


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


@pytest.mark.parametrize("schema", SCHEMAS, ids=IDS)
def test_an_imported_record_without_the_unreported_fields_is_valid(schema: Path) -> None:
    for record in _lines("imported-valid.jsonl"):
        assert _errors(record, schema) == []


@pytest.mark.parametrize("schema", SCHEMAS, ids=IDS)
@pytest.mark.parametrize(
    "record",
    _lines("imported-invalid.jsonl"),
    ids=[
        "not-imported", "empty-model", "null-messages", "negative-duration", "no-status",
        "empty-operation",
    ],
)
def test_a_wrong_value_is_still_invalid(schema: Path, record: dict[str, Any]) -> None:
    assert _errors(record, schema)


@pytest.mark.parametrize("schema", SCHEMAS, ids=IDS)
@pytest.mark.parametrize("field", UNREPORTED)
def test_a_captured_record_still_needs_the_field(schema: Path, field: str) -> None:
    captured = {
        **_lines("imported-valid.jsonl")[0],
        "started_at": "2026-07-07T12:00:00Z", "finished_at": "2026-07-07T12:00:01Z",
        "duration_ms": 1000, "gen_ai.system": "openai", "gen_ai.request.model": "m",
        "gen_ai.response.model": "m", "gen_ai.request.messages": [],
        "gen_ai.response.choices": [],
    }
    del captured["novafabric.mapping_version"]
    assert _errors(captured, schema) == []

    del captured[field]

    assert _errors(captured, schema)


@pytest.mark.parametrize("schema", SCHEMAS, ids=IDS)
def test_an_empty_mapping_mark_relaxes_nothing(schema: Path) -> None:
    record = {**_lines("imported-valid.jsonl")[0], "novafabric.mapping_version": ""}

    assert any("is a required property" in error for error in _errors(record, schema))


@pytest.mark.parametrize("schema", SCHEMAS, ids=IDS)
@pytest.mark.parametrize("mark", [None, ""], ids=["no-mark", "empty-mark"])
def test_an_operation_name_outside_the_list_needs_the_import_mark(
    schema: Path, mark: str | None
) -> None:
    imported = _lines("imported-valid.jsonl")[-1]
    assert imported["gen_ai.operation.name"] == "self_check_input"
    assert _errors(imported, schema) == []

    captured = {
        **imported,
        "started_at": "2026-07-07T12:00:00Z", "finished_at": "2026-07-07T12:00:01Z",
        "duration_ms": 1000, "gen_ai.system": "openai", "gen_ai.request.model": "m",
        "gen_ai.response.model": "m", "gen_ai.request.messages": [],
        "gen_ai.response.choices": [],
    }
    del captured["novafabric.mapping_version"]
    if mark is not None:
        captured["novafabric.mapping_version"] = mark

    assert any("self_check_input" in error for error in _errors(captured, schema))
    assert _errors({**captured, "gen_ai.operation.name": "chat"}, schema) == []


@pytest.mark.parametrize("schema", SCHEMAS, ids=IDS)
def test_a_replay_placeholder_keeps_the_listed_operation_names(schema: Path) -> None:
    placeholder = {
        "schema_version": "0.1.0", "model_call_id": "01J00000000000000000000004",
        "extensions": {"io.novafabric.replay_placeholder": "refused"},
        "gen_ai.operation.name": "general",
    }

    assert any("general" in error for error in _errors(placeholder, schema))
