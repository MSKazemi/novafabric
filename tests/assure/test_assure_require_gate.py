"""ADR-0336 D2: ``nova assure --require`` fails unless every named check is PASS."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.assure.models import AssuranceReport, AssuranceResult, CheckStatus
from novafabric.cli.main import app

from .test_assure_never_passes_without_evidence import _capsule, _manifest


def _run(cap: Path, *args: str) -> Any:
    return CliRunner().invoke(app, ["assure", str(cap), "--format", "json", *args])


def test_named_checks_that_pass_exit_zero(tmp_path: Path) -> None:
    result = _run(_capsule(tmp_path), "--require", "LLM02,LLM03")
    assert result.exit_code == 0
    data = json.loads(result.stdout)
    assert data["required"] == ["LLM02", "LLM03"]
    assert data["required_not_passed"] == []


@pytest.mark.parametrize("check_id", ["LLM01", "LLM08", "LLM09"])
def test_a_skipped_required_check_exits_one_without_a_new_status(
    tmp_path: Path, check_id: str
) -> None:
    result = _run(_capsule(tmp_path), "--require", check_id)
    assert result.exit_code == 1
    data = json.loads(result.stdout)
    assert data["required_not_passed"] == [check_id]
    assert data["overall_status"] == "PASS"


def test_a_warning_is_not_a_pass_for_a_required_check(tmp_path: Path) -> None:
    cap = _capsule(
        tmp_path,
        capsule__yaml=_manifest(tool_call_count=12),
        tool_calls__jsonl="".join(json.dumps({"tool_call_id": f"t{n}"}) + "\n" for n in range(12)),
    )
    assert _run(cap).exit_code == 0
    result = _run(cap, "--require", "LLM06")
    assert result.exit_code == 1
    assert json.loads(result.stdout)["required_not_passed"] == ["LLM06"]


def test_a_failed_required_check_exits_one(tmp_path: Path) -> None:
    result = _run(_capsule(tmp_path, redaction_proof__json=None), "--require", "LLM02")
    assert result.exit_code == 1


def test_repeated_flags_are_merged_never_replaced(tmp_path: Path) -> None:
    result = _run(_capsule(tmp_path), "--require", "LLM01", "--require", "llm02, LLM02")
    assert result.exit_code == 1
    data = json.loads(result.stdout)
    assert data["required"] == ["LLM01", "LLM02"]
    assert data["required_not_passed"] == ["LLM01"]


@pytest.mark.parametrize("value", ["LLM99", "", ",", "LLM02,", "LLM02;LLM03", "all"])
def test_an_unknown_or_empty_id_exits_two_with_no_report(tmp_path: Path, value: str) -> None:
    result = _run(_capsule(tmp_path), "--require", value)
    assert result.exit_code == 2
    assert result.stdout == ""
    assert "--require" in result.stderr


def test_unusable_evidence_still_exits_two(tmp_path: Path) -> None:
    result = _run(_capsule(tmp_path, redaction_proof__json="{not json"), "--require", "LLM02")
    assert result.exit_code == 2
    assert result.stdout == ""


def test_the_text_report_names_the_unmet_requirement(tmp_path: Path) -> None:
    result = CliRunner().invoke(app, ["assure", str(_capsule(tmp_path)), "--require", "LLM01"])
    assert result.exit_code == 1
    assert "Required but not PASS: LLM01 (SKIP)" in result.stdout


def test_a_required_check_that_is_absent_from_the_report_is_not_passed() -> None:
    report = AssuranceReport(
        run_id="r",
        capsule_path="c",
        results=[
            AssuranceResult(check_id="LLM02", category="c", status=CheckStatus.PASS, message="m")
        ],
        required=["LLM02", "LLM03"],
    )
    assert report.required_not_passed == ["LLM03"]
