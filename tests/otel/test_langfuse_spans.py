"""Langfuse observations that ingest must not guess about, or store as invalid JSON."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from novafabric.otel.genai_ingest import (
    ingest_otlp_json,
    ingest_otlp_protobuf,
    write_ingest_capsule,
)

LF = "langfuse.observation."
SDK_RUN = Path(__file__).parents[1] / "fixtures/otlp/langfuse-sdk-5.3.0/run.pb"
ARGUMENTS, RESULT = "gen_ai.tool.call.arguments", "gen_ai.tool.call.result"
CALL = {f"{LF}type": "generation", f"{LF}model.name": "m"}


@pytest.fixture(autouse=True)
def _default_level(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))


def _export(*observations: dict[str, Any]) -> dict[str, Any]:
    spans = [
        {
            "name": "observation", "traceId": "ab" * 16, "spanId": f"{number:016x}",
            "startTimeUnixNano": "1700000000000000000", "endTimeUnixNano": "1700000001000000000",
            "attributes": attributes,
        }
        for number, attributes in enumerate(observations, 1)
    ]
    return {"resourceSpans": [{"scopeSpans": [{"scope": {"name": "test"}, "spans": spans}]}]}


def _not_json(literal: str) -> None:
    raise AssertionError(f"{literal} is not JSON")


@pytest.mark.parametrize(
    ("number", "kept"),
    [("1e400", "1e400"), ("-1e400", "-1e400"), ("NaN", "NaN"), ("Infinity", "Infinity")],
)
def test_a_count_that_is_no_finite_number_is_stored_as_text(
    number: str, kept: str, tmp_path: Path
) -> None:
    usage = f'{{"input": {number}, "output": 7}}'
    result = ingest_otlp_json(_export({**CALL, f"{LF}usage_details": usage}))
    capsule = write_ingest_capsule(result, tmp_path)

    [line] = (capsule / "model-calls.jsonl").read_text().splitlines()
    record = json.loads(line, parse_constant=_not_json)
    assert record["nova.usage"] == {"output_tokens": 7}
    assert record["otlp.unmapped"] == {"gen_ai.usage.input_tokens": kept}


@pytest.mark.parametrize("kind", ["event", "chain", "agent", "GENERATION", "made-up", 7, None])
def test_an_observation_that_is_no_known_call_is_counted_and_not_guessed(kind: Any) -> None:
    other = {**CALL, f"{LF}type": kind, f"{LF}level": "ERROR"}
    result = ingest_otlp_json(_export(CALL, other))

    assert (len(result.model_calls), len(result.tool_calls), result.skipped_spans) == (1, 0, 1)
    # Its failure is still part of what the export says about the run.
    assert result.model_calls[0]["status"] == "success"
    assert result.status_reasons == ["span_error"]


def test_a_tool_of_the_sdk_keeps_a_digest_of_its_input_and_output(tmp_path: Path) -> None:
    """The same shape and digest as a tool span that has the ``gen_ai.*`` names."""
    result = ingest_otlp_protobuf(SDK_RUN.read_bytes())
    [call] = result.tool_calls
    withheld = call["otlp.content_withheld"]
    assert withheld.keys() == {ARGUMENTS, RESULT}
    assert all(field["digest"]["digest"] for field in withheld.values())
    assert "otlp.unmapped" not in call
    assert {ARGUMENTS, RESULT} <= set(result.withheld_keys)

    native = {
        "gen_ai.tool.name": "lookup",
        ARGUMENTS: '{"q": "CANARY-ARGUMENT"}',
        RESULT: "CANARY-RESULT",
    }
    [other] = ingest_otlp_json(_export(native)).tool_calls
    assert other["otlp.content_withheld"] == withheld

    capsule = write_ingest_capsule(result, tmp_path)
    for path in capsule.rglob("*"):
        assert not path.is_file() or b"CANARY" not in path.read_bytes(), path.name


@pytest.mark.parametrize(
    ("level", "kept"),
    [("standard", False), ("minimal", False), ("forensic", True), ("air_gapped", True)],
)
def test_the_text_of_a_tool_is_kept_only_where_the_level_keeps_content(
    level: str, kept: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    [call] = ingest_otlp_protobuf(SDK_RUN.read_bytes()).tool_calls

    text = {ARGUMENTS: '{"q": "CANARY-ARGUMENT"}', RESULT: "CANARY-RESULT"}
    assert call.get("otlp.unmapped") == (text if kept else None)
    # Digests are recorded beside kept text, too.
    assert call["otlp.content_digests" if kept else "otlp.content_withheld"].keys() == text.keys()


@pytest.mark.parametrize("level", ["standard", "forensic"])
def test_a_key_in_the_input_or_output_of_a_tool_is_masked(
    level: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    key = "sk-lf-" + "0a1b2c3d-1111-2222-3333-444455556666"
    tool = {f"{LF}type": "tool", f"{LF}input": f'{{"k": "{key}"}}', f"{LF}output": key}
    capsule = write_ingest_capsule(ingest_otlp_json(_export(tool)), tmp_path / "out")

    assert (capsule / "tool-calls.jsonl").read_text()
    for path in capsule.rglob("*"):
        assert not path.is_file() or key.encode() not in path.read_bytes(), path.name


def test_a_tool_without_input_or_output_says_nothing_about_them() -> None:
    [call] = ingest_otlp_json(_export({f"{LF}type": "tool"})).tool_calls
    assert "otlp.content_withheld" not in call and "otlp.unmapped" not in call


@pytest.mark.parametrize("names", [(f"{LF}input", f"{LF}output"), (ARGUMENTS, RESULT)])
@pytest.mark.parametrize(
    ("value", "shape"),
    [
        ({"role": "CANARY"}, {"type": "object", "chars": 6}),
        ([{"role": "CANARY"}], {"type": "array", "count": 1, "chars": 6}),
        ({"message": {"role": "CANARY"}}, {"type": "object", "chars": 6}),
        ({"finish_reason": "CANARY"}, {"type": "object", "chars": 6}),
        ({"parts": [{"type": "CANARY"}]}, {"type": "object", "chars": 6}),
        ({"tool_calls": [{"id": "CANARY", "name": "CANARY"}]}, {"type": "object", "chars": 12}),
        ("CANARY", {"type": "string", "chars": 6}),
        (918273, {"type": "number", "chars": 0}),
        (91.8273, {"type": "number", "chars": 0}),
        (True, {"type": "boolean", "chars": 0}),
    ],
)
def test_nothing_of_a_tool_payload_is_kept_as_a_label_or_a_number(
    names: tuple[str, str], value: Any, shape: dict[str, Any], tmp_path: Path
) -> None:
    """A message has labels, such as its role; in a tool payload the same key is data."""
    span = {f"{LF}type": "tool"} if names[0].startswith(LF) else {"gen_ai.tool.name": "t"}
    sent = [(value, shape)]
    if isinstance(value, (dict, list)):
        sent.append((json.dumps(value), {**shape, "encoding": "json"}))
    for number, (payload, expected) in enumerate(sent):
        result = ingest_otlp_json(_export(span | dict.fromkeys(names, payload)))
        [call] = result.tool_calls
        assert "otlp.unmapped" not in call
        withheld = call["otlp.content_withheld"]
        assert withheld.keys() == {ARGUMENTS, RESULT}
        for block in withheld.values():
            assert block.pop("digest")["digest"]
            assert block == expected

        records = write_ingest_capsule(result, tmp_path / str(number)) / "tool-calls.jsonl"
        assert not any(text in records.read_text() for text in ("CANARY", "918273", "91.8273"))


def test_a_number_a_tool_returned_is_kept_with_its_digest_where_content_is_kept() -> None:
    [call] = ingest_otlp_json(
        _export({"gen_ai.tool.name": "t", RESULT: 918273}), content="full"
    ).tool_calls
    assert call["otlp.unmapped"] == {RESULT: 918273}
    assert call["otlp.content_digests"].keys() == {RESULT}


@pytest.mark.parametrize(
    ("span", "stream"),
    [
        ({"gen_ai.tool.name": "t"}, "tool-calls.jsonl"),
        ({"gen_ai.request.model": "m"}, "model-calls.jsonl"),
    ],
)
@pytest.mark.parametrize(
    "key",
    [
        f"{ARGUMENTS}.amount",
        f"{RESULT}.0",
        "gen_ai.tool.arguments",
        "gen_ai.tool.result.amount",
        "gen_ai.completion.0.tool_calls.0.arguments.amount",
        "gen_ai.prompt.1.tool_calls.0.function.arguments.amount",
        "gen_ai.completion.0.function_call.arguments.amount",
        "gen_ai.input.messages.0.parts.0.arguments.amount",
        "gen_ai.output.messages.0.message.tool_calls.0.tool_call.function.arguments.amount",
        "gen_ai.input.messages.0.parts.0.response.amount",
    ],
)
@pytest.mark.parametrize(
    ("value", "shape"),
    [
        (918273, {"type": "number", "chars": 0}),
        (91.8273, {"type": "number", "chars": 0}),
        (True, {"type": "boolean", "chars": 0}),
        ({"role": "CANARY"}, {"type": "object", "chars": 6}),
        ("CANARY", {"type": "string", "chars": 6}),
    ],
)
def test_a_dotted_key_under_a_tool_payload_is_tool_content(
    span: dict[str, Any], stream: str, key: str, value: Any, shape: dict[str, Any], tmp_path: Path
) -> None:
    """A sender that flattens a payload sends ``<key>.<member>``: still the tool's data."""
    result = ingest_otlp_json(_export(span | {key: value}))

    [call] = result.tool_calls + result.model_calls
    assert "otlp.unmapped" not in call
    block = dict(call["otlp.content_withheld"][key])
    assert block.pop("digest")["digest"]
    assert block == shape
    records = (write_ingest_capsule(result, tmp_path) / stream).read_text()
    assert not any(text in records for text in ("CANARY", "918273", "91.8273"))


