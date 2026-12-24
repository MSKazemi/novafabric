"""One synthetic agent trace, from OTLP export to verified capsule.

``agent-run.expected.json`` is written by hand from the trace's design, not produced
by the importer. Tests named ``test_limit_*`` pin what the import cannot tell.
"""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.otel.genai_ingest import ingest_otlp_json, write_ingest_capsule_finalized

FIXTURES = Path(__file__).parents[1] / "fixtures" / "otlp"
EXPECTED = json.loads((FIXTURES / "agent-run.expected.json").read_text())


def _export() -> dict[str, Any]:
    return json.loads((FIXTURES / "agent-run.json").read_text())


def _spans(export: dict[str, Any]) -> list[dict[str, Any]]:
    return export["resourceSpans"][0]["scopeSpans"][0]["spans"]


def _capsule(export: dict[str, Any], tmp_path: Path) -> tuple[Path, dict[str, Any]]:
    capsule, _ = write_ingest_capsule_finalized(ingest_otlp_json(export), tmp_path / "runs")
    return capsule, yaml.safe_load((capsule / "capsule.yaml").read_text())


def _records(capsule: Path, name: str) -> list[dict[str, Any]]:
    return [json.loads(line) for line in (capsule / name).read_text().splitlines() if line]


def _pick(records: list[dict[str, Any]], wanted: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [{k: r.get(k) for k in w} for r, w in zip(records, wanted, strict=True)]


def test_the_capsule_matches_the_independent_expected_outcome(tmp_path: Path) -> None:
    result = ingest_otlp_json(_export())
    assert (result.spans_seen, result.skipped_spans) == (
        EXPECTED["spans_seen"],
        EXPECTED["skipped_spans"],
    )
    capsule, manifest = _capsule(_export(), tmp_path)
    for kind in ("model_calls", "tool_calls"):
        records = _records(capsule, kind.replace("_", "-") + ".jsonl")
        assert _pick(records, EXPECTED[kind]) == EXPECTED[kind]
    assert manifest["status"] == EXPECTED["manifest_status"]
    assert manifest["metadata"]["otlp.agent_name"] == EXPECTED["agent_name"]
    assert CliRunner().invoke(app, ["validate", str(capsule)]).exit_code == 0


def test_what_the_export_did_not_say_is_absent_not_invented(tmp_path: Path) -> None:
    capsule, manifest = _capsule(_export(), tmp_path)
    for record in _records(capsule, "model-calls.jsonl"):
        assert not {"gen_ai.input.messages", "gen_ai.response.model", "span_id", "trace_id"} & set(
            record
        )
    assert manifest["command"] == []
    assert manifest["metadata"]["capture_level"] == "ingested-otlp"


def test_an_explicit_gen_ai_system_wins_over_the_new_provider_name() -> None:
    export = _export()
    _spans(export)[1]["attributes"].append(
        {"key": "gen_ai.system", "value": {"stringValue": "azure.ai.openai"}}
    )
    first = ingest_otlp_json(export).model_calls[0]
    assert first["gen_ai.system"] == "azure.ai.openai"
    assert first["otlp.unmapped"] == {"gen_ai.provider.name": "openai"}


def test_a_secret_in_an_attribute_is_redacted(tmp_path: Path) -> None:
    secret = "sk-proj-" + "A1b2C3d4" * 6
    export = _export()
    _spans(export)[1]["attributes"].append(
        {"key": "gen_ai.custom.note", "value": {"stringValue": secret}}
    )
    capsule, _ = _capsule(export, tmp_path)
    for path in capsule.rglob("*"):
        if path.is_file():
            assert secret.encode() not in path.read_bytes(), path.name


def test_a_missing_span_that_others_name_as_parent_is_noticed(tmp_path: Path) -> None:
    export = _export()
    del _spans(export)[2]  # the tool call; its child span still names it as parent
    capsule, manifest = _capsule(export, tmp_path)
    assert manifest["tool_call_count"] == 0
    assert manifest["status"] == "partial"  # the only failed step is the one lost
    assert manifest["metadata"]["otlp.status_reasons"] == "parent_span_missing"
    assert CliRunner().invoke(app, ["validate", str(capsule)]).exit_code == 0


def test_the_tokens_of_a_repeated_span_are_counted_once() -> None:
    export = _export()
    _spans(export).append(copy.deepcopy(_spans(export)[1]))
    calls = ingest_otlp_json(export).model_calls
    assert sum(c["gen_ai.usage.input_tokens"] for c in calls) == 11 + 23


def test_limit_calls_keep_the_order_sent(tmp_path: Path) -> None:
    export = _export()
    _spans(export).reverse()
    capsule, manifest = _capsule(export, tmp_path)
    starts = [c["started_at"] for c in _records(capsule, "model-calls.jsonl")]
    assert starts == sorted(starts, reverse=True)
    assert manifest["created_at"] == min(starts)


@pytest.mark.parametrize(
    "value", [{"stringValue": "many"}, {"intValue": "-5"}], ids=["text", "negative"]
)
def test_a_wrong_token_count_is_not_stored(value: dict[str, str], tmp_path: Path) -> None:
    """Ingest keeps only a non-negative integer count; text or a negative value is dropped."""
    export = _export()
    for attribute in _spans(export)[1]["attributes"]:
        if attribute["key"] == "gen_ai.usage.input_tokens":
            attribute["value"] = value
    capsule, _ = _capsule(export, tmp_path)
    assert "gen_ai.usage.input_tokens" not in _records(capsule, "model-calls.jsonl")[0]
    assert CliRunner().invoke(app, ["validate", str(capsule)]).exit_code == 0
