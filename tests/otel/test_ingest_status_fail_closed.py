"""OTLP ingest never records ``success`` for a failed or unfinished span."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.otel.genai_ingest import ingest_otlp_json, write_ingest_capsule_finalized

ROOT = "1" * 16


def span(span_id: str, attrs: dict[str, Any], **extra: Any) -> dict[str, Any]:
    out: dict[str, Any] = {
        "name": "s",
        "traceId": "a" * 32,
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


def chat(**extra: Any) -> dict[str, Any]:
    return span("2" * 16, {"gen_ai.request.model": "m"}, **extra)


def tool(**extra: Any) -> dict[str, Any]:
    return span("3" * 16, {"gen_ai.tool.name": "lookup"}, **extra)


def export(*spans: dict[str, Any]) -> dict[str, Any]:
    return {"resourceSpans": [{"scopeSpans": [{"spans": list(spans)}]}]}


def manifest_of(payload: dict[str, Any], tmp_path: Path) -> dict[str, Any]:
    capsule, _ = write_ingest_capsule_finalized(ingest_otlp_json(payload), tmp_path)
    loaded: dict[str, Any] = yaml.safe_load((capsule / "capsule.yaml").read_text())
    return loaded


def test_spans_that_finished_without_an_error_are_success(tmp_path: Path) -> None:
    payload = export(agent(), chat(status={"code": 1}), tool())
    result = ingest_otlp_json(payload)
    assert [r["status"] for r in result.model_calls + result.tool_calls] == ["success"] * 2
    manifest = manifest_of(payload, tmp_path)
    assert manifest["status"] == "success"
    assert "otlp.status_reasons" not in manifest["metadata"]


@pytest.mark.parametrize(
    "failed",
    [
        pytest.param(agent(status={"code": 2}), id="agent-span"),
        pytest.param(span("4" * 16, {"http.method": "GET"}, status={"code": 2}), id="unmapped"),
        pytest.param(
            span("4" * 16, {"gen_ai.future": "x"}, status={"code": "STATUS_CODE_ERROR"}),
            id="unclassified",
        ),
        pytest.param(
            span("4" * 16, {"http.method": "GET", "error.type": "Timeout"}), id="error-type"
        ),
    ],
)
def test_a_failure_on_any_span_keeps_the_run_from_success(
    failed: dict[str, Any], tmp_path: Path
) -> None:
    others = [s for s in (agent(), tool()) if s["spanId"] != failed["spanId"]]
    manifest = manifest_of(export(*others, failed), tmp_path)
    assert manifest["status"] == "partial"
    assert manifest["metadata"]["otlp.status_reasons"] == "span_error"


def test_error_type_alone_marks_the_call_as_error() -> None:
    failed = tool()
    failed["attributes"]["error.type"] = "Timeout"
    (record,) = ingest_otlp_json(export(agent(), failed)).tool_calls
    assert record["status"] == "error"


@pytest.mark.parametrize("end", [None, "0", "soon", "9" * 25])
def test_a_span_without_an_end_time_is_not_success(end: str | None, tmp_path: Path) -> None:
    payload = export(agent(), chat(endTimeUnixNano=end), tool(endTimeUnixNano=end))
    result = ingest_otlp_json(payload)
    (call,) = result.model_calls
    (record,) = result.tool_calls
    assert (call["status"], record["status"]) == ("partial", "error")
    assert call["error"]["type"] == record["error"]["type"] == "OTLPOutcomeUnknown"
    manifest = manifest_of(payload, tmp_path)
    assert manifest["status"] == "partial"
    assert manifest["metadata"]["otlp.status_reasons"] == "span_end_missing"


def test_an_unfinished_agent_span_keeps_the_run_from_success(tmp_path: Path) -> None:
    manifest = manifest_of(export(agent(endTimeUnixNano=None), tool()), tmp_path)
    assert manifest["status"] == "partial"
