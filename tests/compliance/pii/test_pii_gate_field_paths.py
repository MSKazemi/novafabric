# Copyright 2024 NovaFabric Contributors
# Apache-2.0 License
"""PIIDetectionGate ``field_paths`` is not applied yet (decision A49).

The gate always scans every string leaf. Passing ``field_paths`` logs one
warning so a caller who expected a narrower scan learns it was ignored.
"""

from __future__ import annotations

import logging

from novafabric.compliance.pii.detector import RegexDetector
from novafabric.compliance.pii.gate import PIIDetectionGate

_EVENT = "pii_gate_field_paths_not_applied"


def _warnings(caplog) -> list[logging.LogRecord]:
    return [
        r
        for r in caplog.records
        if r.levelno == logging.WARNING and r.getMessage() == _EVENT
    ]


def test_field_paths_logs_one_warning_and_still_scans_everything(
    tmp_path, pepper, caplog
) -> None:
    caplog.set_level(logging.WARNING, logger="novafabric.compliance.pii.gate")
    gate = PIIDetectionGate(
        detector=RegexDetector(),
        pepper=pepper,
        field_paths=["only.this"],
        legal_hold_dir=tmp_path / "legal_hold",
    )
    result = gate.scan(
        {"only": {"this": "no pii"}, "other": "mail alice@example.com"},
        capsule_id="CAP-FP-1",
    )
    # The field outside field_paths is still redacted.
    assert "alice@example.com" not in result.payload["other"]
    assert result.redacted_count == 1
    records = _warnings(caplog)
    assert len(records) == 1
    assert records[0].field_path_count == 1
    # The paths themselves are not logged.
    assert "only.this" not in records[0].getMessage()


def test_no_field_paths_logs_no_warning(tmp_path, pepper, caplog) -> None:
    caplog.set_level(logging.WARNING, logger="novafabric.compliance.pii.gate")
    PIIDetectionGate(
        detector=RegexDetector(), pepper=pepper, legal_hold_dir=tmp_path / "lh"
    )
    assert _warnings(caplog) == []


def test_empty_field_paths_still_warns(tmp_path, pepper, caplog) -> None:
    caplog.set_level(logging.WARNING, logger="novafabric.compliance.pii.gate")
    PIIDetectionGate(
        detector=RegexDetector(),
        pepper=pepper,
        field_paths=[],
        legal_hold_dir=tmp_path / "lh",
    )
    records = _warnings(caplog)
    assert len(records) == 1
    assert records[0].field_path_count == 0
