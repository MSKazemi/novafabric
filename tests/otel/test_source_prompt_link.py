"""A Langfuse prompt name and version that an OTLP model span carries.

They are kept on the model-call record as what the sender stated: no asset
record and no lineage edge is made of them, and nothing is looked up.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from novafabric.otel.genai_ingest import (
    GenAIIngestResult,
    ingest_otlp_json,
    ingest_otlp_protobuf,
    write_ingest_capsule,
)

NAME, VERSION = "langfuse.observation.prompt.name", "langfuse.observation.prompt.version"
MODEL = {"gen_ai.operation.name": "chat", "gen_ai.request.model": "m", "gen_ai.system": "openai"}
#: Matches the Langfuse key rule and is also a valid prompt name.
KEY = "sk-lf-" + "0a1b2c3d-1111-2222-3333-444455556666"


@pytest.fixture(autouse=True)
def _default_level(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))


def _export(attributes: dict[str, Any]) -> dict[str, Any]:
    span = {
        "name": "call",
        "startTimeUnixNano": "1000000000",
        "endTimeUnixNano": "2000000000",
        "attributes": attributes,
    }
    return {"resourceSpans": [{"scopeSpans": [{"scope": {"name": "test"}, "spans": [span]}]}]}


@pytest.mark.parametrize("prefix", ["langfuse.observation.prompt", "langfuse.prompt"])
def test_the_stated_prompt_is_kept_on_the_model_call(tmp_path: Path, prefix: str) -> None:
    stated = {f"{prefix}.name": "movie-critic", f"{prefix}.version": 3}
    result = ingest_otlp_json(_export({**MODEL, **stated, "langfuse.user.id": "u-1"}))

    assert result.dropped_keys == ["langfuse.user.id"]
    capsule = write_ingest_capsule(result, tmp_path)
    (line,) = (capsule / "model-calls.jsonl").read_text().splitlines()
    record = json.loads(line)
    assert record["otlp.unmapped"] == stated
    schema = json.loads(
        (Path(__file__).parents[2] / "schemas" / "model-call.schema.json").read_text()
    )
    field = schema["properties"]["otlp.unmapped"]
    jsonschema.validate(record["otlp.unmapped"], field)

    # A statement of the sender is not an asset the run was seen to use.
    for name in ("assets.jsonl", "lineage.jsonl"):
        path = capsule / name
        assert not path.exists() or "movie-critic" not in path.read_text()


@pytest.mark.parametrize("value", ["x" * 257, {"text": "You are a critic"}])
def test_a_value_that_is_not_a_short_name_is_withheld(value: Any) -> None:
    (call,) = ingest_otlp_json(_export({**MODEL, NAME: value})).model_calls
    assert "otlp.unmapped" not in call
    assert NAME in call["otlp.content_withheld"]


def test_a_prompt_on_a_tool_span_is_not_kept() -> None:
    result = ingest_otlp_json(_export({"gen_ai.tool.name": "t", NAME: "movie-critic"}))
    assert "otlp.unmapped" not in result.tool_calls[0]
    assert result.dropped_keys == [NAME]


def test_a_key_sent_as_the_prompt_name_is_redacted(tmp_path: Path) -> None:
    result = ingest_otlp_json(_export({**MODEL, NAME: KEY, VERSION: 3}))
    capsule = write_ingest_capsule(result, tmp_path)
    assert "[REDACTED:langfuse-key]" in (capsule / "model-calls.jsonl").read_text()
    for path in capsule.rglob("*"):
        assert not path.is_file() or KEY.encode() not in path.read_bytes(), path.name


# ── what the Langfuse SDK really writes ──────────────────────────────────────

SDK = Path(__file__).parents[1] / "fixtures" / "otlp" / "langfuse-sdk-5.3.0"


def _sdk(name: str) -> GenAIIngestResult:
    pytest.importorskip("opentelemetry.proto.collector.trace.v1.trace_service_pb2")
    return ingest_otlp_protobuf((SDK / name).read_bytes())


def test_the_sdk_fixture_is_unchanged() -> None:
    manifest = json.loads((SDK / "MANIFEST.json").read_text())
    assert sorted(manifest["sha256"]) == sorted(p.name for p in SDK.glob("*.pb"))
    for name, digest in manifest["sha256"].items():
        assert "sha256:" + hashlib.sha256((SDK / name).read_bytes()).hexdigest() == digest


def test_generations_of_the_sdk_are_imported_with_their_prompt(tmp_path: Path) -> None:
    """Linked in the SDK, through its OpenAI wrapper, and on a third party's span."""
    result = _sdk("run.pb")
    assert len(result.model_calls) == 3 and len(result.tool_calls) == 1
    for call in result.model_calls:
        assert call["otlp.unmapped"] == {NAME: "reviews/movie-critic", VERSION: 3}
        assert call["gen_ai.request.model"] == "synthetic-model"
        assert call["gen_ai.usage.input_tokens"] == 12
        assert call["gen_ai.usage.output_tokens"] == 7
        assert call["status"] == "success"
    assert result.tool_calls[0]["tool_name"] == "lookup"
    assert result.skipped_spans == 1  # the span that only groups the calls
    assert result.status_reasons == []
    assert "langfuse-sdk@5.3.0" in result.producers

    capsule = write_ingest_capsule(result, tmp_path)
    for path in capsule.rglob("*"):
        assert not path.is_file() or b"CANARY" not in path.read_bytes(), path.name


def test_a_failed_generation_of_the_sdk_is_a_failed_call() -> None:
    result = _sdk("failed.pb")
    assert [c["status"] for c in result.model_calls] == ["error"]
    assert result.status_reasons == ["span_error"]
    assert result.producer_support == "tested"


def test_a_level_without_a_span_status_is_a_failure_too() -> None:
    attributes = {
        "langfuse.observation.type": "generation",
        "langfuse.observation.model.name": "m",
        "langfuse.observation.level": "ERROR",
    }
    result = ingest_otlp_json(_export(attributes))
    (call,) = result.model_calls
    assert call["status"] == "error"
    assert call["error"]["message"] == "span carries the Langfuse level ERROR"
    assert result.status_reasons == ["span_error"]


@pytest.mark.parametrize("usage", ["{not json", "[1]", '{"input": null}', 7])
def test_usage_that_cannot_be_read_is_not_invented(usage: Any) -> None:
    attributes = {
        "langfuse.observation.type": "generation",
        "langfuse.observation.usage_details": usage,
    }
    (call,) = ingest_otlp_json(_export(attributes)).model_calls
    assert not [key for key in call if key.startswith("gen_ai.usage.")]
