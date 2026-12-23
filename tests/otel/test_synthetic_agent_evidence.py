"""One external agent trace -> sealed capsule -> offline verify, against a hand-written ledger.

``expected.json`` was written from the scenario, not from the ingest's output. The negative
cases damage that one trace the way an exporter or a transport can.
"""

from __future__ import annotations

import copy
import json
import random
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from novafabric.otel.genai_ingest import (
    GenAIIngestResult,
    OTLPIngestError,
    ingest_otlp_json,
    ingest_otlp_protobuf,
    write_ingest_capsule_finalized,
)
from novafabric.serve.app import create_app
from otel.test_ingest_seal_roundtrip import _verify_offline, seal_config  # noqa: F401

FIXTURE = Path(__file__).parents[1] / "fixtures" / "otlp" / "synthetic-agent"
EXPECTED: dict[str, Any] = json.loads((FIXTURE / "expected.json").read_text())
TOKEN = "t"


def trace() -> dict[str, Any]:
    payload: dict[str, Any] = json.loads((FIXTURE / "trace.json").read_text())
    return payload


def spans(payload: dict[str, Any]) -> list[dict[str, Any]]:
    found: list[dict[str, Any]] = payload["resourceSpans"][0]["scopeSpans"][0]["spans"]
    return found


def jsonl(path: Path) -> list[dict[str, Any]]:
    """Strict JSON: ``NaN`` and ``Infinity`` are not JSON."""

    def _reject(literal: str) -> Any:
        raise AssertionError(f"{path.name} holds the non-JSON literal {literal}")

    if not path.exists():
        return []
    return [json.loads(line, parse_constant=_reject) for line in path.read_text().splitlines()]


def ledger(capsule: Path) -> dict[str, Any]:
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    meta = manifest["metadata"]
    return {
        "spans_seen": int(meta["otlp.spans_seen"]),
        "spans_ingested": int(meta["otlp.spans_ingested"]),
        "spans_skipped": int(meta["otlp.spans_skipped"]),
        "agent_name": meta["otlp.agent_name"],
        "run_status": manifest["status"],
        "run_started_at": manifest["created_at"],
        "model_calls": [
            {
                "model": c["gen_ai.request.model"],
                "input_tokens": c["gen_ai.usage.input_tokens"],
                "output_tokens": c["gen_ai.usage.output_tokens"],
                "status": c["status"],
                "duration_ms": c["duration_ms"],
            }
            for c in jsonl(capsule / "model-calls.jsonl")
        ],
        "tool_calls": [
            {
                "tool_name": c["tool_name"],
                "call_id": c["gen_ai.tool.call.id"],
                "status": c["status"],
                "duration_ms": c["duration_ms"],
            }
            for c in jsonl(capsule / "tool-calls.jsonl")
        ],
    }


def write(payload: dict[str, Any], tmp_path: Path) -> tuple[Path, GenAIIngestResult]:
    result = ingest_otlp_json(payload)
    capsule, finalized = write_ingest_capsule_finalized(result, tmp_path / "runs")
    assert finalized.sealed, finalized.unsealed_reason
    return capsule, result


def counts(result: GenAIIngestResult) -> tuple[int, int, int]:
    return result.spans_seen, len(result.model_calls), len(result.tool_calls)


# ── the positive path ────────────────────────────────────────────────────────


def test_the_sealed_capsule_matches_the_ledger_and_verifies_offline(
    tmp_path: Path, seal_config: Path, monkeypatch: pytest.MonkeyPatch  # noqa: F811
) -> None:
    # The hand-written ledger expects the unknown text value carried, so content
    # storage is on here; the default is covered in test_otlp_content_defaults.py.
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    capsule, result = write(trace(), tmp_path)

    actual = ledger(capsule)
    assert actual == {k: EXPECTED[k] for k in actual}
    assert result.unmapped_keys == EXPECTED["unmapped_keys"]
    assert sorted(result.dropped_keys) == sorted(EXPECTED["dropped_keys"])
    stored = "".join(p.read_text(errors="replace") for p in capsule.rglob("*") if p.is_file())
    for text in EXPECTED["not_recorded"]:
        assert text not in stored, text
    code, report = _verify_offline(capsule, tmp_path, monkeypatch)
    assert (code, report["valid"], report["capsule_binding_ok"]) == (0, True, True), report


