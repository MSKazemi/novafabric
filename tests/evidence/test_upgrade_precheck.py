"""Advice, human decision and observed outcome stay distinct. Synthetic data, no cluster."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.adapters._capsule import AdapterCapture, begin_capture
from novafabric.evidence.upgrade_precheck import (
    EXTENSION_KEY,
    UpgradePrecheckReport,
    plan_digest,
    read_upgrade_precheck,
)

PLAN = plan_digest(b"synthetic plan: 5.0.1 to 5.0.2")


def _advice(**changes: Any) -> dict[str, Any]:
    return {
        "source": "synthetic-precheck",
        "plan_digest": PLAN,
        "assessed_at": "2026-01-01T10:00:00Z",
        "from_version": "5.0.1",
        "target_version": "5.0.2",
        "conditions": [{"kind": "ClusterOperator", "name": "ingress", "condition": "Degraded"}],
        **changes,
    }


def _decision(**changes: Any) -> dict[str, Any]:
    return {
        "verdict": "approved",
        "plan_digest": PLAN,
        "decided_by": "admin-a",
        "decided_at": "2026-01-01T11:00:00Z",
        "proof": {"source": "change-tickets", "reference": "CHG-1"},
        **changes,
    }


def _seen(hour: int, version: str = "5.0.2", state: str = "Completed") -> dict[str, Any]:
    return {
        "source": "clusterversion-export",
        "observed_at": f"2026-01-01T{hour:02d}:00:00Z",
        "version": version,
        "state": state,
    }


def _report(directory: Path, record: dict[str, Any] | None) -> UpgradePrecheckReport:
    manifest: dict[str, Any] = {"run_id": "synthetic"}
    if record is not None:
        manifest["extensions"] = {EXTENSION_KEY: record}
    directory.joinpath("capsule.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    return read_upgrade_precheck(directory)


def _facts(report: UpgradePrecheckReport) -> tuple[str, str, str]:
    return report.advice, report.decision, report.outcome


def test_three_facts_survive_a_real_capture(tmp_path: Path) -> None:
    run = begin_capture(framework="synthetic", run_name="precheck", data_dir=tmp_path)
    assert isinstance(run, AdapterCapture)
    run.extensions[EXTENSION_KEY] = {
        "advice": _advice(), "decision": _decision(), "observations": [_seen(12)]
    }
    run.finish()

    report = read_upgrade_precheck(run.cap_dir)

    assert _facts(report) == ("recorded", "approved", "succeeded"), report.reasons


@pytest.mark.parametrize(
    ("record", "expected"),
    [
        (None, ("unknown", "unknown", "unknown")),
        ({"advice": _advice()}, ("recorded", "unknown", "unknown")),
        ({"decision": _decision()}, ("unknown", "unknown", "unknown")),
        ({"observations": [_seen(12)]}, ("unknown", "unknown", "unknown")),
        # An upgrade that happened says nothing about approval.
        ({"advice": _advice(), "observations": [_seen(12)]}, ("recorded", "unknown", "succeeded")),
        # An approval says nothing about what happened.
        ({"advice": _advice(), "decision": _decision()}, ("recorded", "approved", "unknown")),
    ],
)
def test_a_missing_fact_is_unknown(
    tmp_path: Path, record: dict[str, Any] | None, expected: tuple[str, str, str]
) -> None:
    assert _facts(_report(tmp_path, record)) == expected


@pytest.mark.parametrize(
    "change",
    [
        {"plan_digest": plan_digest(b"the plan changed after approval")},
        {"decided_by": ""},
        {"proof": None},
        {"proof": {"source": "Synthetic-Precheck ", "reference": "chat"}},
        {"decided_at": "2026-01-01T09:00:00Z"},
    ],
)
def test_an_unproven_approval_is_unknown(tmp_path: Path, change: dict[str, Any]) -> None:
    report = _report(tmp_path, {"advice": _advice(), "decision": _decision(**change)})

    assert report.decision == "unknown"
    assert any(reason.startswith("decision:") for reason in report.reasons)


@pytest.mark.parametrize(
    ("observations", "expected"),
    [
        ([_seen(12, state="Failed")], "failed"),
        ([_seen(12, state="Partial"), _seen(13, "5.0.1")], "rolled_back"),
        ([_seen(12, "5.0.1")], "unknown"),
        ([_seen(12, state="Partial")], "unknown"),
        ([_seen(9)], "unknown"),  # read before the assessment
        ([{**_seen(12), "source": "synthetic-precheck"}], "unknown"),
        ([_seen(12), _seen(12, state="Failed")], "unknown"),
        ([_seen(12), {**_seen(13), "state": "Fine"}], "unknown"),
    ],
)
def test_outcome(tmp_path: Path, observations: list[dict[str, Any]], expected: str) -> None:
    record = {"advice": _advice(), "observations": observations}

    assert _report(tmp_path, record).outcome == expected


def test_a_broken_seal_reads_as_unknown(tmp_path: Path) -> None:
    (tmp_path / ".seal").mkdir()
    (tmp_path / ".seal" / "manifest.dsse").write_text("{}", encoding="utf-8")

    report = _report(tmp_path, {"advice": _advice(), "decision": _decision()})

    assert _facts(report) == ("unknown", "unknown", "unknown")
    assert report.seal == "unknown"
