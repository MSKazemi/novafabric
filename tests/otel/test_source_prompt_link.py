"""A Langfuse prompt name and version that an OTLP model span carries.

They are kept on the model-call record as what the sender stated: no asset
record and no lineage edge is made of them, and nothing is looked up.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import jsonschema
import pytest

from novafabric.otel.genai_ingest import ingest_otlp_json, write_ingest_capsule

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
    return {"resourceSpans": [{"scopeSpans": [{"spans": [span]}]}]}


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
