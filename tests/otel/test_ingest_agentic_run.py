"""An agentic run's id and its approval survive OTLP ingest.

The fixture is simulated: it uses the ``agenticrun.*`` attribute names, not the output of a
running system.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.capture.events import HumanApprovalEvent
from novafabric.otel.genai_ingest import (
    AGENTIC_RUN_EXTENSION_KEY,
    ingest_otlp_json,
    ingest_otlp_json_by_trace,
    write_ingest_capsule,
)

FIXTURE = Path(__file__).parents[1] / "fixtures" / "otlp" / "agentic-run.json"
UID = "00000000-0000-4000-8000-00000000a911"


def _payload() -> Any:
    return json.loads(FIXTURE.read_text())


def _approval_attributes(payload: Any) -> list[dict[str, Any]]:
    span = payload["resourceSpans"][1]["scopeSpans"][0]["spans"][0]
    attributes: list[dict[str, Any]] = span["events"][0]["attributes"]
    return attributes


def test_the_tool_call_keeps_the_run() -> None:
    result = ingest_otlp_json(_payload())

    (call,) = result.tool_calls
    assert call["extensions"][AGENTIC_RUN_EXTENSION_KEY] == {"uid": UID, "phase": "analysis"}
    assert result.agentic_run_uids == {UID}


def test_the_approval_reaches_the_capsule(tmp_path: Path) -> None:
    capsule = write_ingest_capsule(ingest_otlp_json(_payload()), tmp_path)

    (line,) = (capsule / "human_approvals.jsonl").read_text().splitlines()
    record = json.loads(line)
    approval = HumanApprovalEvent.model_validate(record)
    assert (approval.approver_id, approval.action, approval.target_run_id) == (
        "sre-one",
        "approved",
        UID,
    )
    assert record["extensions"][AGENTIC_RUN_EXTENSION_KEY]["stated_by"] == "otlp-sender"
    assert record["extensions"][AGENTIC_RUN_EXTENSION_KEY]["selected_option"] == 0
    assert "Restart the deployment" not in line

    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    assert manifest["human_approvals_ref"] == "human_approvals.jsonl"
    assert json.loads(manifest["metadata"]["otlp.agentic_run_uids"]) == [UID]


def test_the_approval_trace_alone_is_worth_a_capsule() -> None:
    _, approval = ingest_otlp_json_by_trace(_payload())

    assert approval.genai_spans == 1
    assert approval.skipped_spans == 0
    assert approval.span_events_not_kept == 0


@pytest.mark.parametrize(
    ("decision", "expected"), [("Denied", ["rejected"]), ("Later", [])], ids=["denied", "unknown"]
)
def test_only_a_known_decision_is_recorded(decision: str, expected: list[str]) -> None:
    payload = _payload()
    for attribute in _approval_attributes(payload):
        if attribute["key"] == "approval.decision":
            attribute["value"] = {"stringValue": decision}

    result = ingest_otlp_json(payload)

    assert [record["action"] for record in result.approval_events] == expected


def test_a_missing_approver_is_said_not_guessed(tmp_path: Path) -> None:
    payload = _payload()
    attributes = _approval_attributes(payload)
    attributes[:] = [a for a in attributes if not a["key"].startswith("approver.")]

    capsule = write_ingest_capsule(ingest_otlp_json(payload), tmp_path)

    record = json.loads((capsule / "human_approvals.jsonl").read_text())
    assert record["approver_id"] == "not-stated"
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    assert "human_approval.approver_id" in manifest["metadata"]["otlp.filled_fields"]


def test_an_export_without_the_attributes_is_unchanged() -> None:
    payload = _payload()
    del payload["resourceSpans"][1]
    for span in payload["resourceSpans"][0]["scopeSpans"][0]["spans"]:
        span["attributes"] = [
            a for a in span["attributes"] if not a["key"].startswith("agenticrun.")
        ]

    result = ingest_otlp_json(payload)

    assert result.approval_events == [] and result.agentic_run_uids == set()
    assert AGENTIC_RUN_EXTENSION_KEY not in result.tool_calls[0].get("extensions", {})
