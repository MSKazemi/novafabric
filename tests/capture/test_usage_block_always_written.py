"""Every new model-call record has ``nova.usage``, with the counts that were reported.

A count the provider did not send has no ``gen_ai.usage.*`` field either: capture
writes no filler 0, and a reported 0 stays 0.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import jsonschema
import pytest

import novafabric
from novafabric.capture._content_policy import ContentRetention, RunContentPolicy
from novafabric.capture._content_projection import _project, _skeleton
from novafabric.capture.capsule import CapsuleWriter
from novafabric.capture.hooks._anthropic import AnthropicHook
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


def _counts(record: dict[str, Any]) -> dict[str, int]:
    """The ``gen_ai.usage.*`` counts a record holds, under their short names."""
    prefix = "gen_ai.usage."
    return {k.removeprefix(prefix): v for k, v in record.items() if k.startswith(prefix)}


def _scalars(block: dict[str, int]) -> dict[str, int]:
    return {k: v for k, v in block.items() if k in ("input_tokens", "output_tokens")}


def _schema_errors(record: dict[str, Any]) -> list[str]:
    path = Path(novafabric.__file__).parent / "schemas" / "model-call.schema.json"
    validator = jsonschema.Draft202012Validator(json.loads(path.read_text(encoding="utf-8")))
    return [error.message for error in validator.iter_errors(record)]


def _sdk_record(tmp_path: Path, hook_type: Any, surface: str | None, reply: Any) -> dict[str, Any]:
    """The record an SDK hook writes for a call that returns *reply*."""
    writer = CapsuleWriter(run_id="01KUSAGEBLOCK0000000000001", base_dir=tmp_path)
    writer.open()
    hook = hook_type(writer=writer, parent_span_id="0" * 16)
    if surface is None:
        hook._intercept(lambda **_: reply, model="m", messages=[])
    else:
        hook._intercept_surface(
            surface, lambda **_: reply, "", {"model": "m", "messages": []}
        )
    path = writer.capsule_dir / "model-calls.jsonl"
    return json.loads(path.read_text(encoding="utf-8"))


def test_a_record_starts_with_no_count_reported() -> None:
    record = _started()
    assert record["nova.usage"] == {}
    assert _counts(record) == {}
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
    assert _counts(record) == _scalars(block)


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
    assert _counts(record) == _scalars(block)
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
    record = json.loads(path.read_text(encoding="utf-8"))
    assert record["nova.usage"] == {}
    assert _counts(record) == {}
    assert _schema_errors(record) == []


@pytest.mark.parametrize(
    ("hook_type", "surface", "names"),
    [
        (OpenAIHook, "chat", ("prompt_tokens", "completion_tokens")),
        (OpenAIHook, "responses", ("input_tokens", "output_tokens")),
        (AnthropicHook, None, ("input_tokens", "output_tokens")),
    ],
)
@pytest.mark.parametrize(
    "sent", [None, {}, {"input_tokens": 9}, {"output_tokens": 0}, {"input_tokens": 0, "output_tokens": 0}]
)
def test_an_sdk_reply_holds_only_the_counts_it_reported(
    tmp_path: Path,
    hook_type: Any,
    surface: str | None,
    names: tuple[str, str],
    sent: dict[str, int] | None,
) -> None:
    wire = dict(zip(("input_tokens", "output_tokens"), names, strict=True))
    usage = None if sent is None else SimpleNamespace(**{wire[k]: v for k, v in sent.items()})
    reply = SimpleNamespace(model="m", choices=[], content=[], output=[], usage=usage)

    record = _sdk_record(tmp_path, hook_type, surface, reply)

    assert record["nova.usage"] == (sent or {})
    assert _counts(record) == (sent or {})
    assert _schema_errors(record) == []


@pytest.mark.parametrize("retention", [ContentRetention.MINIMIZED, ContentRetention.FULL])
@pytest.mark.parametrize("block", [None, {}, {"input_tokens": 3}])
def test_the_content_projection_writes_no_filler_count(
    retention: ContentRetention, block: dict[str, int] | None
) -> None:
    record = {**_started(), **{f"gen_ai.usage.{k}": v for k, v in (block or {}).items()}}
    if block is None:
        del record["nova.usage"]  # a plugin record that left the counts and the block out
    else:
        record["nova.usage"] = block
    policy = RunContentPolicy(retention=retention)

    for projected in (_project(record, policy), _skeleton(record, policy)):
        assert _counts(projected) == (block or {})
        assert projected["nova.usage"] == (block or {})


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