@pytest.mark.parametrize(
    "key",
    [
        "gen_ai.input.messages.0.content",
        "gen_ai.output.messages.0.parts.0.content",
        "gen_ai.system_instructions.0.content",
        "gen_ai.prompt.0.content",
        "gen_ai.completion.0.content",
        "gen_ai.tool.definitions.0.parameters.properties.a.default",
    ],
)
def test_a_number_in_a_flattened_message_or_definition_is_withheld(key: str) -> None:
    [call] = ingest_otlp_json(_export({"gen_ai.request.model": "m", key: 918273})).model_calls
    assert "otlp.unmapped" not in call
    assert call["otlp.content_withheld"][key]["type"] == "number"


@pytest.mark.parametrize("key", ["gen_ai.usage.cost", "gen_ai.response.time_to_first_chunk"])
def test_a_measurement_beside_the_messages_is_kept(key: str) -> None:
    [call] = ingest_otlp_json(_export({"gen_ai.request.model": "m", key: 7})).model_calls
    assert call["otlp.unmapped"][key] == 7


def test_a_dotted_number_of_a_tool_is_kept_with_its_digest_where_content_is_kept() -> None:
    key = f"{RESULT}.amount"
    [call] = ingest_otlp_json(
        _export({"gen_ai.tool.name": "t", key: 918273}), content="full"
    ).tool_calls
    assert call["otlp.unmapped"] == {key: 918273}
    assert call["otlp.content_digests"].keys() == {key}


def test_a_key_that_only_starts_like_a_tool_payload_follows_the_general_rule() -> None:
    key = f"{ARGUMENTS}_count"
    [call] = ingest_otlp_json(_export({"gen_ai.tool.name": "t", key: 7})).tool_calls
    assert call["otlp.unmapped"] == {key: 7}