def test_protobuf_and_json_give_the_same_events() -> None:
    pb = pytest.importorskip("opentelemetry.proto.collector.trace.v1.trace_service_pb2")
    from google.protobuf.json_format import ParseDict

    payload = trace()
    for span in spans(payload):  # protobuf JSON spells ids as base64, OTLP/JSON as hex
        for key in ("traceId", "spanId", "parentSpanId"):
            if key in span:
                span[key] = __import__("base64").b64encode(bytes.fromhex(span[key])).decode()
    wire = ParseDict(payload, pb.ExportTraceServiceRequest()).SerializeToString()

    assert ingest_otlp_protobuf(wire) == ingest_otlp_json(trace())


def test_a_secret_in_an_unknown_attribute_is_not_stored(
    tmp_path: Path, seal_config: Path  # noqa: F811
) -> None:
    key = "sk-ant-api03-" + "A1b2C3d4" * 12
    payload = trace()
    spans(payload)[1]["attributes"].append(
        {"key": "gen_ai.synthetic.debug", "value": {"stringValue": key}}
    )

    capsule, _ = write(payload, tmp_path)

    stored = "".join(p.read_text(errors="replace") for p in capsule.rglob("*") if p.is_file())
    assert key not in stored


# ── damaged exports ──────────────────────────────────────────────────────────


def test_a_missing_span_is_not_filled_in() -> None:
    payload = trace()
    del spans(payload)[2]  # the successful tool call never reached the exporter

    result = ingest_otlp_json(payload)

    assert counts(result) == (5, 2, 1)
    assert [c["tool_name"] for c in result.tool_calls] == ["restart_service"]


def test_a_missing_end_time_is_unavailable_not_invented() -> None:
    payload = trace()
    del spans(payload)[2]["endTimeUnixNano"]

    event = ingest_otlp_json(payload).tool_calls[0]

    assert "finished_at" not in event and "duration_ms" not in event
    # The tool-call enum has no "unknown": the error type says the outcome is not known.
    assert event["status"] == "error"
    assert event["error"]["type"] == "OTLPOutcomeUnknown"


def test_a_duplicated_span_is_counted_twice() -> None:
    """Known limit, documented: span ids are not stored, so nothing is deduplicated."""
    payload = trace()
    spans(payload).append(copy.deepcopy(spans(payload)[2]))

    assert counts(ingest_otlp_json(payload)) == (7, 2, 3)


def test_span_order_does_not_change_what_is_recorded(
    tmp_path: Path, seal_config: Path  # noqa: F811
) -> None:
    payload = trace()
    random.Random(7).shuffle(spans(payload))

    capsule, _ = write(payload, tmp_path)

    actual = ledger(capsule)
    for key, value in actual.items():
        if key.endswith("_calls"):
            assert sorted(value, key=repr) == sorted(EXPECTED[key], key=repr)
        else:
            assert value == EXPECTED[key], key


def attribute(payload: dict[str, Any], index: int, key: str, value: Any) -> dict[str, Any]:
    attrs = spans(payload)[index]["attributes"]
    attrs[:] = [a for a in attrs if a["key"] != key] + [{"key": key, "value": value}]
    return payload


def nested(depth: int) -> dict[str, Any]:
    value: dict[str, Any] = {"stringValue": "x"}
    for _ in range(depth):
        value = {"arrayValue": {"values": [value]}}
    return value


@pytest.mark.parametrize(
    "value",
    [
        {"arrayValue": {"values": []}},
        {"kvlistValue": {"values": []}},
        {"arrayValue": {"values": 5}},
        {"kvlistValue": {"values": 5}},
    ],
    ids=["list-operation", "map-operation", "array-not-a-list", "kvlist-not-a-list"],
)
def test_a_wrongly_shaped_operation_name_does_not_crash(value: dict[str, Any]) -> None:
    result = ingest_otlp_json(attribute(trace(), 1, "gen_ai.operation.name", value))

    assert counts(result) == (6, 2, 2)  # still a model call: it names a request model


def test_a_value_nested_beyond_the_bound_is_rejected() -> None:
    with pytest.raises(OTLPIngestError, match="nested"):
        ingest_otlp_json(attribute(trace(), 1, "gen_ai.synthetic.step", nested(3000)))
    assert ingest_otlp_json(attribute(trace(), 1, "gen_ai.synthetic.step", nested(8)))


