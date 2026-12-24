"""Whether the capsule says which producer versions its mapping was tested with (ADR-0344)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.otel.genai_emitter import MAPPING_VERSION
from novafabric.otel.genai_ingest import (
    MAX_PRODUCERS,
    GenAIIngestResult,
    ingest_otlp_json,
    ingest_otlp_json_by_trace,
    ingest_otlp_protobuf,
    write_ingest_capsule,
)

FIXTURES = Path(__file__).parents[1] / "fixtures" / "otlp"
KEY = b"k" * 32
MASTRA = {"name": "@mastra/otel-exporter", "version": "1.6.5"}


def _block(scope: Any, number: int = 1, **attributes: str) -> dict[str, Any]:
    attributes = {"gen_ai.operation.name": "chat", "gen_ai.request.model": "m", **attributes}
    span = {
        "name": "chat m",
        "traceId": f"{number:032x}",
        "spanId": f"{number:016x}",
        "startTimeUnixNano": "1700000000000000000",
        "endTimeUnixNano": "1700000001000000000",
        "attributes": [
            {"key": k, "value": {"stringValue": v}} for k, v in attributes.items()
        ],
    }
    return {"scope": scope, "spans": [span]}


def _payload(*blocks: dict[str, Any]) -> dict[str, Any]:
    return {"resourceSpans": [{"scopeSpans": list(blocks)}]}


def _ingest(*blocks: dict[str, Any]) -> GenAIIngestResult:
    return ingest_otlp_json(_payload(*blocks), digest_key=KEY)


@pytest.mark.parametrize(
    ("fixture", "producers", "support"),
    [
        ("mastra/workflow-resume.pb", ["@mastra/otel-exporter@1.6.5"], "tested"),
        ("nemoguardrails-0.25.0/iorails-allowed.pb", ["nemo-guardrails@0.25.0"], "tested"),
        ("nemoguardrails-0.25.0/llmrails-allowed.pb", ["nemo_guardrails@0.25.0"], "tested"),
        ("langfuse-sdk-5.3.0/failed.pb", ["langfuse-sdk@5.3.0"], "tested"),
        # Toolkit 1.10.0 reports 1.0.0, so its release cannot be told from the export.
        ("nvidia-nat-1.10.0/workflow.pb", ["nat@1.0.0"], "unidentified"),
    ],
)
def test_real_exports_are_labelled_by_what_they_say(
    fixture: str, producers: list[str], support: str
) -> None:
    pytest.importorskip("opentelemetry.proto.collector.trace.v1.trace_service_pb2")
    result = ingest_otlp_protobuf((FIXTURES / fixture).read_bytes(), digest_key=KEY)
    assert (result.producers, result.producer_support) == (producers, support)


@pytest.mark.parametrize(
    ("scopes", "support"),
    [
        ([MASTRA], "tested"),
        ([{**MASTRA, "version": "1.6.6"}], "untested"),
        ([{"name": "someone.else", "version": "1.0"}], "untested"),
        ([MASTRA, {"name": "someone.else", "version": "1.0"}], "untested"),
        ([{"name": "@mastra/otel-exporter"}], "unidentified"),
        ([{"name": "", "version": "1.6.5"}], "unidentified"),
        ([None], "unidentified"),
        (["not an object"], "unidentified"),
        ([{"name": ["x"], "version": 3}], "unidentified"),
        ([MASTRA, None], "unidentified"),
    ],
)
def test_one_unknown_version_makes_the_whole_mapping_a_guess(
    scopes: list[Any], support: str
) -> None:
    result = _ingest(*[_block(scope, n) for n, scope in enumerate(scopes, 1)])
    assert result.producer_support == support


@pytest.mark.parametrize(
    ("version", "support"), [(MAPPING_VERSION, "tested"), ("999.0.0", "untested")]
)
def test_our_own_emitter_is_known_by_its_mapping_version(version: str, support: str) -> None:
    result = _ingest(_block(None, **{"novafabric.mapping_version": version}))
    assert result.producer_support == support
    assert result.producers == [f"novafabric-mapping@{version}"]


def test_the_capsule_says_that_the_mapping_is_a_guess_and_the_status_stays(
    tmp_path: Path,
) -> None:
    capsule = write_ingest_capsule(_ingest(_block({"name": "a,b", "version": "2"})), tmp_path)
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    assert manifest["status"] == "success"
    assert manifest["metadata"]["otlp.producer_support"] == "untested"
    assert json.loads(manifest["metadata"]["otlp.producers"]) == ["a,b@2"]


def test_the_list_is_bounded_and_holds_no_secret() -> None:
    secret = "sk-proj-" + "A1b2C3d4" * 6
    scopes = [{"name": f"p{n:02}", "version": "1"} for n in range(MAX_PRODUCERS + 4)]
    many = _ingest(*[_block(scope, n) for n, scope in enumerate(scopes, 1)])
    assert len(many.producers) == MAX_PRODUCERS
    assert many.producers[-1] == "and 5 more"
    [name] = _ingest(_block({"name": f"x {secret} " + "y" * 9000, "version": "1"})).producers
    assert secret not in name and len(name) <= 256


def test_each_split_trace_gets_the_label_of_its_own_spans() -> None:
    payload = _payload(_block(MASTRA, 1), _block(None, 2))
    results = ingest_otlp_json_by_trace(payload, digest_key=KEY)
    assert [r.producer_support for r in results] == ["tested", "unidentified"]
