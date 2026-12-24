"""Export then import never turns a partial or failed outcome into ``success``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.otel.genai_emitter import emit_spans
from novafabric.otel.genai_ingest import (
    GenAIIngestResult,
    ingest_otlp_json,
    write_ingest_capsule_finalized,
)

TIMES = {"started_at": "2026-07-07T10:40:00Z", "finished_at": "2026-07-07T10:40:01Z"}


def _capsule(
    root: Path, *, model: str = "success", tool: str = "success", run: str = "success"
) -> Path:
    root.mkdir()
    manifest = {
        "run_id": "01ROUNDTRIP000000000000000",
        "status": run,
        "created_at": TIMES["started_at"],
        "finished_at": TIMES["finished_at"],
    }
    (root / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    records = {
        "model-calls.jsonl": {"gen_ai.request.model": "m", "status": model, **TIMES},
        "tool-calls.jsonl": {"tool_name": "write", "status": tool, **TIMES},
    }
    for name, record in records.items():
        (root / name).write_text(json.dumps(record) + "\n")
    return root


def _round_trip(capsule: Path, out: Path) -> tuple[GenAIIngestResult, Path, dict[str, Any]]:
    result = ingest_otlp_json(
        {"resourceSpans": [{"scopeSpans": [{"spans": emit_spans(capsule)}]}]}
    )
    imported, _ = write_ingest_capsule_finalized(result, out)
    return result, imported, yaml.safe_load((imported / "capsule.yaml").read_text())


@pytest.mark.parametrize("outcome", ["error", "timeout", "denied", "partial"])
def test_a_model_call_is_never_upgraded(outcome: str, tmp_path: Path) -> None:
    result, imported, manifest = _round_trip(
        _capsule(tmp_path / "native", model=outcome), tmp_path / "one"
    )
    assert result.model_calls[0]["status"] == ("partial" if outcome == "partial" else "error")
    assert result.tool_calls[0]["status"] == "success"
    assert manifest["status"] == "partial"

    again, _, second = _round_trip(imported, tmp_path / "two")
    assert again.model_calls[0]["status"] != "success"
    assert second["status"] == "partial"


@pytest.mark.parametrize("outcome", ["error", "timeout", "denied"])
def test_a_tool_call_is_never_upgraded(outcome: str, tmp_path: Path) -> None:
    result, imported, manifest = _round_trip(
        _capsule(tmp_path / "native", tool=outcome), tmp_path / "one"
    )
    assert result.tool_calls[0]["status"] == "error"
    assert manifest["status"] == "partial"
    assert _round_trip(imported, tmp_path / "two")[2]["status"] == "partial"


@pytest.mark.parametrize("outcome", ["partial", "failure", "aborted"])
def test_a_run_is_never_upgraded_even_when_every_call_succeeded(
    outcome: str, tmp_path: Path
) -> None:
    result, imported, manifest = _round_trip(
        _capsule(tmp_path / "native", run=outcome), tmp_path / "one"
    )
    assert [c["status"] for c in result.model_calls + result.tool_calls] == ["success"] * 2
    assert manifest["status"] == "partial"
    assert _round_trip(imported, tmp_path / "two")[2]["status"] == "partial"


def test_a_successful_run_stays_successful(tmp_path: Path) -> None:
    result, _, manifest = _round_trip(_capsule(tmp_path / "native"), tmp_path / "one")
    assert [c["status"] for c in result.model_calls + result.tool_calls] == ["success"] * 2
    assert manifest["status"] == "success"
    assert result.unmapped_keys == result.withheld_keys == []


@pytest.mark.parametrize(
    ("value", "reason"), [("partial", "span_partial"), ("later", "span_status_unrecognised")]
)
def test_the_outcome_attribute_only_lowers_a_status(value: str, reason: str) -> None:
    span = {
        "startTimeUnixNano": "1",
        "endTimeUnixNano": "2",
        "attributes": {"gen_ai.request.model": "m", "novafabric.outcome": value},
    }
    result = ingest_otlp_json({
        "resourceSpans": [{"scopeSpans": [{"scope": {"name": "test"}, "spans": [span]}]}]
    })
    assert result.model_calls[0]["status"] == "partial"
    assert result.status_reasons == [reason]

    span["attributes"]["novafabric.outcome"] = "success"
    span["status"] = {"code": 2}
    result = ingest_otlp_json({
        "resourceSpans": [{"scopeSpans": [{"scope": {"name": "test"}, "spans": [span]}]}]
    })
    assert result.model_calls[0]["status"] == "error"


def test_no_span_of_a_successful_run_carries_the_outcome_attribute(tmp_path: Path) -> None:
    spans = emit_spans(_capsule(tmp_path / "native"))
    assert len(spans) == 3  # the run, the model call and the tool call
    assert [s for s in spans if "novafabric.outcome" in s["attributes"]] == []


def test_a_partial_span_carries_exactly_these_attributes(tmp_path: Path) -> None:
    spans = emit_spans(_capsule(tmp_path / "native", model="partial", run="partial"))
    root, model, tool = spans

    common = {"novafabric.outcome", "novafabric.semconv_maturity", "novafabric.mapping_version"}
    assert set(root["attributes"]) == common | {
        "gen_ai.system",
        "gen_ai.operation.name",
        "gen_ai.agent.id",
        "gen_ai.agent.name",
    }
    assert set(model["attributes"]) == common | {
        "gen_ai.operation.name",
        "gen_ai.request.model",
    }
    assert root["attributes"]["novafabric.outcome"] == "partial"
    assert model["attributes"]["novafabric.outcome"] == "partial"
    assert "novafabric.outcome" not in tool["attributes"]  # that call succeeded
    assert "status" not in root and "status" not in model  # OTel has no partial status
