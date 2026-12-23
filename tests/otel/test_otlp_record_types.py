"""OTLP ingest keeps the fields it writes within the record schemas' types."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest

import novafabric
from novafabric.otel.genai_ingest import ingest_otlp_json, write_ingest_capsule

FIXTURE = Path(__file__).parents[1] / "fixtures" / "otlp" / "record-types" / "export.json"
SCHEMAS = Path(novafabric.__file__).parent / "schemas"
_STREAMS = {"model-call": "model-calls.jsonl", "tool-call": "tool-calls.jsonl"}


def _field_errors(record: dict[str, Any], kind: str) -> list[str]:
    """Errors on the values *record* holds.

    Errors on the record as a whole are left out: an imported record does not
    carry every field the schema requires.
    """
    schema = json.loads((SCHEMAS / f"{kind}-call.schema.json").read_text())
    errors = jsonschema.Draft202012Validator(schema).iter_errors(record)
    return sorted(f"{e.absolute_path[0]}: {e.validator}" for e in errors if e.absolute_path)


@pytest.mark.parametrize("content", ["digest", "full"])
def test_written_records_keep_to_the_schema_types(tmp_path: Path, content: str) -> None:
    result = ingest_otlp_json(json.loads(FIXTURE.read_text()), content=content)
    capsule = write_ingest_capsule(result, tmp_path)
    for name, stream in _STREAMS.items():
        (line,) = (capsule / stream).read_text().splitlines()
        assert _field_errors(json.loads(line), name.split("-")[0]) == []


@pytest.mark.parametrize("content", ["digest", "full"])
def test_a_mistyped_value_is_carried_or_described_never_dropped(content: str) -> None:
    payload = json.loads(FIXTURE.read_text())
    span = payload["resourceSpans"][0]["scopeSpans"][0]["spans"][0]
    sent = {attribute["key"] for attribute in span["attributes"]}
    (record,) = ingest_otlp_json(payload, content=content).model_calls

    carried = set(record.get("otlp.unmapped", {}))
    withheld = set(record.get("otlp.content_withheld", {}))
    # The operation falls back to "chat", as for a span that names none.
    assert record["gen_ai.operation.name"] == "chat"
    assert sent - carried - withheld == set()
    assert carried & withheld == set()
    assert record["otlp.unmapped"]["gen_ai.system"] == 5


def test_an_unnamed_tool_span_is_recorded_as_unknown() -> None:
    (record,) = ingest_otlp_json(json.loads(FIXTURE.read_text())).tool_calls
    assert record["tool_name"] == "unknown"
