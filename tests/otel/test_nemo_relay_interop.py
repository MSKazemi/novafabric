"""NeMo Relay 0.11.3 exports through the existing OTLP ingest (experimental).

The inputs are what the pinned producer wrote for one synthetic scenario
(``tests/fixtures/otlp/nemo-relay-0.11.3/``, see ``generate.py`` there). The
oracle is ``expected-ledger.json``, written by hand from the scenario: it does
not come from the producer or the importer. No test imports ``nemo_relay``.

Most tests pin what the current mapping keeps and what it loses, so that a change
in either is deliberate. The ``xfail(strict=True)`` test states behaviour the
importer does not have yet: it records something the ledger says did not happen.
Sealing, offline verification and tampering for these exports are covered in
``test_ingest_seal_roundtrip.py``.
"""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from fastapi.testclient import TestClient

from novafabric.otel.genai_ingest import (
    GenAIIngestResult,
    OTLPIngestError,
    ingest_otlp_json,
    write_ingest_capsule_finalized,
)
from novafabric.serve.app import create_app

FIXTURE = Path(__file__).parents[1] / "fixtures" / "otlp" / "nemo-relay-0.11.3"
LEDGER: dict[str, Any] = json.loads((FIXTURE / "expected-ledger.json").read_text())
MANIFEST: dict[str, Any] = json.loads((FIXTURE / "MANIFEST.json").read_text())
KINDS = ("gen_ai", "openinference", "full")
TOKEN = "loopback-test-token"


def _export(kind: str) -> dict[str, Any]:
    payload: dict[str, Any] = json.loads((FIXTURE / f"otlp-{kind}.json").read_text())
    return payload


