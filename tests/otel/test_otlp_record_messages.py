"""Messages a span reports under the current OTel names, as record fields.

``gen_ai.input.messages`` and ``gen_ai.output.messages`` are what current emitters
send; the model-call schema requires ``gen_ai.request.messages`` and
``gen_ai.response.choices``. A record that stores content gets the required fields
too, but only when nothing has to be guessed or dropped to make them.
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
SCHEMA = json.loads(
    (Path(novafabric.__file__).parent / "schemas" / "model-call.schema.json").read_text()
)
REQUEST, RESPONSE = "gen_ai.request.messages", "gen_ai.response.choices"


def _records(source: str | dict[str, Any], tmp_path: Path, content: str) -> list[dict[str, Any]]:
    """The model-call records written for a fixture, or for an export."""
    if isinstance(source, str) and source.endswith(".pb"):
        pytest.importorskip("opentelemetry.proto")
        result = ingest_otlp_protobuf((FIXTURES / source).read_bytes(), content=content)
    else:
        if isinstance(source, str):
            source = json.loads((FIXTURES / source).read_text())
        result = ingest_otlp_json(source, content=content)
    lines = (write_ingest_capsule(result, tmp_path) / "model-calls.jsonl").read_text()
    return [json.loads(line) for line in lines.splitlines()]


def _export(attributes: dict[str, Any]) -> dict[str, Any]:
    span = {
        "traceId": "a" * 32,
        "spanId": "1" * 16,
        "startTimeUnixNano": "1783420800000000000",
        "endTimeUnixNano": "1783420801000000000",
        "attributes": {
            "gen_ai.operation.name": "chat",
            "gen_ai.system": "openai",
            "gen_ai.request.model": "m",
            "gen_ai.response.model": "m",
            "gen_ai.usage.input_tokens": 1,
            "gen_ai.usage.output_tokens": 2,
            **attributes,
        },
    }
    return {"resourceSpans": [{"scopeSpans": [{"spans": [span]}]}]}


def _one(attributes: dict[str, Any], tmp_path: Path, content: str = "full") -> dict[str, Any]:
    (record,) = _records(_export(attributes), tmp_path, content)
    return record


def _text(role: str, *texts: str, **more: Any) -> dict[str, Any]:
    return {"role": role, "parts": [{"type": "text", "content": t} for t in texts], **more}


def _missing(record: dict[str, Any]) -> list[str]:
    validator = jsonschema.Draft202012Validator(SCHEMA)
    return sorted(error.message for error in validator.iter_errors(record))


def test_a_span_with_only_input_and_output_messages_passes_the_full_schema(
    tmp_path: Path,
) -> None:
    sent_in = json.dumps([_text("user", "q")])
    sent_out = [_text("assistant", "a", finish_reason="stop")]
    record = _one(
        {"gen_ai.input.messages": sent_in, "gen_ai.output.messages": sent_out}, tmp_path
    )
    assert _missing(record) == []
    assert record[REQUEST] == [{"role": "user", "content": "q"}]
    assert record[RESPONSE] == [
        {"index": 0, "message": {"role": "assistant", "content": "a"}, "finish_reason": "stop"}
    ]
    # What was sent is kept as sent.
    assert record["gen_ai.input.messages"] == sent_in
    assert record["gen_ai.output.messages"] == sent_out


@pytest.mark.parametrize(
    "name",
    [
        "mastra/workflow-resume.json",
        "mastra/workflow-resume.pb",
        "mlflow/genai-semconv.pb",
        "nemo-relay-0.11.3/otlp-gen_ai.json",
        "nemo-relay-1.0.1/otlp-gen_ai.json",
        "vercel-ai-sdk-7.1.18/tool-turn.json",
        "vercel-ai-sdk-7.1.18/tool-error.json",
    ],
)
def test_a_fixture_that_reports_messages_has_the_message_fields(
    tmp_path: Path, name: str
) -> None:
    records = _records(name, tmp_path, "full")
    reported = [r for r in records if "gen_ai.output.messages" in r]
    assert reported
    for record in reported:
        assert not [m for m in _missing(record) if REQUEST in m or RESPONSE in m]
        assert record[REQUEST] and record[RESPONSE]


def test_a_requested_tool_call_is_on_the_choice(tmp_path: Path) -> None:
    records = _records("mastra/workflow-resume.json", tmp_path, "full")
    (choice,) = next(r[RESPONSE] for r in records if RESPONSE in r)
    assert choice == {
        "index": 0,
        "message": {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": "call_1", "name": "lookupOrder", "arguments": {"order": "CANARY-ARG"}}
            ],
        },
        "finish_reason": "tool_calls",
    }


def test_text_output_that_is_not_a_message_list_makes_no_choice(tmp_path: Path) -> None:
    (record, *_) = _records("langfuse-sdk-5.3.0/run.pb", tmp_path, "full")
    assert record[REQUEST] == [{"role": "user", "content": "CANARY-PROMPT"}]
    assert RESPONSE not in record


@pytest.mark.parametrize(
    "name", ["mastra/workflow-resume.json", "nemo-relay-1.0.1/otlp-gen_ai.json"]
)
def test_the_default_level_stores_no_message_field(tmp_path: Path, name: str) -> None:
    for record in _records(name, tmp_path, "digest"):
        assert REQUEST not in record and RESPONSE not in record
        withheld = record.get("otlp.content_withheld", {})
        assert REQUEST not in withheld and RESPONSE not in withheld
        assert "CANARY" not in json.dumps(record)


def test_tool_results_and_separate_instructions_are_request_messages(tmp_path: Path) -> None:
    result_part = {"type": "tool_call_response", "id": "c1", "response": "42"}
    record = _one(
        {
            "gen_ai.system_instructions": json.dumps([{"type": "text", "content": "rules"}]),
            "gen_ai.input.messages": [
                _text("user", "one", "two"),
                {"role": "tool", "parts": [result_part]},
            ],
        },
        tmp_path,
    )
    assert record[REQUEST] == [
        {"role": "system", "content": "rules"},
        {
            "role": "user",
            "content": [{"type": "text", "text": "one"}, {"type": "text", "text": "two"}],
        },
        {"role": "tool", "content": "42", "tool_call_id": "c1"},
    ]


def test_a_tool_result_that_is_not_text_is_its_json_text(tmp_path: Path) -> None:
    answer = {"status": "shipped", "items": [1, 2.5, None], "note": "é"}
    part = {"type": "tool_call_response", "id": "c1", "response": answer}
    record = _one({"gen_ai.input.messages": [{"role": "tool", "parts": [part]}]}, tmp_path)
    (message,) = record[REQUEST]
    assert json.loads(message["content"]) == answer
    assert "é" in message["content"]


def test_one_export_parses_no_more_than_the_element_budget() -> None:
    # About 100 commas each: the budget of 150 covers one of the two strings.
    export = _export({"gen_ai.input.messages": json.dumps([_text("user", "," * 100)])})
    spans = export["resourceSpans"][0]["scopeSpans"][0]["spans"]
    spans.append({**spans[0], "spanId": "2" * 16})
    result = ingest_otlp_json(export, content="full", max_elements=150)
    assert [REQUEST in record for record in result.model_calls] == [True, False]


def test_messages_the_span_sent_under_the_record_names_are_not_replaced(
    tmp_path: Path,
) -> None:
    sent = [{"role": "user", "content": "as sent"}]
    record = _one(
        {REQUEST: sent, "gen_ai.input.messages": [_text("user", "other")]}, tmp_path
    )
    assert record[REQUEST] == sent


@pytest.mark.parametrize(
    ("own", "span", "stored"),
    [
        ({"finish_reason": "tool_call"}, ["stop"], "tool_calls"),
        ({}, ["length"], "length"),
        ({}, None, None),
    ],
)
def test_the_finish_reason_is_the_reported_one_or_null(
    tmp_path: Path, own: dict[str, str], span: list[str] | None, stored: str | None
) -> None:
    attributes: dict[str, Any] = {
        "gen_ai.output.messages": [_text("assistant", "a", **own)]
    }
    if span:
        attributes["gen_ai.response.finish_reasons"] = span
    assert _one(attributes, tmp_path)[RESPONSE][0]["finish_reason"] == stored


_CALL = {"type": "tool_call", "id": "c", "name": "f", "arguments": {}}


@pytest.mark.parametrize(
    "sent",
    [
        "What is the capital of France?",
        "[",
        "[" * 100_000,
        [],
        {"role": "user", "content": "not a list"},
        [_text("wizard", "q")],
        [{"role": "user"}],
        [{"role": "user", "parts": []}],
        [{"role": "user", "content": {"a": 1}}],
        [_text("user", "q", extra="would be dropped")],
        [{"role": "user", "parts": [{"type": "blob", "content": "AAAA"}]}],
        [{"role": "user", "parts": [{"type": "text", "content": "q", "extra": 1}]}],
        [{"role": "user", "parts": [_CALL]}],
        [{"role": "assistant", "parts": [{**_CALL, "arguments": "[1]"}]}],
        [{"role": "assistant", "parts": [{**_CALL, "arguments": '{"n": NaN}'}]}],
        [{"role": "assistant", "parts": [{**_CALL, "arguments": '{"n": 1e999}'}]}],
        [{"role": "tool", "parts": [{"type": "tool_call_response", "id": "c"}]}],
        [{"role": "tool", "parts": [{"type": "tool_call_response", "response": "no id"}]}],
        [_text("user", "fine"), {"role": "user", "parts": [{"type": "uri", "uri": "u"}]}],
    ],
)
def test_nothing_is_made_from_messages_that_would_not_survive_it(
    tmp_path: Path, sent: Any
) -> None:
    record = _one({"gen_ai.input.messages": sent}, tmp_path)
    assert REQUEST not in record


@pytest.mark.parametrize(
    "sent",
    [
        [_text("user", "not an answer")],
        [_text("assistant", "a", finish_reason="banana")],
        "Paris.",
    ],
)
def test_nothing_is_made_from_output_that_is_not_an_answer(tmp_path: Path, sent: Any) -> None:
    assert RESPONSE not in _one({"gen_ai.output.messages": sent}, tmp_path)


def test_instructions_that_cannot_be_carried_leave_the_request_out(tmp_path: Path) -> None:
    record = _one(
        {
            "gen_ai.system_instructions": [{"type": "blob", "content": "AAAA"}],
            "gen_ai.input.messages": [_text("user", "q")],
        },
        tmp_path,
    )
    assert REQUEST not in record


def test_an_unpaired_surrogate_in_a_message_string_is_written(tmp_path: Path) -> None:
    sent = json.dumps([_text("user", "a\ud800b")])
    record = _one({"gen_ai.input.messages": sent}, tmp_path)
    assert record[REQUEST] == [{"role": "user", "content": "a�b"}]


def test_messages_are_not_repeated_into_a_line_readers_would_skip(tmp_path: Path) -> None:
    large = [_text("user", "q " * (4 * 1024 * 1024))]
    record = _one({"gen_ai.input.messages": large}, tmp_path)
    assert REQUEST not in record
    assert record["gen_ai.input.messages"] == large
    assert len(json.dumps(record)) < MAX_JSONL_LINE_BYTES
