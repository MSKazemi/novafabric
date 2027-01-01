"""``nova scan-secrets`` on a malformed ``redaction-proof.json``: exit 1, never a traceback.

The command is documented as a CI gate with exit 1 for "missing proof / invalid
input". A proof that was not valid JSON, not an object, or held a finding with
an unknown severity used to end in a JSONDecodeError / KeyError / ValueError
traceback; the human summary also trusted ``findings_count`` while ``--fail-on``
gated on ``findings[]``, so a proof whose counts said 0 printed "no findings".
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from typer.testing import CliRunner, Result

from novafabric.cli.main import app

runner = CliRunner()

RUN = "01HXAY7M5JZ8R7K4P9DPBYK2WX"


def _finding(severity: str = "medium", rule_id: str = "synthetic-rule") -> dict[str, Any]:
    return {
        "finding_id": RUN,
        "rule_id": rule_id,
        "severity": severity,
        "target_ref": "trace.jsonl",
        "redaction_strategy": "mask",
    }


def _proof(findings: list[Any], *, total: int | None = None) -> dict[str, Any]:
    counts = dict.fromkeys(("critical", "high", "medium", "low", "info"), 0)
    for f in findings:
        if isinstance(f, dict) and f.get("severity") in counts:
            counts[f["severity"]] += 1
    return {
        "capsule_run_id": RUN,
        "findings": findings,
        "findings_count": {
            "total": len(findings) if total is None else total,
            "by_severity": counts,
        },
    }


def _capsule(tmp_path: Path, proof: object | None = None, raw: str | None = None) -> Path:
    cap = tmp_path / RUN
    cap.mkdir()
    text = raw if raw is not None else json.dumps(proof)
    (cap / "redaction-proof.json").write_text(text, encoding="utf-8")
    return cap


def _scan(cap: Path, *extra: str) -> Result:
    return runner.invoke(app, ["scan-secrets", str(cap), *extra])


def _assert_malformed(result: Result) -> None:
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.exception
    assert "malformed redaction-proof.json" in result.stderr


# -- success: well-formed proofs are read as before ---------------------------------


def test_a_well_formed_proof_gates_on_severity(tmp_path: Path) -> None:
    cap = _capsule(tmp_path, _proof([_finding("critical")]))
    assert _scan(cap, "--fail-on", "high").exit_code == 2
    assert _scan(cap, "--fail-on", "critical", "--json").exit_code == 2


def test_a_finding_below_the_threshold_passes(tmp_path: Path) -> None:
    cap = _capsule(tmp_path, _proof([_finding("medium")]))
    result = _scan(cap, "--fail-on", "high")
    assert result.exit_code == 0, result.output
    assert "synthetic-rule" in result.stdout


# -- failure: malformed proofs exit 1 with one line ----------------------------------


def test_invalid_json_is_exit_1(tmp_path: Path) -> None:
    _assert_malformed(_scan(_capsule(tmp_path, raw='{"findings": [')))


def test_invalid_json_under_fail_on_is_exit_1_not_2(tmp_path: Path) -> None:
    # Exit 2 means "threshold exceeded"; an unreadable proof must not look like it.
    _assert_malformed(_scan(_capsule(tmp_path, raw="not json"), "--fail-on", "low"))


def test_a_proof_that_is_not_an_object_is_exit_1(tmp_path: Path) -> None:
    _assert_malformed(_scan(_capsule(tmp_path, [1, 2, 3])))


def test_findings_that_are_not_a_list_is_exit_1(tmp_path: Path) -> None:
    proof = _proof([])
    proof["findings"] = {"a": 1}
    _assert_malformed(_scan(_capsule(tmp_path, proof), "--fail-on", "high"))


def test_an_unknown_severity_is_refused_not_read_as_below_threshold(tmp_path: Path) -> None:
    cap = _capsule(tmp_path, _proof([_finding("CRITICAL")]))
    result = _scan(cap, "--fail-on", "high")
    _assert_malformed(result)
    assert "severity" in result.stderr


def test_a_finding_missing_table_fields_is_exit_1_in_the_human_view(tmp_path: Path) -> None:
    finding = _finding("low")
    del finding["target_ref"]
    _assert_malformed(_scan(_capsule(tmp_path, _proof([finding]))))


def test_json_mode_keeps_stdout_clean_on_a_malformed_proof(tmp_path: Path) -> None:
    result = _scan(_capsule(tmp_path, raw="{oops"), "--json", "--fail-on", "high")
    _assert_malformed(result)
    assert result.stdout == ""


# -- edge cases ----------------------------------------------------------------------


def test_json_without_fail_on_does_not_read_the_findings(tmp_path: Path) -> None:
    # --json alone only re-emits the proof; a proof without findings_count is
    # still emitted unchanged, as before.
    proof = {"capsule_run_id": RUN, "findings": []}
    result = _scan(_capsule(tmp_path, proof), "--json")
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout) == proof


def test_summary_counts_come_from_the_gated_findings(tmp_path: Path) -> None:
    # findings_count claims 0, findings[] holds a critical one: the summary
    # must not print "no findings" while the gate fails on it.
    cap = _capsule(tmp_path, _proof([_finding("critical")], total=0))
    result = _scan(cap, "--fail-on", "critical")
    assert result.exit_code == 2
    assert "no findings" not in result.stdout
    assert "1 findings" in result.stdout
    assert "critical=1" in result.stdout


def test_an_empty_findings_list_is_clean(tmp_path: Path) -> None:
    result = _scan(_capsule(tmp_path, _proof([])), "--fail-on", "info")
    assert result.exit_code == 0, result.output
    assert "no findings" in result.stdout


def test_markup_in_a_finding_is_printed_not_read(tmp_path: Path) -> None:
    # A table cell is markup to Rich: "[/]" raised MarkupError, "[bold]" vanished.
    result = _scan(_capsule(tmp_path, _proof([_finding(rule_id="[/]x[bold]")])))
    assert result.exit_code == 0, result.output
    assert "[/]x[bold]" in result.stdout
