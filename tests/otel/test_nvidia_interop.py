"""NeMo Guardrails and NeMo Agent Toolkit exports through the OTLP ingest (experimental).

The inputs are what the pinned producers serialised for synthetic scenarios (see
``generate.py`` in each fixture directory). No test imports a producer. Most
tests pin what the current mapping keeps and loses, so that a change in either
is deliberate; a pinned gap is not the intended behaviour.

``nvidia-matrix.json`` lists every NVIDIA source in scope, NeMo Relay included
(``test_nemo_relay_interop.py``).
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from novafabric.otel.genai_ingest import (
    ingest_otlp_protobuf,
    parse_otlp_protobuf,
    write_ingest_capsule_finalized,
)
from novafabric.serve.app import create_app

pytest.importorskip("opentelemetry.proto.collector.trace.v1.trace_service_pb2")

ROOT = Path(__file__).parents[2]
FIXTURES = ROOT / "tests" / "fixtures" / "otlp"
MATRIX: dict[str, Any] = json.loads((FIXTURES / "nvidia-matrix.json").read_text())
GUARDRAILS = "nemoguardrails-0.25.0"
NAT = "nvidia-nat-1.10.0"
EXPORTS = [
    f"{GUARDRAILS}/llmrails-allowed.pb",
    f"{GUARDRAILS}/llmrails-refused.pb",
    f"{GUARDRAILS}/llmrails-content.pb",
    f"{GUARDRAILS}/iorails-allowed.pb",
    f"{NAT}/workflow.pb",
    f"{NAT}/guardrails.pb",
]
CANARIES = (b"CANARY-PROMPT", b"CANARY-RESPONSE", b"CANARY-RESULT", b"CANARY-ERRORTEXT")
TOKEN = "loopback-test-token"


def _bytes(name: str) -> bytes:
    return (FIXTURES / name).read_bytes()


def _source_spans(name: str) -> list[dict[str, Any]]:
    return parse_otlp_protobuf(_bytes(name))


# ── the matrix and the fixtures ──────────────────────────────────────────────


def test_every_matrix_entry_is_run_with_evidence_or_says_why_not() -> None:
    for entry in MATRIX["entries"]:
        if entry["status"] == "NOT_RUN":
            assert entry["reason"] and "fixture" not in entry, entry["source"]
            continue
        assert entry["status"] == "RUN", entry["source"]
        manifest = json.loads((FIXTURES / entry["fixture"] / "MANIFEST.json").read_text())
        assert manifest["producer"]["name"] == entry["package"]
        assert manifest["producer"]["version"] == entry["version"]
        assert entry["fixture"] in (ROOT / entry["test"]).read_text() or (
            entry["package"] == "nemo-relay"
            and f'"{entry["version"]}"' in (ROOT / entry["test"]).read_text()
        )


@pytest.mark.parametrize("fixture", [GUARDRAILS, NAT])
def test_fixture_is_unchanged(fixture: str) -> None:
    manifest = json.loads((FIXTURES / fixture / "MANIFEST.json").read_text())
    assert manifest["producer"]["license"] == "Apache-2.0"
    assert sorted(manifest["sha256"]) == sorted(p.name for p in (FIXTURES / fixture).glob("*.pb"))
    for name, digest in manifest["sha256"].items():
        found = "sha256:" + hashlib.sha256(_bytes(f"{fixture}/{name}")).hexdigest()
        assert found == digest, name


# ── NeMo Guardrails ──────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("export", "operations", "model", "system", "reasons"),
    [
        ("llmrails-allowed.pb", ["self_check_input", "general"], "fake", "test", []),
        ("llmrails-content.pb", ["self_check_input", "general"], "fake", "test", []),
        ("llmrails-refused.pb", ["self_check_input"], "fake", "test", ["guardrail_blocked"]),
        ("iorails-allowed.pb", ["chat", "chat"], "synthetic-model", "nim", []),
    ],
)
def test_guardrails_model_calls_are_recorded(
    export: str, operations: list[str], model: str, system: str, reasons: list[str]
) -> None:
    result = ingest_otlp_protobuf(_bytes(f"{GUARDRAILS}/{export}"))
    calls = result.model_calls
    assert [c["gen_ai.operation.name"] for c in calls] == operations
    for call in calls:
        assert call["gen_ai.request.model"] == model
        assert call["gen_ai.system"] == system
        assert call["gen_ai.usage.input_tokens"] == 12
        assert call["gen_ai.usage.output_tokens"] == 7
    assert result.tool_calls == []
    assert result.status_reasons == reasons


def test_a_guardrails_refusal_is_visible_after_import(tmp_path: Path) -> None:
    name = f"{GUARDRAILS}/llmrails-refused.pb"
    stops = [s["attributes"].get("rail.stop") for s in _source_spans(name)]
    assert True in stops  # the export does say the input rail stopped the request

    result = ingest_otlp_protobuf(_bytes(name))
    capsule, _ = write_ingest_capsule_finalized(result, tmp_path)

    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    assert manifest["status"] == "partial"
    assert manifest["metadata"]["otlp.status_reasons"] == "guardrail_blocked"
    [record] = map(
        json.loads, (capsule / "guardrail_events.jsonl").read_text().splitlines()
    )
    assert record["event_type"] == "GuardrailEvaluated"
    assert record["run_id"] == record["capsule_id"] == manifest["run_id"]
    assert (record["guardrail_name"], record["category"], record["outcome"]) == (
        "self check input",
        "input",
        "blocked",
    )
    assert "guardrail_events.jsonl" in manifest["evidence_digests"]
    # What the rail decided is not copied, and the import says so.
    assert "rail.decisions" in result.dropped_keys


@pytest.mark.parametrize("export", ["llmrails-allowed.pb", "iorails-allowed.pb"])
def test_rails_that_let_a_request_through_record_no_guardrail_event(
    export: str, tmp_path: Path
) -> None:
    result = ingest_otlp_protobuf(_bytes(f"{GUARDRAILS}/{export}"))
    capsule, _ = write_ingest_capsule_finalized(result, tmp_path)

    assert not (capsule / "guardrail_events.jsonl").exists()
    assert yaml.safe_load((capsule / "capsule.yaml").read_text())["status"] == "success"


# ── NeMo Agent Toolkit ───────────────────────────────────────────────────────


def test_agent_toolkit_function_calls_are_recorded_as_tool_calls(tmp_path: Path) -> None:
    name = f"{NAT}/workflow.pb"
    spans = _source_spans(name)
    assert [s["name"] for s in spans][:2] == ["read_metrics", "search_logs"]
    assert {s["attributes"]["openinference.span.kind"] for s in spans} == {"CHAIN"}
    assert [s["attributes"]["nat.span.kind"] for s in spans] == ["FUNCTION"] * 3 + ["WORKFLOW"]

    result = ingest_otlp_protobuf(_bytes(name))
    assert result.model_calls == []
    assert [(c["tool_name"], c["status"]) for c in result.tool_calls] == [
        ("read_metrics", "success"),
        ("search_logs", "error"),
    ]
    # The workflow names the agent, not the first function that finished.
    assert result.agent == {"agent_name": "synthetic_agent", "provider": None}

    capsule, _ = write_ingest_capsule_finalized(result, tmp_path)
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    assert manifest["tool_call_count"] == 2
    assert manifest["metadata"]["otlp.agent_name"] == "synthetic_agent"
    # The failed function still keeps the run from reading as a success.
    assert manifest["status"] == "partial"
    assert manifest["metadata"]["otlp.status_reasons"] == "span_error"


# ── content and the HTTP route ───────────────────────────────────────────────


@pytest.mark.parametrize("level", [None, "forensic"])
@pytest.mark.parametrize(
    "name",
    [f"{GUARDRAILS}/llmrails-content.pb", f"{NAT}/workflow.pb", f"{NAT}/guardrails.pb"],
)
def test_prompt_and_result_text_is_not_stored(
    name: str, level: str | None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Guardrails puts text on span events and the toolkit in ``input.value``; neither is read."""
    if level is None:
        monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    else:
        monkeypatch.setenv("NOVA_CAPTURE_LEVEL", level)
    assert b"CANARY-PROMPT" in _bytes(name)

    capsule, _ = write_ingest_capsule_finalized(ingest_otlp_protobuf(_bytes(name)), tmp_path)

    files = [p for p in capsule.rglob("*") if p.is_file()]
    assert files
    assert not [p.name for p in files if any(c in p.read_bytes() for c in CANARIES)]


@pytest.mark.parametrize("name", EXPORTS)
def test_the_route_accepts_the_export_and_writes_one_capsule(name: str, tmp_path: Path) -> None:
    app = create_app(token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "r.db")
    # The server refuses a non-loopback Host header before it checks the token.
    client = TestClient(app, headers={"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"})

    response = client.post(
        "/api/otlp/v1/traces",
        content=_bytes(name),
        headers={"Content-Type": "application/x-protobuf"},
    )

    assert response.status_code == 200
    assert response.json()["capsule_id"]
    assert len(list((tmp_path / "runs").iterdir())) == 1
