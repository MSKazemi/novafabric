"""MLflow-shaped OTLP traces: no model call is made out of a span that is not one.

The payloads were recorded from MLflow 3.19.0's own OTLP exporter (see the README beside
them). Each holds the same five spans: a chain, a retriever, a chat model call, a tool call
and an untyped step.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from novafabric.otel.genai_ingest import GenAIIngestResult, ingest_otlp_protobuf

FIXTURES = Path(__file__).parents[1] / "fixtures" / "otlp" / "mlflow"


@pytest.fixture(autouse=True)
def default_capture_level(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)


def _ingest(name: str) -> GenAIIngestResult:
    pytest.importorskip("opentelemetry.proto")
    body = (FIXTURES / f"{name}.pb").read_bytes()
    assert b"CANARY-PROMPT" in body, "the recording holds content, so its absence below counts"
    return ingest_otlp_protobuf(body)


def test_the_default_mlflow_export_yields_no_calls() -> None:
    # A model name, token counts and messages are all there, under mlflow.* only.
    result = _ingest("mlflow-default")

    assert result.model_calls == []
    assert result.tool_calls == []
    assert (result.spans_seen, result.skipped_spans) == (5, 5)
    assert result.genai_spans == 0
    assert result.agent is None


def test_the_genai_export_yields_only_the_calls_that_are_in_it() -> None:
    result = _ingest("genai-semconv")

    [call] = result.model_calls
    assert call["gen_ai.request.model"] == "synthetic-model"
    assert call["gen_ai.system"] == "synthetic-provider"
    assert call["gen_ai.usage.input_tokens"] == 12
    assert call["gen_ai.usage.output_tokens"] == 7
    assert [tool["tool_name"] for tool in result.tool_calls] == ["synthetic_tool"]
    # CHAIN, RETRIEVER and UNKNOWN carry gen_ai.operation.name and are still not calls.
    assert (result.skipped_spans, result.unclassified_spans) == (0, 3)
    assert "CANARY" not in json.dumps([result.model_calls, result.tool_calls])
