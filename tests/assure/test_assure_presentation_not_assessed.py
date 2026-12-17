"""A PASS with categories that were not assessed is never presented as a plain PASS."""

from __future__ import annotations

import itertools
import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.assure import checks
from novafabric.assure.models import AssuranceReport, AssuranceResult, CheckStatus
from novafabric.cli.assure import _headline
from novafabric.cli.main import app

from .test_assure_never_passes_without_evidence import _capsule, _manifest

IDS = [f"LLM{n:02d}" for n in range(1, 11)]


def _report(statuses: list[str]) -> AssuranceReport:
    return AssuranceReport(
        run_id="r",
        capsule_path="c",
        results=[
            AssuranceResult(check_id=i, category=i, status=CheckStatus(s), message="m")
            for i, s in zip(IDS, statuses, strict=False)
        ],
    )


def test_an_all_skip_report_is_pass_in_the_contract_and_names_every_gap() -> None:
    report = _report(["SKIP"] * 10)
    assert report.overall_status == CheckStatus.PASS  # no new status value
    assert report.pass_count == 0
    assert report.not_assessed == IDS


@pytest.mark.parametrize("statuses", list(itertools.product(("PASS", "WARN", "FAIL", "SKIP"), repeat=4)))
def test_counts_and_not_assessed_follow_the_statuses(statuses: tuple[str, ...]) -> None:
    report = _report(list(statuses))
    worst = "FAIL" if "FAIL" in statuses else "WARN" if "WARN" in statuses else "PASS"
    assert report.overall_status.value == worst
    assert report.not_assessed == [IDS[n] for n, s in enumerate(statuses) if s == "SKIP"]
    assert [report.pass_count, report.warn_count, report.fail_count, report.skip_count] == [
        statuses.count(s) for s in ("PASS", "WARN", "FAIL", "SKIP")
    ]


def _overall_line(cap: Path, monkeypatch: pytest.MonkeyPatch) -> str:
    monkeypatch.setenv("COLUMNS", "80")
    result = CliRunner().invoke(app, ["assure", str(cap)])
    lines = [line for line in result.output.splitlines() if line.startswith("Overall:")]
    assert len(lines) == 1, result.output
    return lines[0]


def test_the_headline_names_what_was_not_assessed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = _capsule(tmp_path)
    data = json.loads(
        CliRunner().invoke(app, ["assure", str(cap), "--format", "json"]).stdout
    )
    assert data["overall_status"] == "PASS" and data["not_assessed"]
    line = _overall_line(cap, monkeypatch)
    assert f"PASS for {data['pass_count']} of 10 checks" in line
    assert f"not assessed: {', '.join(data['not_assessed'])}" in line


def test_the_headline_stays_plain_when_every_check_was_assessed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    class _Always(checks.BaseCheck):
        check_id = "LLM02"
        category = "c"

        def run(self, capsule_dir: Path) -> AssuranceResult:
            return self._pass("ok")

    monkeypatch.setattr(checks, "ALL_CHECKS", [_Always()])
    monkeypatch.setattr("novafabric.assure.checker.ALL_CHECKS", [_Always()])
    line = _overall_line(_capsule(tmp_path), monkeypatch)
    assert line.startswith("Overall: PASS  (1 pass")
    assert "not assessed" not in line


def test_a_failing_headline_still_names_what_was_not_assessed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cap = _capsule(tmp_path, capsule__yaml=_manifest(duration_ms=3_600_000))
    line = _overall_line(cap, monkeypatch)
    assert line.startswith("Overall: FAIL")
    assert "not assessed: LLM01" in line


def test_a_report_that_assessed_nothing_is_not_worded_as_a_pass() -> None:
    line = _headline(_report(["SKIP"] * 10), "(0 pass)")
    assert "Nothing assessed" in line
    assert "PASS" not in line


def test_llm03_and_llm05_remain_proxy_passes_until_decided(tmp_path: Path) -> None:
    """Presence and applicability proxies ADR-0336 D1 did not name; pinned on purpose."""
    cap = _capsule(tmp_path, capsule__yaml=_manifest(tool_call_count=0), tool_calls__jsonl="")
    results = {c.check_id: c.run(cap) for c in checks.ALL_CHECKS if c.check_id in ("LLM03", "LLM05")}
    assert results["LLM03"].status == CheckStatus.PASS
    assert results["LLM05"].status == CheckStatus.PASS
    assert "not applicable" in results["LLM05"].message.lower()
