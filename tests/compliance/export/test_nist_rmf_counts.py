# Copyright 2024 NovaFabric Contributors
# Apache-2.0 License
"""A count is shown in the NIST AI RMF report, never averaged into a score.

MG-2.2 is a number of redaction records. It was averaged with the 0-1 scores, so a run
with 12 e-mail addresses read MANAGE 6.2, overall 3.1 and ``medium``, while the same run
without the records read 0.2 and ``critical``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from novafabric.compliance.export.nist_rmf import NISTAIRMFReporter, NISTRMFReport


def _capsule(root: Path, records: int | None) -> Path:
    """A capsule with *records* redaction records; ``None`` writes no redaction manifest."""
    capsule = root / f"cap-{records}"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text(
        yaml.safe_dump({"run_id": "run-counts", "deployment_environment": "development"})
    )
    if records is not None:
        (capsule / "redaction-manifest.json").write_text(
            json.dumps({"entries": [{"detection_rule_id": "EMAIL"}] * records})
        )
    return capsule


def _scores(report: NISTRMFReport) -> tuple[float | None, ...]:
    return (
        report.govern_score,
        report.map_score,
        report.measure_score,
        report.manage_score,
        report.overall_score,
    )


@pytest.mark.parametrize("records", [0, 1, 12, 10_000])
def test_redaction_records_change_no_score_and_no_risk_level(
    tmp_path: Path, records: int
) -> None:
    without = NISTAIRMFReporter().build_report(_capsule(tmp_path, None))
    report = NISTAIRMFReporter().build_report(_capsule(tmp_path, records))

    assert _scores(report) == _scores(without)
    assert report.risk_level == without.risk_level
    assert all(s is None or 0.0 <= s <= 1.0 for s in _scores(report))


def test_the_count_is_still_reported_as_a_count(tmp_path: Path) -> None:
    report = NISTAIRMFReporter().build_report(_capsule(tmp_path, 12))

    mg22 = next(m for m in report.metrics if m.metric_id == "MG-2.2")
    assert (mg22.value, mg22.unit, mg22.compliant) == (12.0, "count", None)
    mg41 = next(m for m in report.metrics if m.metric_id == "MG-4.1")
    assert report.manage_score == mg41.value


def test_every_metric_in_the_score_unit_is_from_0_to_1(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, 12)
    (capsule / "audit_coverage.json").write_text(json.dumps({"coverage_fraction": 1.0}))
    (capsule / "eval_result.json").write_text(json.dumps({"metrics": [{"value": 1}]}))
    (capsule / "regression_report.json").write_text(json.dumps({"regression_detected": False}))

    report = NISTAIRMFReporter().build_report(capsule)

    scored = [m for m in report.metrics if m.unit == "score_0_1" and m.value is not None]
    assert {m.metric_id for m in scored} >= {"GV-1.1", "GV-1.2", "MS-2.5", "MS-2.6", "MG-4.1"}
    assert all(0.0 <= m.value <= 1.0 for m in scored if m.value is not None)
