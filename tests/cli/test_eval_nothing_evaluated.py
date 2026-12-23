"""Eval commands fail closed when nothing, or only part of the set, was evaluated."""

from __future__ import annotations

import sys
from datetime import datetime, timezone
from pathlib import Path

from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.eval.experiment import load_experiment
from novafabric.eval.experiment_compare import compare_experiments
from novafabric.evals._metric_checks import metric_problem
from novafabric.evals.result import EvalResult, Metric
from novafabric.judge.framework import aggregate_judgments
from novafabric.judge.models import JudgeResult

runner = CliRunner()


def test_offline_contract_over_no_records_exits_2(tmp_path: Path) -> None:
    (tmp_path / "capsule.yaml").write_text("run_id: 01HXAY7M5JZ8R7K4P9DPBYK2WX\n")
    schema = tmp_path / "schema.json"
    schema.write_text('{"type": "object"}')
    args = ["eval", "offline", "--capsule", str(tmp_path), "--check", "contract",
            "--schema", str(schema), "--emit-score"]

    empty = runner.invoke(app, args)
    assert empty.exit_code == 2, empty.output
    assert not (tmp_path / "scores.jsonl").exists()

    (tmp_path / "tool-calls.jsonl").write_text('{"output": {}}\n')
    assert runner.invoke(app, args).exit_code == 0


def _experiment(tmp_path: Path, code: str, *extra: str) -> int:
    dataset = tmp_path / "items.jsonl"
    dataset.write_text(
        "".join(f'{{"item_id":"i{n}","input":"{n}","expected":"{n}"}}\n' for n in range(2))
    )
    return runner.invoke(
        app,
        ["experiment", "run", "--dataset", str(dataset), "--target", "a@1",
         "--runs-dir", str(tmp_path / "runs"), "--experiments-dir", str(tmp_path / "exp"),
         *extra, "--", sys.executable, "-c", code, "{input}"],
    ).exit_code


_PASS = "import sys; print(sys.argv[1])"


def test_experiment_with_every_item_errored_exits_2(tmp_path: Path) -> None:
    assert _experiment(tmp_path, _PASS) == 0
    assert _experiment(tmp_path, "raise SystemExit(1)") == 2


def test_candidate_that_crashes_on_a_baseline_item_does_not_clear_the_gate(
    tmp_path: Path,
) -> None:
    out = tmp_path / "base.json"
    assert _experiment(tmp_path, _PASS, "--out", str(out)) == 0
    assert _experiment(tmp_path, _PASS, "--baseline", str(out)) == 0
    crash_one = "import sys; v = sys.argv[1]; print(v) if v == '0' else sys.exit(1)"
    assert _experiment(tmp_path, crash_one, "--baseline", str(out)) == 3


def test_experiment_record_and_policy_input_agree_with_the_exit_code(tmp_path: Path) -> None:
    out, cand = tmp_path / "base.json", tmp_path / "cand.json"
    assert _experiment(tmp_path, _PASS, "--out", str(out)) == 0
    crash_one = "import sys; v = sys.argv[1]; print(v) if v == '0' else sys.exit(1)"
    assert _experiment(tmp_path, crash_one, "--out", str(cand)) == 2  # no --baseline

    base, lost = load_experiment(str(out)), load_experiment(str(cand))
    good = compare_experiments(base, base, metric="exact_match")
    assert (good.exit_code, good.unscored_item_ids) == (0, [])
    assert "unscored_item_ids" not in good.model_dump(mode="json")
    bad = compare_experiments(base, lost, metric="exact_match")
    assert (bad.exit_code, bad.unscored_item_ids) == (3, ["i1"])
    assert bad.model_dump(mode="json")["unscored_item_ids"] == ["i1"]
    assert bad.to_policy_regression_report()["regression_detected"] is True


def test_experiment_without_expected_values_exits_2(tmp_path: Path) -> None:
    dataset = tmp_path / "items.jsonl"
    dataset.write_text('{"item_id":"i0","input":"0"}\n')
    done = runner.invoke(
        app,
        ["experiment", "run", "--dataset", str(dataset), "--target", "a@1",
         "--runs-dir", str(tmp_path / "runs"), "--experiments-dir", str(tmp_path / "exp"),
         "--", sys.executable, "-c", "pass"],
    )
    assert done.exit_code == 2, done.output


def test_one_judge_cannot_pass_for_judges_that_raised() -> None:
    def judged(verdict: str, score: float | None) -> JudgeResult:
        return JudgeResult(
            judge_id="j", judge_type="rule", verdict=verdict, score=score,  # type: ignore[arg-type]
            rationale="r", criteria="c", actual_output="a",
        )

    passed, raised = judged("pass", 1.0), judged("uncertain", None)
    assert aggregate_judgments([passed, raised]).consensus_verdict == "uncertain"
    assert aggregate_judgments([passed, raised, raised]).consensus_verdict == "uncertain"
    assert aggregate_judgments([passed, passed, raised]).consensus_verdict == "pass"


def test_server_and_cli_share_the_metric_check() -> None:
    def result(value: float) -> EvalResult:
        return EvalResult(
            suite_id="s", suite_version="1", oci_digest="", capsule_id="c", passed=True,
            run_at=datetime.now(timezone.utc),
            metrics=[Metric(name="m", value=value, unit="score", threshold=1.0, passed=True)],
        )

    assert metric_problem(result(1.0)) is None
    assert "m" in (metric_problem(result(0.0)) or "")
