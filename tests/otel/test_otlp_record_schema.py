"""Records written by OTLP ingest, checked against the full record schemas.

A span does not say everything a captured record holds. Ingest writes what it knows
and leaves the rest out rather than invent it, which the schemas allow of an imported
record, so no record has an error here.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest

import novafabric
from novafabric._lines import MAX_JSONL_LINE_BYTES
from novafabric.otel.genai_ingest import (
    ingest_otlp_json,
    ingest_otlp_protobuf,
    write_ingest_capsule,
)

FIXTURES = Path(__file__).parents[1] / "fixtures" / "otlp"
SCHEMAS = Path(novafabric.__file__).parent / "schemas"
CANONICAL_SCHEMAS = Path(__file__).parents[2] / "schemas"


def _errors(record: dict[str, Any], kind: str, schemas: Path = SCHEMAS) -> list[str]:
    """Every error of *record* against a full schema, one line each."""
    schema = json.loads((schemas / f"{kind}-call.schema.json").read_text())
    validator = jsonschema.Draft202012Validator(
        schema, format_checker=jsonschema.FormatChecker()
    )
    found = []
    for error in validator.iter_errors(record):
        if error.validator == "required" and not error.absolute_path:
            found.append(f"missing {error.message.split(chr(39))[1]}")
        else:
            where = ".".join(str(part) for part in error.absolute_path)
            found.append(f"{where or '<record>'}: {error.message}")
    return sorted(found)


def _span(number: int, attributes: dict[str, Any]) -> dict[str, Any]:
    return {
        "traceId": "a" * 32,
        "spanId": f"{number:016x}",
        "parentSpanId": "b" * 16,
        "startTimeUnixNano": "1783420800000000000",
        "endTimeUnixNano": "1783420801000000000",
        "attributes": attributes,
    }


def _export(*spans: dict[str, Any]) -> dict[str, Any]:
    return {"resourceSpans": [{"scopeSpans": [{"spans": list(spans)}]}]}


def _model_span(**changed: Any) -> dict[str, Any]:
    """A model span that reports everything a model-call record requires."""
    attributes: dict[str, Any] = {
        "gen_ai.operation.name": "chat",
        "gen_ai.system": "openai",
        "gen_ai.request.model": "m",
        "gen_ai.response.model": "m",
        "gen_ai.request.messages": [{"role": "user", "content": "q"}],
        "gen_ai.response.choices": [
            {"index": 0, "message": {"role": "assistant", "content": "a"}, "finish_reason": "stop"}
        ],
        "gen_ai.input.messages": "[]",
        "gen_ai.output.messages": "[]",
        "gen_ai.system_instructions": "s",
        "gen_ai.usage.input_tokens": 1,
        "gen_ai.usage.output_tokens": 2,
        "gen_ai.request.choice.count": 1,
        "gen_ai.future.attribute": 3,
    }
    attributes.update(changed)
    return _span(1, attributes)


def _tool_span() -> dict[str, Any]:
    return _span(
        2,
        {
            "gen_ai.operation.name": "execute_tool",
            "gen_ai.tool.name": "search",
            "gen_ai.tool.call.id": "call_1",
            "gen_ai.tool.description": "look up",
            "gen_ai.tool.type": "function",
            "gen_ai.future.attribute": 3,
        },
    )


def _written(capsule: Path, stream: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (capsule / stream).read_text().splitlines()]


def test_a_span_that_reports_everything_gives_a_valid_model_call(tmp_path: Path) -> None:
    result = ingest_otlp_json(_export(_model_span()), content="full")
    (record,) = _written(write_ingest_capsule(result, tmp_path), "model-calls.jsonl")
    assert _errors(record, "model") == []


def test_a_record_without_the_withheld_content_is_valid(tmp_path: Path) -> None:
    result = ingest_otlp_json(_export(_model_span()))
    (record,) = _written(write_ingest_capsule(result, tmp_path), "model-calls.jsonl")
    assert not {"gen_ai.request.messages", "gen_ai.response.choices"} & set(record)
    assert _errors(record, "model") == []


def test_a_span_that_reports_nothing_about_the_model_gives_a_valid_record(
    tmp_path: Path,
) -> None:
    span = _span(1, {"gen_ai.operation.name": "chat"})
    del span["startTimeUnixNano"], span["endTimeUnixNano"]
    result = ingest_otlp_json(_export(span), content="full")
    (record,) = _written(write_ingest_capsule(result, tmp_path), "model-calls.jsonl")
    assert not {"started_at", "duration_ms", "gen_ai.request.model"} & set(record)
    assert _errors(record, "model") == []


@pytest.mark.parametrize("content", ["digest", "full"])
def test_a_tool_call_leaves_out_only_what_a_span_does_not_say(
    tmp_path: Path, content: str
) -> None:
    result = ingest_otlp_json(_export(_tool_span()), content=content)
    (record,) = _written(write_ingest_capsule(result, tmp_path), "tool-calls.jsonl")
    assert _errors(record, "tool") == []
    assert not {"arguments", "mutates", "result", "transport"} & set(record)
    assert (record["tool_version"], record["mutation_class"]) == ("unknown", "unknown")


ARGUMENTS, RESULT = "gen_ai.tool.call.arguments", "gen_ai.tool.call.result"


def _tool_record(tmp_path: Path, sent: dict[str, Any], content: str = "full") -> dict[str, Any]:
    """The written record of a tool span that also sends the attributes *sent*."""
    span = _tool_span()
    span["attributes"].update(sent)
    result = ingest_otlp_json(_export(span), content=content)
    (record,) = _written(write_ingest_capsule(result, tmp_path), "tool-calls.jsonl")
    return record


@pytest.mark.parametrize("as_text", [True, False], ids=["json-text", "mapping"])
def test_a_tool_call_has_the_arguments_and_result_its_span_reports(
    tmp_path: Path, as_text: bool
) -> None:
    arguments, answer = {"query": "q", "limit": 2}, {"hits": ["a"]}
    sent = {
        ARGUMENTS: json.dumps(arguments) if as_text else arguments,
        RESULT: json.dumps(answer) if as_text else answer,
    }
    record = _tool_record(tmp_path, sent)
    assert (record.get("arguments"), record.get("result")) == (arguments, answer)
    assert _errors(record, "tool") == []
    assert "mutates" not in record and "transport" not in record
    # The attributes as sent stay on the record.
    assert {key: record["otlp.unmapped"][key] for key in sent} == sent


@pytest.mark.parametrize("value", ["plain words", "[1, 2]", "3", '{"a": NaN}', ["a"], 7])
def test_a_tool_value_that_is_not_an_object_is_not_made_into_one(
    tmp_path: Path, value: Any
) -> None:
    record = _tool_record(tmp_path, {ARGUMENTS: value, RESULT: value})
    assert "arguments" not in record and "result" not in record


def test_the_default_level_stores_no_tool_argument_or_result(tmp_path: Path) -> None:
    sent = {ARGUMENTS: '{"q": "kept-nowhere"}', RESULT: '{"r": "kept-nowhere"}'}
    record = _tool_record(tmp_path, sent, content="digest")
    assert "arguments" not in record and "result" not in record
    assert "kept-nowhere" not in json.dumps(record)


def test_a_secret_in_a_tool_argument_is_redacted_in_the_record(tmp_path: Path) -> None:
    secret = "AKIA" + "IOSFODNN7EXAMPLE"
    record = _tool_record(tmp_path, {ARGUMENTS: json.dumps({"key": secret})})
    assert "key" in record["arguments"]
    assert secret not in json.dumps(record)


def test_large_arguments_are_not_repeated_into_a_line_readers_would_skip(
    tmp_path: Path,
) -> None:
    large = {"text": "q " * (4 * 1024 * 1024)}
    record = _tool_record(tmp_path, {ARGUMENTS: large})
    assert "arguments" not in record
    assert record["otlp.unmapped"][ARGUMENTS] == large
    assert len(json.dumps(record)) < MAX_JSONL_LINE_BYTES


@pytest.mark.parametrize(
    "name",
    ["vercel-ai-sdk-7.1.18/tool-turn.json", "nemo-relay-1.0.1/otlp-gen_ai.json"],
)
def test_a_real_producers_tool_arguments_reach_the_record(tmp_path: Path, name: str) -> None:
    result = ingest_otlp_json(json.loads((FIXTURES / name).read_text()), content="full")
    records = _written(write_ingest_capsule(result, tmp_path), "tool-calls.jsonl")
    reported = [r for r in records if ARGUMENTS in r.get("otlp.unmapped", {})]
    assert reported
    for record in reported:
        assert record.get("arguments") == json.loads(record["otlp.unmapped"][ARGUMENTS])


def test_the_parent_is_the_capsules_own_ingest_span(tmp_path: Path) -> None:
    result = ingest_otlp_json(_export(_model_span(), _tool_span()))
    capsule = write_ingest_capsule(result, tmp_path)
    (root,) = _written(capsule, "trace.jsonl")
    records = _written(capsule, "model-calls.jsonl") + _written(capsule, "tool-calls.jsonl")
    assert [r["parent_span_id"] for r in records] == [root["span_id"]] * 2
    # The exporter's span ids are still not kept.
    assert "b" * 16 not in "".join(json.dumps(r) for r in records)


def _fixture_exports() -> list[str]:
    return sorted(
        str(path.relative_to(FIXTURES))
        for path in FIXTURES.rglob("*")
        if path.suffix == ".pb"
        or (
            path.suffix == ".json"
            and not path.stem.endswith("-invalid")  # refused whole: no records
            and '"resourceSpans"' in path.read_text(errors="replace")
        )
    )


@pytest.mark.parametrize("name", _fixture_exports())
@pytest.mark.parametrize("content", ["digest", "full"])
def test_fixture_records_have_no_error_but_an_absent_field(
    tmp_path: Path, name: str, content: str
) -> None:
    if name.endswith(".pb"):
        pytest.importorskip("opentelemetry.proto")
        result = ingest_otlp_protobuf((FIXTURES / name).read_bytes(), content=content)
    else:
        result = ingest_otlp_json(json.loads((FIXTURES / name).read_text()), content=content)
    capsule = write_ingest_capsule(result, tmp_path)
    for kind in ("model", "tool"):
        for record in _written(capsule, f"{kind}-calls.jsonl"):
            assert _errors(record, kind) == []


def test_a_generate_content_call_passes_the_full_schema(tmp_path: Path) -> None:
    export = json.loads((FIXTURES / "generate-content" / "export.json").read_text())
    result = ingest_otlp_json(export, content="full")
    (record,) = _written(write_ingest_capsule(result, tmp_path), "model-calls.jsonl")
    assert record["gen_ai.operation.name"] == "generate_content"
    assert _errors(record, "model") == []
    # The v1 target in schemas/ is not in force: it wants a 1.x record version.
    (only,) = _errors(record, "model", CANONICAL_SCHEMAS)
    assert only.startswith("schema_version:")


def test_an_operation_the_enum_does_not_have_is_kept_and_passes_on_an_imported_record(
    tmp_path: Path,
) -> None:
    span = _model_span(**{"gen_ai.operation.name": "general"})
    result = ingest_otlp_json(_export(span), content="full")
    (record,) = _written(write_ingest_capsule(result, tmp_path), "model-calls.jsonl")
    assert record["gen_ai.operation.name"] == "general"
    assert _errors(record, "model") == []
    del record["novafabric.mapping_version"]  # as a captured record would be
    assert any(e.startswith("gen_ai.operation.name:") for e in _errors(record, "model"))


@pytest.mark.parametrize(
    ("sent", "stored"),
    [
        (["tool_call"], ["tool_calls"]),
        (["tool-calls", "content-filter"], ["tool_calls", "content_filter"]),
        (["end_turn", "stop"], ["stop", "stop"]),
    ],
)
def test_a_known_finish_reason_is_stored_in_the_enum_beside_what_was_sent(
    sent: list[str], stored: list[str]
) -> None:
    span = _model_span(**{"gen_ai.response.finish_reasons": sent})
    (record,) = ingest_otlp_json(_export(span)).model_calls
    assert record["gen_ai.response.finish_reasons"] == stored
    assert record["extensions"]["io.novafabric.provider_finish_reasons"] == sent


@pytest.mark.parametrize("content", ["digest", "full"])
def test_an_unknown_finish_reason_is_not_mapped_and_not_dropped(content: str) -> None:
    span = _model_span(**{"gen_ai.response.finish_reasons": ["stop", "banana"]})
    (record,) = ingest_otlp_json(_export(span), content=content).model_calls
    key = "gen_ai.response.finish_reasons"
    assert key not in record and "extensions" not in record
    assert key in {**record.get("otlp.unmapped", {}), **record.get("otlp.content_withheld", {})}


def test_a_mistyped_choice_count_or_tool_attribute_is_not_written_as_the_field() -> None:
    tool = _tool_span()
    tool["attributes"].update({"gen_ai.tool.type": 4, "gen_ai.tool.call.id": ["a"]})
    model = _model_span(**{"gen_ai.request.choice.count": "two"})
    result = ingest_otlp_json(_export(model, tool), content="full")
    (model_call,) = result.model_calls
    (tool_call,) = result.tool_calls
    assert model_call["otlp.unmapped"]["gen_ai.request.choice.count"] == "two"
    assert tool_call["otlp.unmapped"]["gen_ai.tool.type"] == 4
    assert tool_call["otlp.unmapped"]["gen_ai.tool.call.id"] == ["a"]
    assert "gen_ai.tool.type" not in tool_call and "gen_ai.tool.call.id" not in tool_call


_SENT_FIELDS = ["gen_ai.request.messages", "gen_ai.response.choices"]


@pytest.mark.parametrize(
    "sent", ["not json", "[1]", '[{"wrong": 1}]', 4, {"role": "user"}, ["a prompt"]],
    ids=["text", "json-of-numbers", "json-of-another-shape", "number", "object", "list-of-text"],
)
@pytest.mark.parametrize("key", _SENT_FIELDS)
def test_a_message_field_of_another_shape_is_kept_as_sent(
    key: str, sent: Any, tmp_path: Path
) -> None:
    result = ingest_otlp_json(_export(_model_span(**{key: sent})), content="full")
    (record,) = _written(write_ingest_capsule(result, tmp_path), "model-calls.jsonl")
    assert key not in record
    assert record["otlp.unmapped"][key] == sent
    assert _errors(record, "model") == []


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("gen_ai.request.messages", []),
        ("gen_ai.request.messages", [{"role": "user", "content": "q"}]),
        ("gen_ai.response.choices", []),
        (
            "gen_ai.response.choices",
            [{"index": 0, "message": {"role": "assistant", "content": "a"},
              "finish_reason": "stop"}],
        ),
    ],
)
def test_a_message_field_sent_as_json_text_is_the_field_and_is_kept_as_sent(
    key: str, value: list[Any], tmp_path: Path
) -> None:
    sent = json.dumps(value)
    result = ingest_otlp_json(_export(_model_span(**{key: sent})), content="full")
    (record,) = _written(write_ingest_capsule(result, tmp_path), "model-calls.jsonl")
    assert record[key] == value
    assert record["otlp.unmapped"][key] == sent
    assert _errors(record, "model") == []


@pytest.mark.parametrize("key", _SENT_FIELDS)
def test_a_message_field_sent_as_text_is_withheld_at_the_default_level(
    key: str, tmp_path: Path
) -> None:
    result = ingest_otlp_json(_export(_model_span(**{key: '["planted words"]'})))
    capsule = write_ingest_capsule(result, tmp_path)
    (record,) = _written(capsule, "model-calls.jsonl")
    assert key not in record and key in record["otlp.content_withheld"]
    assert "planted words" not in (capsule / "model-calls.jsonl").read_text()
    assert _errors(record, "model") == []


@pytest.mark.parametrize("content", ["digest", "full"])
def test_an_empty_operation_name_is_not_the_field_and_the_record_is_valid(
    content: str, tmp_path: Path
) -> None:
    span = _model_span(**{"gen_ai.operation.name": ""})
    result = ingest_otlp_json(_export(span), content=content)
    (record,) = _written(write_ingest_capsule(result, tmp_path), "model-calls.jsonl")
    assert record["gen_ai.operation.name"] == "chat"
    # As every mistyped value: stored as sent, or withheld with its digest by default.
    held = "otlp.unmapped" if content == "full" else "otlp.content_withheld"
    assert "gen_ai.operation.name" in record[held]
    assert "model_call.gen_ai.operation.name" in result.filled_fields
    assert _errors(record, "model") == []
