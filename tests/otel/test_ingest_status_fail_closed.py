"""OTLP ingest never records ``success`` for a failed or unknown outcome.

The run status is ``success`` only when nothing in the export failed and nothing
in it shows that an outcome is unknown. Otherwise it is ``partial`` and
``metadata.otlp.status_reasons`` names fixed reason codes (never content).
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.otel.genai_ingest import ingest_otlp_json, write_ingest_capsule_finalized

TRACE = "a" * 32
ROOT = "1" * 16
CHAT = "2" * 16
TOOL = "3" * 16
OTHER = "4" * 16


def span(span_id: str, attrs: dict[str, Any], **extra: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "name": "s",
        "traceId": TRACE,
        "spanId": span_id,
        "parentSpanId": ROOT,
        "startTimeUnixNano": "1000000000",
        "endTimeUnixNano": "2000000000",
        "attributes": attrs,
    }
    out.update(extra)
    if span_id == ROOT:
        out.pop("parentSpanId")
    return out


def agent(**extra: Any) -> dict[str, Any]:
    return span(ROOT, {"gen_ai.operation.name": "invoke_agent"}, **extra)


def chat(*requested: dict[str, Any], **extra: Any) -> dict[str, Any]:
    attrs: dict[str, Any] = {"gen_ai.request.model": "m"}
    if requested:
        parts = [{"type": "tool_call", **call} for call in requested]
        attrs["gen_ai.output.messages"] = json.dumps([{"role": "assistant", "parts": parts}])
    return span(CHAT, attrs, **extra)


def tool(span_id: str = TOOL, call_id: str | None = "c1", **extra: Any) -> dict[str, Any]:
    attrs: dict[str, Any] = {"gen_ai.tool.name": "lookup"}
    if call_id is not None:
        attrs["gen_ai.tool.call.id"] = call_id
    return span(span_id, attrs, **extra)


def export(*spans: dict[str, Any]) -> dict[str, Any]:
    scope = {"name": "test-agent", "version": "1"}
    return {"resourceSpans": [{"scopeSpans": [{"scope": scope, "spans": list(spans)}]}]}


def clean() -> list[dict[str, Any]]:
    return [agent(), chat({"id": "c1", "name": "lookup"}), tool()]


def manifest_of(payload: dict[str, Any], tmp_path: Path) -> dict[str, Any]:
    capsule, _ = write_ingest_capsule_finalized(ingest_otlp_json(payload), tmp_path)
    loaded: dict[str, Any] = yaml.safe_load((capsule / "capsule.yaml").read_text())
    return loaded


def reasons(manifest: dict[str, Any]) -> list[str]:
    return str(manifest["metadata"].get("otlp.status_reasons", "")).split(",")


def test_a_clean_export_is_success_and_names_no_reason(tmp_path: Path) -> None:
    manifest = manifest_of(export(*clean()), tmp_path)
    assert manifest["status"] == "success"
    assert "otlp.status_reasons" not in manifest["metadata"]


@pytest.mark.parametrize(
    "failed",
    [
        pytest.param(agent(status={"code": 2}), id="agent-span"),
        pytest.param(span(OTHER, {"http.method": "GET"}, status={"code": 2}), id="unmapped"),
        pytest.param(
            span(OTHER, {"gen_ai.future": "x"}, status={"code": "STATUS_CODE_ERROR"}),
            id="unclassified",
        ),
        pytest.param(
            span(OTHER, {"http.method": "GET", "error.type": "Timeout"}), id="error-type"
        ),
    ],
)
def test_a_failure_on_any_span_keeps_the_run_from_success(
    failed: dict[str, Any], tmp_path: Path
) -> None:
    spans = [s for s in clean() if s["spanId"] != failed["spanId"]] + [failed]
    manifest = manifest_of(export(*spans), tmp_path)
    assert manifest["status"] == "partial"
    assert "span_error" in reasons(manifest)


def test_error_type_alone_marks_the_call_as_error() -> None:
    failed = tool()
    failed["attributes"]["error.type"] = "Timeout"
    (record,) = ingest_otlp_json(export(agent(), failed)).tool_calls
    assert record["status"] == "error"


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"endTimeUnixNano": None}, "span_end_missing"),
        ({"endTimeUnixNano": "0"}, "span_end_missing"),
        ({"endTimeUnixNano": "soon"}, "span_end_invalid"),
        ({"endTimeUnixNano": "9" * 25}, "span_end_invalid"),
        ({"endTimeUnixNano": "1"}, "span_end_before_start"),
        ({"status": {"code": 7}}, "span_status_unrecognised"),
        ({"status": {"code": "STATUS_CODE_LATER"}}, "span_status_unrecognised"),
        ({"status": "failed"}, "span_status_unrecognised"),
    ],
)
def test_an_unknown_outcome_is_not_success(
    change: dict[str, Any], reason: str, tmp_path: Path
) -> None:
    spans = [agent(), {**chat(), **change}, {**tool(), **change}]
    result = ingest_otlp_json(export(*spans))
    (call,) = result.model_calls
    (record,) = result.tool_calls
    assert call["status"] == "partial"
    assert record["status"] == "error"
    assert call["error"]["type"] == record["error"]["type"] == "OTLPOutcomeUnknown"
    manifest = manifest_of(export(*spans), tmp_path)
    assert manifest["status"] == "partial"
    assert reason in reasons(manifest)


@pytest.mark.parametrize("code", [0, 1, "STATUS_CODE_UNSET", "STATUS_CODE_OK"])
def test_the_defined_non_error_status_codes_are_success(code: Any) -> None:
    (record,) = ingest_otlp_json(export(tool(status={"code": code}))).tool_calls
    assert record["status"] == "success"


def test_limit_a_dropped_span_that_nothing_points_at_is_not_noticed(tmp_path: Path) -> None:
    manifest = manifest_of(export(agent(), chat()), tmp_path)  # a tool span never arrived
    assert manifest["status"] == "success"


def test_a_missing_parent_span_is_not_success(tmp_path: Path) -> None:
    manifest = manifest_of(export(*clean()[1:]), tmp_path)
    assert manifest["status"] == "partial"
    assert reasons(manifest) == ["parent_span_missing"]


def test_a_remote_parent_is_expected_to_be_absent(tmp_path: Path) -> None:
    root = span(OTHER, {"gen_ai.request.model": "m"}, parentSpanId="9" * 16, flags=0x301)
    assert manifest_of(export(root), tmp_path)["status"] == "success"


@pytest.mark.parametrize(
    "spans",
    [
        pytest.param([agent(), chat({"id": "c1", "name": "lookup"})], id="no-tool-span"),
        pytest.param(
            [agent(), chat({"id": "c1", "name": "lookup"}), tool(call_id="c2")],
            id="other-call-id",
        ),
        pytest.param(
            [agent(), chat({"name": "lookup"}, {"name": "lookup"}), tool(call_id=None)],
            id="no-ids-too-few",
        ),
        pytest.param([agent(), chat({}), tool()], id="nameless-request"),
    ],
)
def test_a_requested_tool_call_without_an_outcome_is_not_success(
    spans: list[dict[str, Any]], tmp_path: Path
) -> None:
    manifest = manifest_of(export(*spans), tmp_path)
    assert manifest["status"] == "partial"
    assert reasons(manifest) == ["tool_outcome_missing"]


def test_a_request_without_an_id_is_matched_by_tool_name(tmp_path: Path) -> None:
    spans = [agent(), chat({"name": "lookup"}), tool(call_id=None)]
    assert manifest_of(export(*spans), tmp_path)["status"] == "success"


@pytest.mark.parametrize(
    "attrs",
    [
        pytest.param(
            {"gen_ai.response.choices": [{"message": {"tool_calls": [{"id": "c9"}]}}]},
            id="choices",
        ),
        pytest.param(
            {
                "openinference.span.kind": "LLM",
                "llm.output_messages.0.message.tool_calls.0.tool_call.id": "c9",
            },
            id="openinference-flattened",
        ),
    ],
)
def test_requested_tool_calls_are_read_in_other_shapes(
    attrs: dict[str, Any], tmp_path: Path
) -> None:
    attrs = {"gen_ai.request.model": "m", **attrs}
    manifest = manifest_of(export(agent(), span(CHAT, attrs)), tmp_path)
    assert reasons(manifest) == ["tool_outcome_missing"]


def at(start: int, end: int) -> dict[str, str]:
    """Span times, in seconds."""
    return {
        "startTimeUnixNano": str(start * 1_000_000_000),
        "endTimeUnixNano": str(end * 1_000_000_000),
    }


ASK = {"id": "c1", "name": "lookup"}


def test_a_tool_span_that_ended_before_a_request_began_does_not_answer_it(tmp_path: Path) -> None:
    again = {**chat(ASK, **at(5, 6)), "spanId": OTHER}
    spans = [agent(**at(1, 7)), chat(ASK, **at(1, 2)), tool(**at(3, 4)), again]
    manifest = manifest_of(export(*spans), tmp_path)
    assert manifest["status"] == "partial"
    assert reasons(manifest) == ["tool_outcome_missing"]


@pytest.mark.parametrize(
    "spans",
    [
        pytest.param(
            [
                chat(ASK, **at(1, 2)),
                tool(**at(3, 4)),
                {**chat(ASK, **at(5, 6)), "spanId": OTHER},
                tool("5" * 16, **at(7, 8)),
            ],
            id="each-turn-has-its-tool-span",
        ),
        pytest.param(
            [chat(ASK, **at(1, 4)), {**chat(ASK, **at(2, 3)), "spanId": OTHER}, tool(**at(5, 6))],
            id="two-instrumentations-of-one-model-call",
        ),
        pytest.param(
            [chat(ASK, **at(4, 5)), tool(**at(3, 4))], id="ends-as-the-request-begins"
        ),
    ],
)
def test_a_tool_span_that_can_be_the_outcome_answers(
    spans: list[dict[str, Any]], tmp_path: Path
) -> None:
    manifest = manifest_of(export(agent(**at(1, 9)), *spans), tmp_path)
    assert manifest["status"] == "success"


@pytest.mark.parametrize(
    "asked, ran",
    [
        pytest.param({"startTimeUnixNano": "0"}, at(1, 2), id="request-has-no-start"),
        pytest.param(at(5, 6), {"endTimeUnixNano": "0"}, id="tool-has-no-end"),
    ],
)
def test_a_missing_time_does_not_claim_the_outcome_is_missing(
    asked: dict[str, str], ran: dict[str, str], tmp_path: Path
) -> None:
    spans = [agent(), chat(ASK, **asked), tool(**ran)]
    assert "tool_outcome_missing" not in reasons(manifest_of(export(*spans), tmp_path))


def test_an_exact_repeat_of_a_span_does_not_change_the_outcome(tmp_path: Path) -> None:
    manifest = manifest_of(export(*clean(), tool()), tmp_path)
    assert manifest["status"] == "success"
    assert manifest["tool_call_count"] == 1
    assert manifest["metadata"]["otlp.spans_repeated"] == "1"


def test_a_span_id_reused_for_another_span_is_not_success(tmp_path: Path) -> None:
    manifest = manifest_of(export(*clean(), {**tool(), "name": "another"}), tmp_path)
    assert manifest["status"] == "partial"
    assert reasons(manifest) == ["duplicate_span_id"]
    assert manifest["tool_call_count"] == 2  # both kept; nothing is overwritten


def test_two_traces_with_the_same_call_id_are_not_one_clean_run(tmp_path: Path) -> None:
    other = [copy.deepcopy(s) for s in clean()]
    for item in other:
        item["traceId"] = "b" * 32
    payload = export(*clean())
    payload["resourceSpans"] += export(*other)["resourceSpans"]
    manifest = manifest_of(payload, tmp_path)
    assert manifest["status"] == "partial"
    assert reasons(manifest) == ["multiple_traces"]
    assert manifest["tool_call_count"] == 2


@pytest.mark.parametrize("key", ["gen_ai.conversation.id", "session.id"])
def test_two_sessions_are_not_one_clean_run(key: str, tmp_path: Path) -> None:
    spans = clean()
    spans[1]["attributes"][key] = "one"
    spans[2]["attributes"][key] = "two"
    manifest = manifest_of(export(*spans), tmp_path)
    assert reasons(manifest) == ["multiple_sessions"]


def test_reasons_and_root_span_hold_no_content(tmp_path: Path) -> None:
    spans = [agent(), chat({"id": "CANARY-ID", "name": "CANARY-TOOL"})]
    capsule, _ = write_ingest_capsule_finalized(ingest_otlp_json(export(*spans)), tmp_path)
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    assert manifest["metadata"]["otlp.status_reasons"] == "tool_outcome_missing"
    root = json.loads((capsule / "trace.jsonl").read_text())
    assert root["status"] == "error"


def test_a_guardrail_span_is_not_recorded_as_a_model_call() -> None:
    guard = span(
        OTHER,
        {"openinference.span.kind": "GUARDRAIL", "input.value": "x", "llm.model_name": "g"},
    )
    result = ingest_otlp_json(export(agent(), guard))
    assert result.model_calls == []
    # It reports no verdict, so it is recorded as one whose outcome is unknown.
    assert [e["outcome"] for e in result.guardrail_events] == ["error"]
    assert result.status_reasons == ["guardrail_outcome_unknown"]


@pytest.mark.parametrize(
    "code",
    [pytest.param(True, id="bool"), pytest.param(False, id="false"),
     pytest.param(2.0, id="float"), pytest.param(None, id="null")],
)
def test_a_status_code_of_the_wrong_type_is_unknown(code: Any, tmp_path: Path) -> None:
    """``True == 1`` and ``2.0 == 2`` in Python: neither is a defined code."""
    payload = export(agent(), chat(status={"code": code}))
    (call,) = ingest_otlp_json(payload).model_calls
    assert call["status"] == "partial"
    assert call["error"]["type"] == "OTLPOutcomeUnknown"
    manifest = manifest_of(payload, tmp_path)
    assert manifest["status"] == "partial"
    assert reasons(manifest) == ["span_status_unrecognised"]


@pytest.mark.parametrize(("level", "stored"), [(None, False), ("forensic", True)])
def test_a_status_message_reaches_the_capsule_files_only_when_content_is_stored(
    level: str | None, stored: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    if level is None:
        monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    else:
        monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    failed = tool(status={"code": 2, "message": "CANARY-STATUS-MESSAGE"})
    result = ingest_otlp_json(export(agent(), failed))
    capsule, _ = write_ingest_capsule_finalized(result, tmp_path)

    files = [p for p in capsule.rglob("*") if p.is_file()]
    assert files
    found = any(b"CANARY-STATUS-MESSAGE" in p.read_bytes() for p in files)
    assert found is stored


def test_a_tool_that_timed_out_is_not_success(tmp_path: Path) -> None:
    late = tool(status={"code": 2, "message": "deadline exceeded"})
    late["attributes"]["error.type"] = "TimeoutError"
    payload = export(agent(), chat({"id": "c1", "name": "lookup"}), late)
    assert [r["status"] for r in ingest_otlp_json(payload).tool_calls] == ["error"]
    assert reasons(manifest_of(payload, tmp_path)) == ["span_error"]


# ── a source nobody names ────────────────────────────────────────────────────


def without_source(payload: dict[str, Any]) -> dict[str, Any]:
    """*payload* with nothing left that says who sent it."""
    bare = copy.deepcopy(payload)
    for block in bare["resourceSpans"]:
        for holder in (block, *block["scopeSpans"]):
            holder.pop("resource", None)
            holder.pop("scope", None)
    return bare


def test_an_export_that_names_no_source_says_so_and_is_not_success(tmp_path: Path) -> None:
    manifest = manifest_of(without_source(export(*clean())), tmp_path)
    assert manifest["status"] == "partial"
    assert reasons(manifest) == ["source_missing"]
    assert json.loads(manifest["metadata"]["otlp.producers"]) == []
    assert manifest["metadata"]["otlp.producer_support"] == "unidentified"


@pytest.mark.parametrize(
    "resource",
    [
        None,
        "text",
        {"attributes": "text"},
        {"attributes": [{"key": "service.name", "value": {"stringValue": " "}}]},
        {"attributes": [{"key": "service.name", "value": {"intValue": "7"}}]},
        {"attributes": [{"key": "host.name", "value": {"stringValue": "h"}}]},
    ],
)
def test_a_resource_that_names_no_service_is_no_source(resource: Any, tmp_path: Path) -> None:
    payload = without_source(export(*clean()))
    payload["resourceSpans"][0]["resource"] = resource
    assert reasons(manifest_of(payload, tmp_path)) == ["source_missing"]


def test_a_service_name_or_a_scope_name_is_a_source(tmp_path: Path) -> None:
    service = {"key": "service.name", "value": {"stringValue": "my-agent"}}
    by_service = without_source(export(*clean()))
    by_service["resourceSpans"][0]["resource"] = {"attributes": [service]}
    assert manifest_of(by_service, tmp_path / "a")["status"] == "success"

    by_scope = without_source(export(*clean()))
    by_scope["resourceSpans"][0]["scopeSpans"][0]["scope"] = {"name": "opentelemetry"}
    assert manifest_of(by_scope, tmp_path / "b")["status"] == "success"


def test_one_span_without_a_source_is_enough(tmp_path: Path) -> None:
    payload = export(agent(), chat({"id": "c1", "name": "lookup"}))
    payload["resourceSpans"] += without_source(export(tool()))["resourceSpans"]
    assert reasons(manifest_of(payload, tmp_path)) == ["source_missing"]
