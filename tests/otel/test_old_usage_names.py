"""Token counts under older names, and workflow spans whose counts repeat their children's."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.otel.genai_ingest import (
    GenAIIngestResult,
    ingest_otlp_json,
    write_ingest_capsule,
)

U = "gen_ai.usage."
CHAT = {"gen_ai.operation.name": "chat", "gen_ai.request.model": "m"}
NEW = {f"{U}input_tokens": 5, f"{U}output_tokens": 6}
OLD = {f"{U}prompt_tokens": 7, f"{U}completion_tokens": 8}


def _ingest(*attributes: dict[str, Any], **fields: Any) -> GenAIIngestResult:
    spans = [
        {
            "name": "span", "traceId": "ab" * 16, "spanId": f"{number:016x}",
            "startTimeUnixNano": "1700000000000000000", "endTimeUnixNano": "1700000001000000000",
            "attributes": found, **fields,
        }
        for number, found in enumerate(attributes, 1)
    ]
    payload = {"resourceSpans": [{"scopeSpans": [{"scope": {"name": "test"}, "spans": spans}]}]}
    return ingest_otlp_json(payload, digest_key=b"k" * 32)


@pytest.mark.parametrize(
    ("sent", "usage", "kept"),
    [
        (OLD, {"input_tokens": 7, "output_tokens": 8}, OLD),
        # The current names win, and the other values stay readable.
        (NEW | OLD, {"input_tokens": 5, "output_tokens": 6}, OLD),
        # Each count on its own: a missing one is filled, a zero is a count.
        (
            {f"{U}input_tokens": 0} | OLD, {"input_tokens": 0, "output_tokens": 8}, OLD,
        ),
        # What is not a count is not renamed.
        ({f"{U}prompt_tokens": -1}, {}, {f"{U}prompt_tokens": -1}),
        (
            {**OLD, "llm.usage.total_tokens": 15},
            {"input_tokens": 7, "output_tokens": 8, "total_tokens": 15}, OLD,
        ),
        # A total alone is not split into the two, and a bad one is not a total.
        ({f"{U}total_tokens": 9}, {"total_tokens": 9}, {f"{U}total_tokens": 9}),
        ({f"{U}total_tokens": True}, {}, {f"{U}total_tokens": True}),
    ],
    ids=["old", "both", "one of each", "no count", "total", "only a total", "bad total"],
)
def test_older_names_count_when_the_current_ones_are_absent(
    sent: dict[str, Any], usage: dict[str, int], kept: dict[str, Any]
) -> None:
    [call] = _ingest(CHAT | sent).model_calls
    assert call["nova.usage"] == usage
    assert call["otlp.unmapped"] == kept
    for name in ("input_tokens", "output_tokens"):
        assert call.get(U + name) == usage.get(name)


@pytest.mark.parametrize("operation", ["invoke_workflow", "invoke_runner"])
def test_a_workflow_span_is_counted_and_adds_no_call_and_no_tokens(
    operation: str, tmp_path: Path
) -> None:
    workflow = {
        "gen_ai.operation.name": operation, "gen_ai.workflow.name": "order-flow",
        "gen_ai.request.model": "m", **NEW,
    }
    result = _ingest(workflow, CHAT | NEW)
    capsule = write_ingest_capsule(result, tmp_path)

    [line] = (capsule / "model-calls.jsonl").read_text().splitlines()
    assert json.loads(line)["nova.usage"] == {"input_tokens": 5, "output_tokens": 6}
    metadata = yaml.safe_load((capsule / "capsule.yaml").read_text())["metadata"]
    assert (metadata["otlp.spans_ingested"], metadata["otlp.spans_skipped"]) == ("1", "1")
    assert "otlp.status_reasons" not in metadata
    # The capsule has the count only; the caller can see which keys were left out.
    assert set(workflow) <= set(result.dropped_keys)
    assert b"order-flow" not in b"".join(p.read_bytes() for p in capsule.rglob("*") if p.is_file())


def test_a_failed_workflow_span_still_marks_the_run() -> None:
    result = _ingest({"gen_ai.operation.name": "invoke_workflow"}, status={"code": 2})
    assert (result.genai_spans, result.status_reasons) == (0, ["span_error"])
