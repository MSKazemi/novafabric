# Copyright 2024 NovaFabric Contributors
# Apache-2.0 License
"""MG-4.1 scores a recorded lifecycle stage, never the outcome of the run.

It looked up ``status`` (``success``, ``failure``, ``partial``, ``aborted``) in a table of
stages, so a failed run scored like a successful one (0.4) and a capsule with no status
0.2. The stage a capsule records is ``deployment_environment``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.compliance.export.nist_rmf import (
    NISTAIRMFReporter,
    NISTRMFReport,
    RMFMetric,
)

_SOURCE = "capsule.yaml:deployment_environment"


def _report(root: Path, manifest: dict[str, Any]) -> NISTRMFReport:
    capsule = root / "cap"
    capsule.mkdir(exist_ok=True)
    (capsule / "capsule.yaml").write_text(yaml.safe_dump({"run_id": "r", **manifest}))
    return NISTAIRMFReporter().build_report(capsule)


def _mg41(report: NISTRMFReport) -> RMFMetric:
    return next(m for m in report.metrics if m.metric_id == "MG-4.1")


@pytest.mark.parametrize(
    "manifest",
    [{"status": "success"}, {"status": "failure"}, {"status": "partial"},
     {"status": "aborted"}, {"status": "production"}, {}],
)
def test_run_status_is_never_a_stage(tmp_path: Path, manifest: dict[str, Any]) -> None:
    report = _report(tmp_path, manifest)

    mg41 = _mg41(report)
    assert (mg41.value, mg41.compliant) == (None, None)
    assert mg41.measurement_method == "not_captured"
    assert _SOURCE in report.not_captured_evidence
    assert _SOURCE not in report.missing_evidence
    assert report.manage_score is None


@pytest.mark.parametrize("status", ["success", "failure", None])
@pytest.mark.parametrize(
    ("stage", "score"),
    [("production", 1.0), ("Staging", 0.8), ("development", 0.5)],
)
def test_a_recorded_stage_is_scored_whatever_the_status(
    tmp_path: Path, status: str | None, stage: str, score: float
) -> None:
    manifest: dict[str, Any] = {"deployment_environment": stage}
    if status:
        manifest["status"] = status

    report = _report(tmp_path, manifest)

    assert _mg41(report).value == score
    assert _mg41(report).notes == f"deployment_environment={stage}"
    assert report.manage_score == score
    assert _SOURCE not in report.not_captured_evidence


@pytest.mark.parametrize("stage", ["test", "prod-eu", "unknown"])
def test_a_value_with_no_score_is_named_and_unscored(tmp_path: Path, stage: str) -> None:
    report = _report(tmp_path, {"deployment_environment": stage})

    assert _mg41(report).value is None
    assert f"deployment_environment={stage}" in _mg41(report).notes
    assert report.manage_score is None
    assert _SOURCE not in report.not_captured_evidence


@pytest.mark.parametrize(
    "manifest",
    [
        {"deployment_environment": "not a value"},
        {"deployment_environment": 7},
        {"metadata": {"deployment_environment": "production"}},
    ],
)
def test_only_a_valid_typed_field_records_a_stage(
    tmp_path: Path, manifest: dict[str, Any]
) -> None:
    assert _mg41(_report(tmp_path, manifest)).value is None


def test_an_unscored_manage_function_is_left_out_of_the_overall_score(tmp_path: Path) -> None:
    report = _report(tmp_path, {"status": "failure", "capture_level": "standard"})

    assert report.manage_score is None
    assert report.govern_score == 0.0  # no seal
    assert report.map_score == pytest.approx(0.7)
    assert report.overall_score == pytest.approx(0.35)

    out = tmp_path / "nist.json"
    NISTAIRMFReporter().export_json(report, out)
    assert json.loads(out.read_text())["manage_score"] is None
