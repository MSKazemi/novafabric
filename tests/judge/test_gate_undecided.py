"""A judgment nobody could decide must not pass either judge gate."""

from __future__ import annotations

import json
import shutil
import subprocess
from importlib.resources import files
from pathlib import Path

import pytest

from novafabric.judge.framework import JudgeFramework, aggregate_judgments
from novafabric.judge.models import JudgeResult
from novafabric.judge.opa_adapter import judgment_to_rego_input


def _result(verdict: str) -> JudgeResult:
    return JudgeResult(
        judge_id="j",
        judge_type="rule",
        verdict=verdict,  # type: ignore[arg-type]
        score=0.5,
        rationale="r",
        criteria="c",
        actual_output="a",
    )


class _BrokenJudge:
    def judge(self, actual: str, expected: str | None = None) -> JudgeResult:
        raise RuntimeError("endpoint unreachable")


@pytest.mark.parametrize("judges", [1, 2, 0])
def test_framework_gate_refuses_when_no_judge_reached_a_verdict(judges: int) -> None:
    framework = JudgeFramework([_BrokenJudge() for _ in range(judges)])
    assert framework.check_kappa_gate(framework.evaluate("out")) is False


@pytest.mark.parametrize("verdict", ["pass", "fail"])
def test_framework_gate_still_passes_one_decided_judge(verdict: str) -> None:
    judgment = aggregate_judgments([_result(verdict)])
    assert JudgeFramework([]).check_kappa_gate(judgment) is True


def test_rego_input_carries_raw_agreement() -> None:
    split = aggregate_judgments([_result(v) for v in ("pass", "pass", "fail")])
    assert judgment_to_rego_input(split)["judgment"]["raw_agreement"] == pytest.approx(1 / 3)


@pytest.mark.skipif(shutil.which("opa") is None, reason="opa binary not installed")
@pytest.mark.parametrize(
    ("verdicts", "denied"),
    [
        (["pass"], False),
        (["pass", "pass"], False),
        (["uncertain", "uncertain"], True),
        ([], True),
        (["pass", "fail"], True),
        (["pass", "pass", "fail"], True),
    ],
)
def test_rego_policy_decisions(verdicts: list[str], denied: bool, tmp_path: Path) -> None:
    judgment = aggregate_judgments([_result(v) for v in verdicts])
    input_file = tmp_path / "input.json"
    input_file.write_text(json.dumps(judgment_to_rego_input(judgment)), encoding="utf-8")
    policy = files("novafabric.judge") / "policies" / "judge_gate.rego"
    done = subprocess.run(
        [
            "opa",
            "eval",
            "--format=json",
            "--data",
            str(policy),
            "--input",
            str(input_file),
            "data.novafabric.judge.deny",
        ],
        capture_output=True,
        text=True,
        timeout=60,
        check=True,
    )
    reasons = json.loads(done.stdout)["result"][0]["expressions"][0]["value"]
    assert bool(reasons) is denied, reasons
