"""An ``assessment-cycle/0.1`` file signed by an earlier release still reads (experimental).

The committed files were written by v0.111.0; see their README. No bundle belongs to them, so
this covers the cycle file (signature, predicate, schema, subjects) and the comparison of the
two manifests, not bundle verification.
"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from novafabric.evidence.assessment_cycle import (
    CycleManifest,
    _compare,
    _open_envelope,
    _Verified,
)

OLD = Path(__file__).parents[1] / "fixtures" / "assessment-cycle" / "0.1"
#: The public half of the key that signed the committed files.
SIGNER = b"""-----BEGIN PUBLIC KEY-----
MCowBQYDK2VwAyEAq5YqlIIIUK2hKtVToShJqFnuMLiBKtm91QXwpNnJAcA=
-----END PUBLIC KEY-----
"""


def _read(name: str) -> CycleManifest:
    envelope = json.loads((OLD / name).read_text(encoding="utf-8"))
    return _open_envelope(envelope, [SIGNER], name)


def test_an_older_cycle_file_still_reads() -> None:
    q1, q2 = _read("cycle-q1.json"), _read("cycle-q2.json")

    assert q1.schema_version == q2.schema_version == "assessment-cycle/0.1"
    assert (q1.cycle_id, q2.cycle_id) == ("2026-Q1", "2026-Q2")
    assert q1.period_end == datetime(2026, 3, 31, tzinfo=timezone.utc)
    assert q1.agents is not None and q2.agents is not None
    assert q1.agents["planner"].permissions == ("read", "refund")
    assert q2.agents["planner"].model is None
    assert q1.expected_third_party_reports == ("pen-test",)
    # A section the older writer left out is still "not known", not empty.
    assert q2.policies is None and q2.approvals is None and q2.third_party_reports is None


def test_two_older_cycle_files_still_compare() -> None:
    old = _Verified(_read("cycle-q1.json"), frozenset({"demo-run-q1"}))
    new = _Verified(_read("cycle-q2.json"), frozenset({"demo-run-q2"}))
    diff = _compare(old, new)

    assert [(f.section, f.item, f.kind) for f in diff.changes] == [
        ("agents", "planner", "permission_removed"),
        ("tools", "send_email", "added"),
        ("evaluations", "case-1", "source_changed"),
        ("evaluations", "case-1", "new_failure"),
        ("remediations", "rem-1", "added"),
        ("controls", "D-001", "coverage_changed"),
    ]
    assert [(f.section, f.item, f.kind) for f in diff.gaps] == [
        ("controls", "D-001", "coverage_missing"),
        ("third_party_reports", "pen-test", "expected_report_dropped"),
    ]
    unknown = [(f.section, f.item, f.kind) for f in diff.uncertainties]
    assert ("policies", "*", "not_inventoried") in unknown
    # The first period ends when 31 March starts, so it leaves that day out.
    assert ("cycle", "2026-Q2", "time_between_periods_not_covered") in unknown
