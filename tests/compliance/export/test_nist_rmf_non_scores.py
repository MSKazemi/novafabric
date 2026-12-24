"""A value that is not a score or a yes/no is a gap, never a passed NIST RMF metric."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from novafabric.compliance.export.nist_rmf import NISTAIRMFReporter


def _report(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, payload: str) -> Any:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    cap = tmp_path / "capsule"
    cap.mkdir()
    (cap / "capsule.yaml").write_text("run_id: run-1\n")
    (cap / name).write_text(payload)
    return NISTAIRMFReporter().build_report(cap)


def _passed(report: Any) -> set[str]:
    measured = {"GV-1.1", "MS-2.5", "MS-2.6"}
    return {m.metric_id for m in report.metrics if m.compliant and m.metric_id in measured}


@pytest.mark.parametrize(
    ("name", "payload"),
    [
        ("regression_report.json", '{"regression_detected": null}'),
        ("regression_report.json", '{"regression_detected": 0}'),
        ("eval_result.json", '{"metrics": [{"name": "errors", "value": 57}]}'),
        ("eval_result.json", '{"metrics": [{"name": "accuracy", "value": Infinity}]}'),
        ("eval_result.json", '{"metrics": [{"name": "accuracy", "value": true}]}'),
        ("audit_coverage.json", '{"coverage_fraction": 85}'),
    ],
)
def test_a_non_score_is_a_gap_and_passes_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str, payload: str
) -> None:
    report = _report(tmp_path, monkeypatch, name, payload)

    assert _passed(report) == set()
    assert any(item.startswith(f"{name}:") for item in report.missing_evidence)


@pytest.mark.parametrize(
    ("name", "payload", "metric_id"),
    [
        ("regression_report.json", {"regression_detected": False}, "MS-2.6"),
        ("eval_result.json", {"metrics": [{"name": "accuracy", "value": 0.91}]}, "MS-2.5"),
        ("audit_coverage.json", {"coverage_fraction": 0.9}, "GV-1.1"),
    ],
)
def test_a_real_value_still_passes(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    payload: dict[str, Any],
    metric_id: str,
) -> None:
    report = _report(tmp_path, monkeypatch, name, json.dumps(payload))

    assert metric_id in _passed(report)


def test_a_not_comparable_regression_report_is_not_no_regression(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    payload = '{"regression_detected": false, "comparable": false}'
    report = _report(tmp_path, monkeypatch, "regression_report.json", payload)

    assert "MS-2.6" not in _passed(report)
    assert "regression_report.json:not_comparable" in report.missing_evidence