@pytest.mark.parametrize("stamp", [float("inf"), float("nan"), "soon", {}, "9" * 25])
def test_an_unusable_timestamp_is_unavailable(stamp: Any) -> None:
    payload = trace()
    spans(payload)[2]["startTimeUnixNano"] = stamp

    event = ingest_otlp_json(payload).tool_calls[0]

    assert "started_at" not in event


@pytest.mark.parametrize("number", [float("nan"), float("inf"), float("-inf")])
def test_non_finite_numbers_stay_valid_json(
    number: float, tmp_path: Path, seal_config: Path  # noqa: F811
) -> None:
    payload = attribute(trace(), 1, "gen_ai.request.temperature", {"doubleValue": number})

    capsule, _ = write(payload, tmp_path)

    # The field is typed as a number, so the stand-in string is not written under its
    # name; by default an unexpected string is described, not stored.
    call = jsonl(capsule / "model-calls.jsonl")[0]
    assert "gen_ai.request.temperature" not in call
    withheld = call["otlp.content_withheld"]["gen_ai.request.temperature"]
    text = {"nan": "NaN", "inf": "Infinity", "-inf": "-Infinity"}[str(number)]
    assert (withheld["type"], withheld["chars"]) == ("string", len(text))


@pytest.mark.parametrize(
    "value",
    [{"stringValue": "lots"}, {"intValue": "-5"}, {"doubleValue": 1.5}, {"boolValue": True}],
    ids=["text", "negative", "fraction", "boolean"],
)
def test_a_token_count_that_is_not_a_count_is_not_reported_as_usage(
    value: dict[str, Any],
) -> None:
    result = ingest_otlp_json(attribute(trace(), 1, "gen_ai.usage.input_tokens", value))

    call = result.model_calls[0]
    assert "gen_ai.usage.input_tokens" not in call
    assert "gen_ai.usage.input_tokens" in call["otlp.unmapped"]  # preserved, not claimed
    assert "gen_ai.usage.input_tokens" in result.unmapped_keys


def test_a_token_count_sent_as_digits_is_a_count() -> None:
    result = ingest_otlp_json(
        attribute(trace(), 1, "gen_ai.usage.input_tokens", {"stringValue": "40"})
    )

    assert result.model_calls[0]["gen_ai.usage.input_tokens"] == 40


@pytest.mark.parametrize(
    "body",
    [
        "[" * 200_000,
        json.dumps({"resourceSpans": [{"scopeSpans": [{"spans": [
            {"attributes": [{"key": "gen_ai.request.model", "value": nested(200)}]}
        ]}]}]}),
    ],
    ids=["deep-json", "deep-value"],
)
def test_the_endpoint_answers_400_and_writes_nothing(body: str, tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    client = TestClient(create_app(token=TOKEN, capsule_dir=runs), raise_server_exceptions=False)

    response = client.post(
        "/api/otlp/v1/traces",
        content=body,
        headers={
            "Authorization": f"Bearer {TOKEN}",
            "Content-Type": "application/json",
            "Host": "127.0.0.1:4321",
        },
    )

    assert response.status_code == 400, response.text
    assert not list(runs.glob("*/capsule.yaml"))


def test_openinference_invocation_parameters_cannot_inject_non_json_numbers() -> None:
    attrs = {
        "openinference.span.kind": "LLM",
        "llm.model_name": "m",
        "llm.invocation_parameters": '{"temperature": NaN, "top_p": 1e400}',
    }
    span = {"attributes": [{"key": k, "value": {"stringValue": v}} for k, v in attrs.items()]}

    result = ingest_otlp_json({"resourceSpans": [{"scopeSpans": [{"spans": [span]}]}]})

    call = result.model_calls[0]
    for key, text in (("gen_ai.request.temperature", "NaN"), ("gen_ai.request.top_p", "1e400")):
        assert key not in call
        assert call["otlp.content_withheld"][key]["chars"] == len(text)
    json.dumps(call, allow_nan=False)  # still valid JSON


def test_the_logs_route_rejects_a_value_nested_beyond_the_bound(tmp_path: Path) -> None:
    from novafabric.otel.logs_ingest import OTLPLogsIngestError, ingest_otlp_logs_body

    record = {"body": nested(200)}
    payload = {"resourceLogs": [{"scopeLogs": [{"logRecords": [record]}]}]}
    with pytest.raises(OTLPLogsIngestError, match="nested"):
        ingest_otlp_logs_body(
            json.dumps(payload).encode(), "application/json", store_dir=tmp_path / "logs"
        )
