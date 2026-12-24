"""OpenInference ``GUARDRAIL`` spans that did not show a pass are recorded.

The OpenInference semantic conventions (0.1.48,
``openinference/semconv/trace/__init__.py``) define ``GUARDRAIL`` as "An input or
output moderation check" and name no attribute for its verdict, and a span status
of OK is not one. Two producers report a verdict:

* NeMo Agent Toolkit 1.10.0: ``nat.metadata`` holds ``status``, ``ok`` unless the
  guardrails middleware set ``blocked`` or the rail raised
  (``nat/middleware/telemetry.py:trace_middleware``,
  ``nat/plugins/security/middleware/guardrails/nemo_guardrails_middleware.py``).
* NeMo Relay 0.11.3 and 1.0.1: ``nemo_relay.end.output.allowed`` and
  ``.rejected`` (recorded fixtures, ``test_nemo_relay_interop.py``).

``guardrails.pb`` is the toolkit's own export (``generate.py`` beside it).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.otel.genai_ingest import (
    GenAIIngestResult,
    ingest_otlp_json,
    ingest_otlp_protobuf,
    write_ingest_capsule_finalized,
)

FIXTURE = Path(__file__).parents[1] / "fixtures" / "otlp" / "nvidia-nat-1.10.0" / "guardrails.pb"


def attribute(key: str, value: Any) -> dict[str, Any]:
    kind = "boolValue" if isinstance(value, bool) else "stringValue"
    return {"key": key, "value": {kind: value}}


def agent_span() -> dict[str, Any]:
    return {
        "name": "agent",
        "traceId": "a" * 32,
        "spanId": "1" * 16,
        "startTimeUnixNano": "1000000000",
        "endTimeUnixNano": "3000000000",
        "attributes": [attribute("openinference.span.kind", "AGENT")],
    }


def guard_span(attrs: dict[str, Any], **extra: Any) -> dict[str, Any]:
    merged = {"openinference.span.kind": "GUARDRAIL", "input.value": "CANARY-PROMPT", **attrs}
    return {
        "name": "moderation",
        "traceId": "a" * 32,
        "spanId": "2" * 16,
        "parentSpanId": "1" * 16,
        "startTimeUnixNano": "1000000000",
        "endTimeUnixNano": "2000000000",
        "status": {"code": 1},
        "attributes": [attribute(k, v) for k, v in merged.items()],
        **extra,
    }


def toolkit(metadata: str) -> dict[str, Any]:
    return {"nat.span.kind": "GUARDRAIL", "nat.metadata": metadata}


def relay(allowed: Any, rejected: Any) -> dict[str, Any]:
    return {
        "nemo_relay.end.output.allowed": allowed,
        "nemo_relay.end.output.rejected": rejected,
        "nemo_relay.end.output.rejection_reason": "CANARY-REASON",
    }


def ingest(guard: dict[str, Any]) -> GenAIIngestResult:
    spans = [agent_span(), guard]
    return ingest_otlp_json({
        "resourceSpans": [{"scopeSpans": [{"scope": {"name": "test"}, "spans": spans}]}]
    })


def capsule_of(result: GenAIIngestResult, tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    capsule, _ = write_ingest_capsule_finalized(result, tmp_path)
    return capsule, yaml.safe_load((capsule / "capsule.yaml").read_text())


def events_of(capsule: Path) -> list[dict[str, Any]]:
    path = capsule / "guardrail_events.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()]


def toolkit_export(*keep: str) -> bytes:
    """The recorded export, with only the guardrail spans named in *keep*."""
    service = pytest.importorskip("opentelemetry.proto.collector.trace.v1.trace_service_pb2")
    request = service.ExportTraceServiceRequest()
    request.ParseFromString(FIXTURE.read_bytes())
    for resource in request.resource_spans:
        for scope in resource.scope_spans:
            spans = [
                s for s in scope.spans if not s.name.startswith("guardrails.") or s.name in keep
            ]
            del scope.spans[:]
            scope.spans.extend(spans)
    return bytes(request.SerializeToString())


def test_a_toolkit_guardrail_that_blocked_or_raised_is_recorded(tmp_path: Path) -> None:
    pytest.importorskip("opentelemetry.proto.collector.trace.v1.trace_service_pb2")
    result = ingest_otlp_protobuf(FIXTURE.read_bytes())
    capsule, manifest = capsule_of(result, tmp_path)

    assert manifest["status"] == "partial"
    assert manifest["metadata"]["otlp.status_reasons"] == (
        "guardrail_blocked,guardrail_outcome_unknown"
    )
    assert [(e["guardrail_name"], e["outcome"]) for e in events_of(capsule)] == [
        ("guardrails.output", "blocked"),
        ("guardrails.output.stream", "error"),
    ]
    assert "guardrail_events.jsonl" in manifest["evidence_digests"]
    assert result.model_calls == [] and result.tool_calls == []
    # Both steps were reported: neither record claims a missing verdict.
    assert [e["details"] for e in events_of(capsule)] == [None, None]
    # The passing step is still only counted.
    assert result.unclassified_spans == 1
    assert "nat.metadata" in result.dropped_keys
    files = [p for p in capsule.rglob("*") if p.is_file()]
    assert not [p.name for p in files if b"CANARY" in p.read_bytes()]


def test_a_toolkit_guardrail_that_passed_leaves_the_run_a_success(tmp_path: Path) -> None:
    result = ingest_otlp_protobuf(toolkit_export("guardrails.input"))
    capsule, manifest = capsule_of(result, tmp_path)

    assert manifest["status"] == "success"
    assert result.unclassified_spans == 1
    assert not (capsule / "guardrail_events.jsonl").exists()


def test_a_block_with_nothing_else_is_still_written(tmp_path: Path) -> None:
    guard = guard_span(toolkit('{"status": "blocked"}'))
    del guard["parentSpanId"]
    result = ingest_otlp_json({
        "resourceSpans": [{"scopeSpans": [{"scope": {"name": "test"}, "spans": [guard]}]}]
    })

    assert result.genai_spans == 1
    assert capsule_of(result, tmp_path)[1]["status"] == "partial"
    assert result.status_reasons == ["guardrail_blocked"]


@pytest.mark.parametrize(
    ("attrs", "extra", "outcome"),
    [
        pytest.param(toolkit('{"status": "ok"}'), {}, None, id="toolkit-ok"),
        pytest.param(toolkit('{"status": "blocked"}'), {}, "blocked", id="toolkit-blocked"),
        pytest.param(toolkit('{"status": "ValueError"}'), {}, "error", id="toolkit-raised"),
        pytest.param(toolkit('{"status": true}'), {}, "error", id="toolkit-status-not-text"),
        pytest.param(toolkit("{}"), {}, "error", id="toolkit-no-status"),
        pytest.param(toolkit('["ok"]'), {}, "error", id="toolkit-not-an-object"),
        pytest.param(toolkit("{not json"), {}, "error", id="toolkit-not-json"),
        pytest.param(toolkit("[" * 100_000), {}, "error", id="toolkit-too-deep"),
        pytest.param({"nat.span.kind": "GUARDRAIL"}, {}, "error", id="toolkit-no-metadata"),
        pytest.param(
            toolkit('{"status": "ok"}'), {"status": {"code": 2}}, "error", id="toolkit-ok-failed"
        ),
        pytest.param(relay(True, False), {}, None, id="relay-allowed"),
        pytest.param(relay(False, True), {}, "blocked", id="relay-rejected"),
        pytest.param(relay(True, True), {}, "blocked", id="relay-contradiction"),
        pytest.param(relay("true", "false"), {}, "error", id="relay-not-booleans"),
        pytest.param(
            {"nemo_relay.end.output.allowed": True}, {}, "error", id="relay-half-a-verdict"
        ),
        pytest.param(relay(True, False), {"status": {"code": 2}}, "error", id="relay-failed"),
        pytest.param({}, {}, "error", id="no-verdict-ok-status"),
        pytest.param({}, {"status": {"code": 0}}, "error", id="no-verdict-unset-status"),
        pytest.param(
            {"openinference.span.kind": " guardrail "}, {}, "error", id="kind-in-other-case"
        ),
    ],
)
def test_only_a_reported_pass_keeps_the_run_a_success(
    attrs: dict[str, Any], extra: dict[str, Any], outcome: str | None, tmp_path: Path
) -> None:
    result = ingest(guard_span(attrs, **extra))
    capsule, manifest = capsule_of(result, tmp_path)

    assert result.model_calls == []
    if outcome is None:
        assert manifest["status"] == "success"
        assert result.unclassified_spans == 1
        assert not (capsule / "guardrail_events.jsonl").exists()
        return
    assert manifest["status"] == "partial"
    (event,) = events_of(capsule)
    assert (event["guardrail_name"], event["outcome"]) == ("moderation", outcome)
    # Recorded once, not also counted as a span the import did not record.
    assert result.unclassified_spans == 0
    assert result.genai_spans == 2
    files = [p for p in capsule.rglob("*") if p.is_file()]
    assert not [p.name for p in files if b"CANARY" in p.read_bytes()]


def test_a_guardrail_span_that_is_also_a_model_call_keeps_both_records() -> None:
    guard = guard_span({"gen_ai.operation.name": "chat", "gen_ai.request.model": "m"})
    result = ingest(guard)

    assert [c["gen_ai.request.model"] for c in result.model_calls] == ["m"]
    assert [e["outcome"] for e in result.guardrail_events] == ["error"]


UNREPORTED = {"reason": "no_verdict_reported"}


@pytest.mark.parametrize(
    ("attrs", "extra", "outcome", "details"),
    [
        # What the OpenAI Agents and Guardrails AI instrumentations export: a
        # status of OK and no verdict. The check may well have passed.
        pytest.param({}, {}, "error", UNREPORTED, id="no-verdict"),
        pytest.param({}, {"status": {"code": 0}}, "error", UNREPORTED, id="status-unset"),
        pytest.param(toolkit("{}"), {}, "error", UNREPORTED, id="toolkit-no-status"),
        pytest.param(toolkit('{"status": ""}'), {}, "error", UNREPORTED, id="toolkit-empty"),
        pytest.param(relay("true", "false"), {}, "error", UNREPORTED, id="relay-not-booleans"),
        pytest.param({}, {"status": {"code": 2}}, "error", None, id="span-failed"),
        pytest.param(toolkit('{"status": "ValueError"}'), {}, "error", None, id="rail-raised"),
        pytest.param(toolkit('{"status": "blocked"}'), {}, "blocked", None, id="blocked"),
    ],
)
def test_a_missing_verdict_is_named_and_is_never_a_block(
    attrs: dict[str, Any],
    extra: dict[str, Any],
    outcome: str,
    details: dict[str, str] | None,
    tmp_path: Path,
) -> None:
    capsule, manifest = capsule_of(ingest(guard_span(attrs, **extra)), tmp_path)

    (event,) = events_of(capsule)
    assert (event["outcome"], event["details"]) == (outcome, details)
    assert manifest["status"] == "partial"
