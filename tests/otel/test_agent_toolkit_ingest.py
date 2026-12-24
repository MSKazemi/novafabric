"""NeMo Agent Toolkit span shapes that the recorded export does not hold.

The attribute names follow ``nvidia-nat-core`` 1.10.0
(``nat/observability/exporter/span_exporter.py``) and
``nvidia-nat-opentelemetry`` 1.10.0 (``nat/plugins/opentelemetry/span_converter.py``).
The framework shape follows ``nvidia-nat-langchain`` 1.10.0: its callback opens a
``TOOL`` step for the wrapped function, and the function's own ``FUNCTION`` step
nests under it. The recorded export is covered in ``test_nvidia_interop.py``.
"""

from __future__ import annotations

from typing import Any

import pytest

from novafabric.otel.genai_ingest import GenAIIngestResult, ingest_otlp_json

TRACE = "a" * 32
AGENT_FN = "1" * 16
TOOL = "2" * 16
FUNCTION = "3" * 16

ERROR = {"code": 2}


def nat_span(
    span_id: str,
    kind: str,
    name: str,
    *,
    parent: str | None = None,
    function: str = "react_agent",
    **extra: Any,
) -> dict[str, Any]:
    """One span as the toolkit exports it. ``function`` is the function it runs in."""
    openinference = {"TOOL": "TOOL", "LLM": "LLM"}.get(kind, "CHAIN")
    out: dict[str, Any] = {
        "name": name,
        "traceId": TRACE,
        "spanId": span_id,
        "startTimeUnixNano": "1000000000",
        "endTimeUnixNano": "2000000000",
        "attributes": {
            "openinference.span.kind": openinference,
            "nat.span.kind": kind,
            "nat.function.name": function,
            "nat.subspan.name": name,
        },
    }
    if parent:
        out["parentSpanId"] = parent
    out.update(extra)
    return out


def ingest(*spans: dict[str, Any]) -> GenAIIngestResult:
    return ingest_otlp_json({
        "resourceSpans": [{"scopeSpans": [{"scope": {"name": "test"}, "spans": list(spans)}]}]
    })


def tools(result: GenAIIngestResult) -> list[tuple[str, str]]:
    return [(c["tool_name"], c["status"]) for c in result.tool_calls]


def agent_function() -> dict[str, Any]:
    return nat_span(AGENT_FN, "FUNCTION", "<workflow>", function="<workflow>")


def test_a_framework_tool_call_and_its_function_span_are_one_call() -> None:
    result = ingest(
        nat_span(FUNCTION, "FUNCTION", "read_metrics", parent=TOOL, function="read_metrics"),
        nat_span(TOOL, "TOOL", "read_metrics", parent=AGENT_FN),
        agent_function(),
    )
    assert tools(result) == [("read_metrics", "success")]
    assert result.skipped_spans == 1
    assert result.status_reasons == []


def test_a_failed_function_under_a_tool_span_that_reads_ok_stays_visible() -> None:
    result = ingest(
        nat_span(
            FUNCTION, "FUNCTION", "read_metrics",
            parent=TOOL, function="read_metrics", status=ERROR,
        ),
        nat_span(TOOL, "TOOL", "read_metrics", parent=AGENT_FN),
        agent_function(),
    )
    assert sorted(tools(result)) == [("read_metrics", "error"), ("read_metrics", "success")]
    assert result.status_reasons == ["span_error"]


def test_a_different_function_under_a_tool_span_is_its_own_call() -> None:
    result = ingest(
        nat_span(FUNCTION, "FUNCTION", "search_logs", parent=TOOL, function="search_logs"),
        nat_span(TOOL, "TOOL", "read_metrics", parent=AGENT_FN),
        agent_function(),
    )
    assert sorted(name for name, _ in tools(result)) == ["read_metrics", "search_logs"]


def test_the_workflow_function_alone_does_not_name_the_agent() -> None:
    result = ingest(agent_function())
    assert result.tool_calls == []
    assert result.agent is None
    assert result.agent_span_count == 1


@pytest.mark.parametrize("kind", ["TASK", "CUSTOM", None])
def test_other_chain_spans_are_still_agent_spans(kind: str | None) -> None:
    span = nat_span(FUNCTION, "TASK", "plan", function="plan")
    if kind is None:  # a CHAIN span from another OpenInference source
        span["attributes"] = {"openinference.span.kind": "CHAIN"}
    else:
        span["attributes"]["nat.span.kind"] = kind
    result = ingest(span)
    assert result.tool_calls == []
    assert result.agent_span_count == 1
    assert result.agent == {"agent_name": "plan", "provider": None}
