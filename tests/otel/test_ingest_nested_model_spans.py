"""A framework's span and the SDK's span under it report one model call, counted once."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.capture.record_roles import classify_model_calls
from novafabric.otel.genai_ingest import (
    GenAIIngestResult,
    ingest_otlp_json,
    write_ingest_capsule,
)

OUTER, MIDDLE, INNER = "0a" * 8, "0b" * 8, "0c" * 8


def _span(
    span_id: str, parent: str = "", reply: str | None = "chatcmpl-1",
    tokens: int | None = 13, failed: bool = False,
) -> dict[str, Any]:
    attributes: dict[str, Any] = {
        "gen_ai.operation.name": "chat", "gen_ai.system": "openai",
        "gen_ai.request.model": "gpt-4o-mini",
    }
    if reply:
        attributes["gen_ai.response.id"] = reply
    if tokens is not None:
        attributes["gen_ai.usage.input_tokens"] = tokens
    return {
        "name": "chat gpt-4o-mini", "traceId": "ab" * 16, "spanId": span_id,
        "parentSpanId": parent, "startTimeUnixNano": "1700000000000000000",
        "endTimeUnixNano": "1700000001000000000", "status": {"code": 2 if failed else 1},
        "attributes": [
            {"key": key, "value": (
                {"intValue": str(value)} if isinstance(value, int) else {"stringValue": value})}
            for key, value in attributes.items()
        ],
    }


def _ingest(*spans: dict[str, Any]) -> GenAIIngestResult:
    return ingest_otlp_json({"resourceSpans": [{"scopeSpans": [{"spans": list(spans)}]}]})


def _counted_tokens(result: GenAIIngestResult) -> list[int | None]:
    roles = classify_model_calls(result.model_calls)
    return [r.get("gen_ai.usage.input_tokens")
            for r, role in zip(result.model_calls, roles) if role.counts]


@pytest.mark.parametrize("spans", [
    [_span(OUTER), _span(INNER, OUTER)],
    [_span(OUTER), _span(MIDDLE, OUTER), _span(INNER, MIDDLE)],
    [_span(OUTER), _span(INNER, OUTER, tokens=None)],
], ids=["nested", "three-levels", "inner-without-tokens"])
def test_one_call_counts_once_and_every_record_is_kept(spans: list[dict[str, Any]]) -> None:
    result = _ingest(*spans)

    assert len(result.model_calls) == len(spans)
    assert result.model_call_count == 1
    assert _counted_tokens(result) == [13]


@pytest.mark.parametrize("spans", [
    [_span(OUTER), _span(INNER, OUTER, reply="chatcmpl-2")],
    [_span(OUTER, reply=None), _span(INNER, OUTER, reply=None)],
    [_span(OUTER), _span(INNER)],
    [_span(OUTER), _span(INNER, OUTER, tokens=99)],
    [_span(OUTER), _span(INNER, OUTER, failed=True)],
    [_span(OUTER, INNER), _span(INNER, OUTER)],
], ids=["other-reply", "no-reply-id", "not-nested", "tokens-disagree", "one-failed", "loop"])
def test_anything_less_certain_counts_as_two_calls(spans: list[dict[str, Any]]) -> None:
    assert _ingest(*spans).model_call_count == 2


def test_the_capsule_states_the_counted_calls(tmp_path: Path) -> None:
    write_ingest_capsule(_ingest(_span(OUTER), _span(INNER, OUTER)), tmp_path)

    (capsule,) = [d for d in tmp_path.iterdir() if d.is_dir()]
    assert yaml.safe_load((capsule / "capsule.yaml").read_text())["model_call_count"] == 1
