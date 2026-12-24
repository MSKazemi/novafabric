"""Every new model-call record has ``nova.usage``, with the counts that were reported.

``gen_ai.usage.*`` is required and holds 0 when the provider sent nothing, so on its
own a 0 does not say whether it was measured. The block does.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture._content_policy import ContentRetention, RunContentPolicy
from novafabric.capture._content_projection import _skeleton
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks._bedrock import apply_response as apply_bedrock
from novafabric.capture.hooks._bedrock import fold_converse
from novafabric.capture.hooks._ollama import OllamaAccumulator
from novafabric.capture.hooks._ollama import apply_response as apply_ollama
from novafabric.capture.hooks._openai import OpenAIHook
from novafabric.capture.hooks._otel_genai import extract_request_attributes
from novafabric.cost.pricing_catalog import measured_tokens
from novafabric.cost.usage_types import usage_from_openai_responses
from novafabric.otel.genai_ingest import ingest_otlp_json


def _started() -> dict[str, Any]:
    return extract_request_attributes({"model": "m", "messages": []})


def test_a_record_starts_with_no_count_reported() -> None:
    record = _started()
    assert record["nova.usage"] == {}
    assert measured_tokens(record) == (None, None)


@pytest.mark.parametrize(
    ("final", "block"),
    [
        ({"prompt_eval_count": 4, "eval_count": 2}, {"input_tokens": 4, "output_tokens": 2}),
        ({"prompt_eval_count": 4, "eval_count": 0}, {"input_tokens": 4, "output_tokens": 0}),
        # Ollama leaves the prompt count out when the prompt came from its cache.
        ({"eval_count": 2}, {"output_tokens": 2}),
        ({}, {}),
    ],
)
def test_ollama(final: dict[str, Any], block: dict[str, int]) -> None:
    record = _started()
    acc = OllamaAccumulator("ollama.chat")
    acc.add({"model": "m", "done": True, "message": {"role": "assistant", "content": "x"}, **final})
    apply_ollama(record, acc, streamed=False, chunk_count=1, first_ms=None)
    assert record["nova.usage"] == block
    assert measured_tokens(record) == (block.get("input_tokens"), block.get("output_tokens"))
    assert record["gen_ai.usage.input_tokens"] == block.get("input_tokens", 0)


@pytest.mark.parametrize(
    ("usage", "block"),
    [
        (
            {
                "inputTokens": 5,
                "outputTokens": 2,
                "totalTokens": 10,
                "cacheReadInputTokens": 3,
                "cacheWriteInputTokens": 0,
            },
            {
                "input_tokens": 5,
                "output_tokens": 2,
                "total_tokens": 10,
                "cached_tokens": 3,
                "cache_write_tokens": 0,
            },
        ),
        ({"inputTokens": 5}, {"input_tokens": 5}),
        ({}, {}),
    ],
)
def test_bedrock(usage: dict[str, int], block: dict[str, int]) -> None:
    record = _started()
    body = {
        "output": {"message": {"role": "assistant", "content": [{"text": "x"}]}},
        "stopReason": "end_turn",
        "usage": usage,
    }
    apply_bedrock(record, "bedrock.converse", fold_converse(body))
    assert record["nova.usage"] == block
    assert measured_tokens(record) == (block.get("input_tokens"), block.get("output_tokens"))


@pytest.mark.parametrize("as_object", [False, True])
def test_openai_responses_names(as_object: bool) -> None:
    usage: Any = {
        "input_tokens": 36,
        "output_tokens": 87,
        "total_tokens": 123,
        "input_tokens_details": {"cached_tokens": 12},
        "output_tokens_details": {"reasoning_tokens": 64},
    }
    if as_object:
        usage = type("Usage", (), usage)()
    assert usage_from_openai_responses(usage) == {
        "input_tokens": 36,
        "output_tokens": 87,
        "total_tokens": 123,
        "cached_tokens": 12,
        "reasoning_tokens": 64,
    }
    assert usage_from_openai_responses(None) is None


def test_a_failed_sdk_call(tmp_path: Path) -> None:
    writer = CapsuleWriter(run_id="01KUSAGEBLOCK0000000000000", base_dir=tmp_path)
    writer.open()

    def refuse(**_: Any) -> None:
        raise RuntimeError("refused")

    hook = OpenAIHook(writer=writer, parent_span_id="0" * 16)
    with pytest.raises(RuntimeError):
        hook._intercept(refuse, model="m", messages=[])
    path = writer.capsule_dir / "model-calls.jsonl"
    assert json.loads(path.read_text(encoding="utf-8"))["nova.usage"] == {}


@pytest.mark.parametrize("block", [{}, {"input_tokens": 3}])
def test_a_record_whose_content_could_not_be_projected_keeps_it(block: dict[str, int]) -> None:
    policy = RunContentPolicy(retention=ContentRetention.MINIMIZED)
    assert _skeleton({**_started(), "nova.usage": block}, policy)["nova.usage"] == block


def test_the_fallback_record_keeps_only_the_counts_of_a_usage_block() -> None:
    """The last resort is as strict as the projection: no unknown name, no text."""
    policy = RunContentPolicy(retention=ContentRetention.MINIMIZED)
    block = {
        "input_tokens": 3,
        "output_tokens": "what is my diagnosis",
        "what is my diagnosis": 1,
        "extra": {"prompt_tokens": 2, "what is my diagnosis": 1, "note": "my diagnosis"},
    }

    usage = _skeleton({**_started(), "nova.usage": block}, policy)["nova.usage"]

    assert usage == {"input_tokens": 3, "extra": {"prompt_tokens": 2}}


@pytest.mark.parametrize("sent", [{}, {"input_tokens": 9}, {"input_tokens": 9, "output_tokens": 0}])
def test_an_imported_call(sent: dict[str, int]) -> None:
    attributes = [
        {"key": f"gen_ai.usage.{name}", "value": {"intValue": str(count)}}
        for name, count in sent.items()
    ]
    attributes.append({"key": "gen_ai.operation.name", "value": {"stringValue": "chat"}})
    span = {"traceId": "a" * 32, "spanId": "b" * 16, "name": "chat m", "attributes": attributes}
    export = {"resourceSpans": [{"scopeSpans": [{"spans": [span]}]}]}
    (record,) = ingest_otlp_json(export).model_calls
    assert record["nova.usage"] == sent
    # Imported records leave an unreported count out; no 0 is written for it.
    assert {k for k in record if k.startswith("gen_ai.usage.")} == {
        f"gen_ai.usage.{name}" for name in sent
    }