def _spans(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """The one span list of a Relay file export (one resource, one scope)."""
    (resource,) = payload["resourceSpans"]
    (scope,) = resource["scopeSpans"]
    spans: list[dict[str, Any]] = scope["spans"]
    return spans


def _attr(span: dict[str, Any], key: str) -> Any:
    for item in span["attributes"]:
        if item["key"] == key:
            return next(iter(item["value"].values()))
    return None


def _set_attr(span: dict[str, Any], key: str, value: str) -> None:
    for item in span["attributes"]:
        if item["key"] == key:
            item["value"] = {"stringValue": value}
            return
    span["attributes"].append({"key": key, "value": {"stringValue": value}})


def _tool_span(payload: dict[str, Any], call_id: str) -> dict[str, Any]:
    (span,) = [s for s in _spans(payload) if _attr(s, "gen_ai.tool.call.id") == call_id]
    return span


def _atof() -> list[dict[str, Any]]:
    return [json.loads(line) for line in (FIXTURE / "atof.jsonl").read_text().splitlines()]


def _walk(node: Any) -> Iterator[dict[str, Any]]:
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for value in node:
            yield from _walk(value)


def reconcile(result: GenAIIngestResult) -> dict[str, list[str]]:
    """Compare imported tool records with the ledger, by tool call id.

    ``missing`` is an attempt the ledger knows about and the import has no record
    of; its outcome is unknown to anyone holding only the capsule.
    """
    expected = {t["call_id"]: t for t in LEDGER["tools"]}
    observed: dict[str, list[str]] = {}
    for record in result.tool_calls:
        observed.setdefault(str(record.get("gen_ai.tool.call.id")), []).append(record["status"])

    report: dict[str, list[str]] = {
        key: [] for key in ("matched", "missing", "unexpected", "duplicated", "conflicting")
    }
    for call_id, tool in expected.items():
        statuses = observed.get(call_id, [])
        if not statuses:
            if tool["attempted"]:
                report["missing"].append(call_id)
        elif not tool["attempted"]:
            report["unexpected"].append(call_id)
        elif any(status != tool["outcome"] for status in statuses):
            report["conflicting"].append(call_id)
        elif len(statuses) > 1:
            report["duplicated"].append(call_id)
        else:
            report["matched"].append(call_id)
    report["unexpected"].extend(sorted(set(observed) - set(expected)))
    return report


CLEAN = {
    "matched": ["call-ok", "call-fail"],
    "missing": ["call-denied", "call-open"],
    "unexpected": [],
    "duplicated": [],
    "conflicting": [],
}


# ── the fixture and the oracle ───────────────────────────────────────────────


def test_fixture_is_pinned_and_unchanged() -> None:
    assert MANIFEST["producer"]["version"] == "0.11.3"
    assert MANIFEST["producer"]["license"] == "Apache-2.0"
    for name, digest in MANIFEST["sha256"].items():
        found = "sha256:" + hashlib.sha256((FIXTURE / name).read_bytes()).hexdigest()
        assert found == digest, name


def test_ledger_agrees_with_the_tool_bodies_that_ran() -> None:
    assert MANIFEST["tool_bodies_that_ran"] == [
        t["call_id"] for t in LEDGER["tools"] if t["body_ran"]
    ]


def test_relay_does_not_export_the_request_authorization_header() -> None:
    assert "CANARY-PROMPT" in (FIXTURE / "atof.jsonl").read_text()  # same request, kept
    for name in MANIFEST["sha256"]:
        assert "CANARY-HEADER" not in (FIXTURE / name).read_text(), name


# ── what each producer format carries (facts about the pinned release) ───────


def test_atof_pairs_lifecycle_by_uuid_and_has_no_trace_or_span_ids() -> None:
    events = _atof()
    assert {e["atof_version"] for e in events} == {"0.1"}
    assert not {"trace_id", "span_id", "traceId", "spanId"} & {k for e in events for k in e}

    tools: dict[str, list[str]] = {}
    for event in events:
        if event["kind"] == "scope" and event["category"] == "tool":
            call_id = event["category_profile"]["tool_call_id"]
            tools.setdefault(call_id, []).append(event["scope_category"])
    assert tools == {
        "call-ok": ["start", "end"],
        "call-fail": ["start", "end"],
        "call-open": ["start"],  # incomplete, and visibly so
    }
    (failed_end,) = [
        e
        for e in events
        if e["name"] == "search_logs" and e.get("scope_category") == "end"
    ]
    assert failed_end["metadata"]["otel.status_code"] == "ERROR"


def test_atof_records_the_refusal_without_the_refused_call_id() -> None:
    events = _atof()
    refusals = [
        e
        for e in events
        if e.get("category") == "guardrail"
        and e.get("scope_category") == "end"
        and e["data"]["rejected"]
    ]
    assert len(refusals) == 1
    assert "call-denied" not in json.dumps([e for e in events if e["name"] != "openai"])
    assert [e["name"] for e in events if e["kind"] == "mark"] == [
        "delete_volume",
        "approval.denied",
    ]


def test_atif_reports_the_failed_tool_as_completed() -> None:
    trajectory = json.loads((FIXTURE / "atif.json").read_text())
    assert trajectory["schema_version"] == "ATIF-v1.7"
    statuses = {
        n["invocation_id"]: n["status"]
        for n in _walk(trajectory)
        if str(n.get("invocation_id", "")).startswith("call-")
    }
    assert statuses == {"call-ok": "completed", "call-fail": "completed"}
    results = [n["source_call_id"] for n in _walk(trajectory) if "source_call_id" in n]
    assert results == ["call-ok"]  # no observation and no error for call-fail
    assert "CANARY-ERRORTEXT" not in json.dumps(trajectory)


def test_atif_lists_an_unrequested_tool_among_the_models_calls_and_drops_marks() -> None:
    trajectory = json.loads((FIXTURE / "atif.json").read_text())
    (step,) = [s for s in trajectory["steps"] if s.get("tool_calls")]
    listed = [c["tool_call_id"] for c in step["tool_calls"]]
    requested = LEDGER["model_calls"][0]["requested_tool_call_ids"]
    assert listed == [*requested, "call-open"]
    assert "approval.denied" not in json.dumps(trajectory)


@pytest.mark.parametrize("kind", KINDS)
def test_otlp_omits_the_unfinished_tool_and_the_producer_version(kind: str) -> None:
    text = (FIXTURE / f"otlp-{kind}.json").read_text()
    assert "call-ok" in text and "read_metrics" in text  # finished tools are there
    assert "call-open" not in text
    assert "tail_stream" not in text
    assert "0.11.3" not in text
    (resource,) = _export(kind)["resourceSpans"]
    assert resource["scopeSpans"][0]["scope"].get("version", "") == ""


# ── the existing mapper ──────────────────────────────────────────────────────


def test_gen_ai_import_matches_the_ledger_for_what_the_export_carries() -> None:
    result = ingest_otlp_json(_export("gen_ai"))

    (call,) = result.model_calls
    (expected,) = LEDGER["model_calls"]
    assert call["gen_ai.request.model"] == expected["model"]
    assert call["gen_ai.usage.input_tokens"] == expected["input_tokens"]
    assert call["gen_ai.usage.output_tokens"] == expected["output_tokens"]
    assert reconcile(result) == CLEAN  # no invented call-never; two attempts unknown
    assert result.agent == {"agent_name": "synthetic-agent", "provider": None}
    # Relay writes gen_ai.provider.name; the importer now fills gen_ai.system from it and
    # still keeps the original key as unmapped.
    assert call["gen_ai.system"] == "openai"
    assert call["otlp.unmapped"]["gen_ai.provider.name"] == "openai"
    # The guardrail spans, including the refusal, are counted and nothing more.
    assert result.unclassified_spans == 3


def test_openinference_import_matches_the_ledger_for_tools() -> None:
    result = ingest_otlp_json(_export("openinference"))
    assert reconcile(result) == CLEAN
    assert all("gen_ai.system" not in c for c in result.model_calls)
    # Marks are span events; the refusal and approval marks are not read.
    assert "approval.denied" in json.dumps(_export("openinference"))
    assert "approval.denied" not in json.dumps(result.model_calls + result.tool_calls)


def test_openinference_guardrail_spans_are_recorded_as_chat_calls() -> None:
    """Current behaviour (``SPAN_KIND_TO_OPERATION``), including the refusal."""
    result = ingest_otlp_json(_export("openinference"))
    guardrails = [c for c in result.model_calls if "gen_ai.request.model" not in c]
    assert len(guardrails) == 3
    assert {(c["gen_ai.operation.name"], c["status"]) for c in guardrails} == {
        ("chat", "success")
    }


@pytest.mark.xfail(strict=True, reason="GUARDRAIL spans are translated to chat model calls")
def test_openinference_import_records_only_the_model_calls_that_happened() -> None:
    result = ingest_otlp_json(_export("openinference"))
    assert len(result.model_calls) == len(LEDGER["model_calls"])


def test_a_span_without_an_end_time_is_not_recorded_as_success() -> None:
    payload = _export("gen_ai")
    span = _tool_span(payload, "call-ok")
    del span["endTimeUnixNano"]
    span["status"] = {}
    result = ingest_otlp_json(payload)
    (record,) = [r for r in result.tool_calls if r["gen_ai.tool.call.id"] == "call-ok"]
    assert record["status"] == "error"
    assert record["error"]["type"] == "OTLPOutcomeUnknown"


def test_full_projection_maps_to_nothing() -> None:
    result = ingest_otlp_json(_export("full"))
    assert (result.spans_seen, result.skipped_spans, result.genai_spans) == (7, 7, 0)


@pytest.mark.parametrize("kind", ["gen_ai", "openinference"])
def test_no_source_span_identity_reaches_the_capsule(kind: str, tmp_path: Path) -> None:
    payload = _export(kind)
    capsule, _ = write_ingest_capsule_finalized(ingest_otlp_json(payload), tmp_path)

    records = [
        json.loads(line)
        for name in ("model-calls.jsonl", "tool-calls.jsonl")
        for line in (capsule / name).read_text().splitlines()
    ]
    source_ids = {s["traceId"] for s in _spans(payload)} | {s["spanId"] for s in _spans(payload)}
    blob = json.dumps(records)
    assert not [i for i in source_ids if i in blob]
    assert "nemo_relay.uuid" not in blob
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    assert not [k for k in manifest["metadata"] if "scope" in k or "resource" in k]
    assert manifest["metadata"]["capture_level"] == "ingested-otlp"
    assert manifest["capture_mode"] == "otel-import"


# ── seeded faults: what the importer notices, and what only the ledger can ───


def test_a_dropped_failure_span_leaves_a_clean_looking_import(tmp_path: Path) -> None:
    payload = _export("gen_ai")
    _spans(payload).remove(_tool_span(payload, "call-fail"))
    result = ingest_otlp_json(payload)
    capsule, _ = write_ingest_capsule_finalized(result, tmp_path)

    assert reconcile(result)["missing"] == ["call-fail", "call-denied", "call-open"]
    # Nothing in the capsule says a record is absent: it reads as all success.
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    assert manifest["status"] == "success"


def test_a_missing_parent_span_is_not_reported() -> None:
    payload = _export("gen_ai")
    spans = _spans(payload)
    spans[:] = [s for s in spans if _attr(s, "gen_ai.operation.name") != "invoke_agent"]
    result = ingest_otlp_json(payload)
    assert reconcile(result) == CLEAN
    assert result.agent is None


def test_a_repeated_span_is_recorded_twice() -> None:
    payload = _export("gen_ai")
    _spans(payload).append(copy.deepcopy(_tool_span(payload, "call-ok")))
    result = ingest_otlp_json(payload)
    assert len(result.tool_calls) == 3
    assert reconcile(result)["duplicated"] == ["call-ok"]


def test_two_spans_that_disagree_about_one_call_are_both_recorded() -> None:
    payload = _export("gen_ai")
    twin = copy.deepcopy(_tool_span(payload, "call-fail"))
    twin["status"] = {"code": 1}
    twin["attributes"] = [a for a in twin["attributes"] if a["key"] != "error.type"]
    _spans(payload).append(twin)
    result = ingest_otlp_json(payload)
    assert reconcile(result)["conflicting"] == ["call-fail"]


def test_span_order_changes_record_order_only() -> None:
    payload = _export("gen_ai")
    _spans(payload).reverse()
    result = ingest_otlp_json(payload)
    original = ingest_otlp_json(_export("gen_ai"))
    assert result.tool_calls == list(reversed(original.tool_calls))
    assert result.model_calls == original.model_calls


def test_spans_from_another_trace_and_session_are_merged() -> None:
    payload = _export("gen_ai")
    foreign = _tool_span(payload, "call-ok")
    foreign["traceId"] = "f" * 32
    _set_attr(foreign, "gen_ai.conversation.id", "another-session")
    result = ingest_otlp_json(payload)

    assert len(result.tool_calls) == 2  # one result, hence one capsule
    sessions = {r["otlp.unmapped"]["gen_ai.conversation.id"] for r in result.tool_calls}
    assert len(sessions) == 2  # the only trace of the mismatch that survives


def test_a_split_export_yields_two_partial_results() -> None:
    first, second = _export("gen_ai"), _export("gen_ai")
    _spans(first)[:] = _spans(first)[:3]
    _spans(second)[:] = _spans(second)[3:]
    parts = [ingest_otlp_json(first), ingest_otlp_json(second)]

    assert [reconcile(p)["matched"] for p in parts] == [["call-ok"], ["call-fail"]]
    assert all(p.genai_spans for p in parts)  # each would be written as its own run


def test_an_unknown_producer_or_scope_version_is_not_detected() -> None:
    payload = _export("gen_ai")
    (resource,) = payload["resourceSpans"]
    resource["scopeSpans"][0]["scope"] = {"name": "nemo-relay", "version": "999.0.0"}
    resource["resource"]["attributes"] = [
        {"key": "service.version", "value": {"stringValue": "999.0.0"}}
    ]
    assert ingest_otlp_json(payload) == ingest_otlp_json(_export("gen_ai"))


# ── the HTTP route ───────────────────────────────────────────────────────────


@pytest.fixture()
def client(tmp_path: Path) -> TestClient:
    app = create_app(token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "r.db")
    # The server refuses a non-loopback Host header before it checks the token.
    return TestClient(app, headers={"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"})


@pytest.mark.parametrize("name", ["atof.jsonl", "atif.json"])
def test_atof_and_atif_are_refused_not_guessed_at(
    name: str, client: TestClient, tmp_path: Path
) -> None:
    response = client.post(
        "/api/otlp/v1/traces",
        content=(FIXTURE / name).read_bytes(),
        headers={"Content-Type": "application/json"},
    )
    assert response.status_code == 400
    assert not list((tmp_path / "runs").glob("*"))


def test_atif_is_not_an_otlp_export() -> None:
    with pytest.raises(OTLPIngestError, match="resourceSpans"):
        ingest_otlp_json(json.loads((FIXTURE / "atif.json").read_text()))


def test_route_writes_no_capsule_for_the_full_projection(
    client: TestClient, tmp_path: Path
) -> None:
    response = client.post("/api/otlp/v1/traces", json=_export("full"))
    assert response.status_code == 200
    assert response.json()["capsule_id"] is None
    assert not list((tmp_path / "runs").glob("*"))


# ── secrets ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("kind", ["gen_ai", "openinference"])
def test_credentials_in_a_relay_export_do_not_reach_the_capsule(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Content is only stored at the forensic capture level; redaction must still apply there.
    monkeypatch.setenv("NOVA_CAPTURE_LEVEL", "forensic")
    # Assembled at run time so the repository holds no credential-shaped string.
    secret = "ghp_" + "aZ3kQ9mT2xV7bN4cR8wL1pF6hJ0sD5gYqE2u"
    text = (FIXTURE / f"otlp-{kind}.json").read_text()
    for canary in ("CANARY-ARGS", "CANARY-RESULT", "CANARY-PROMPT", "CANARY-ERRORTEXT"):
        text = text.replace(canary, f"{canary} {secret}")
    assert secret in text

    result = ingest_otlp_json(json.loads(text))
    capsule, finalized = write_ingest_capsule_finalized(result, tmp_path)

    files = [p for p in capsule.rglob("*") if p.is_file()]
    assert not [p.name for p in files if secret.encode() in p.read_bytes()]
    assert "[REDACTED:github-token]" in (capsule / "tool-calls.jsonl").read_text()
    assert "finalization_error" not in (capsule / "capsule.yaml").read_text(), (
        finalized.unsealed_reason
    )


@pytest.mark.parametrize("kind", ["gen_ai", "openinference"])
def test_credentials_in_a_relay_export_are_not_stored_at_the_default_level(
    kind: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("NOVA_CAPTURE_LEVEL", raising=False)
    secret = "ghp_" + "aZ3kQ9mT2xV7bN4cR8wL1pF6hJ0sD5gYqE2u"
    text = (FIXTURE / f"otlp-{kind}.json").read_text()
    for canary in ("CANARY-ARGS", "CANARY-RESULT", "CANARY-PROMPT", "CANARY-ERRORTEXT"):
        text = text.replace(canary, f"{canary} {secret}")

    result = ingest_otlp_json(json.loads(text))
    capsule, _ = write_ingest_capsule_finalized(result, tmp_path)

    files = [p for p in capsule.rglob("*") if p.is_file()]
    assert not [p.name for p in files if secret.encode() in p.read_bytes()]
    assert not [p.name for p in files if b"CANARY-" in p.read_bytes()]
