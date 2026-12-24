"""Langfuse observations that ingest must not guess about, or store as invalid JSON."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from novafabric.otel.genai_ingest import ingest_otlp_json, write_ingest_capsule

LF = "langfuse.observation."
CALL = {f"{LF}type": "generation", f"{LF}model.name": "m"}


@pytest.fixture(autouse=True)
def _default_level(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))


def _export(*observations: dict[str, Any]) -> dict[str, Any]:
    spans = [
        {
            "name": "observation", "traceId": "ab" * 16, "spanId": f"{number:016x}",
            "startTimeUnixNano": "1700000000000000000", "endTimeUnixNano": "1700000001000000000",
            "attributes": attributes,
        }
        for number, attributes in enumerate(observations, 1)
    ]
    return {"resourceSpans": [{"scopeSpans": [{"scope": {"name": "test"}, "spans": spans}]}]}


def _not_json(literal: str) -> None:
    raise AssertionError(f"{literal} is not JSON")


@pytest.mark.parametrize(
    ("number", "kept"),
    [("1e400", "1e400"), ("-1e400", "-1e400"), ("NaN", "NaN"), ("Infinity", "Infinity")],
)
def test_a_count_that_is_no_finite_number_is_stored_as_text(
    number: str, kept: str, tmp_path: Path
) -> None:
    usage = f'{{"input": {number}, "output": 7}}'
    result = ingest_otlp_json(_export({**CALL, f"{LF}usage_details": usage}))
    capsule = write_ingest_capsule(result, tmp_path)

    [line] = (capsule / "model-calls.jsonl").read_text().splitlines()
    record = json.loads(line, parse_constant=_not_json)
    assert record["nova.usage"] == {"output_tokens": 7}
    assert record["otlp.unmapped"] == {"gen_ai.usage.input_tokens": kept}


@pytest.mark.parametrize("kind", ["event", "chain", "agent", "GENERATION", "made-up", 7, None])
def test_an_observation_that_is_no_known_call_is_counted_and_not_guessed(kind: Any) -> None:
    other = {**CALL, f"{LF}type": kind, f"{LF}level": "ERROR"}
    result = ingest_otlp_json(_export(CALL, other))

    assert (len(result.model_calls), len(result.tool_calls), result.skipped_spans) == (1, 0, 1)
    # Its failure is still part of what the export says about the run.
    assert result.model_calls[0]["status"] == "success"
    assert result.status_reasons == ["span_error"]
