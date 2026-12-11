"""What evaluation report consumers conclude from thin or inverted evidence.

These tests describe today's behaviour and change none of it. A ``test_limit_*``
test records a conclusion the data does not justify; it should be updated, on
purpose, by whatever change closes that gap.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from novafabric.eval.experiment import (
    DatasetRef,
    Experiment,
    ExperimentTarget,
    ItemRun,
    ItemRunStatus,
    TargetKind,
    finalize_experiment,
)
from novafabric.eval.experiment_compare import ExperimentComparison, compare_experiments
from novafabric.eval.offline import run_contract, run_coverage, run_metamorphic
from novafabric.eval.scores import (
    SCORES_FILENAME,
    Score,
    ScoreSource,
    ScoreValueType,
    append_score,
)

CASES = json.loads(
    (Path(__file__).parents[1] / "fixtures/eval/evidence-aware/cases.json").read_text()
)["cases"]
_CARD = "sha256:" + "7" * 64
_DATASET = DatasetRef(
    name="ds", version="1", dataset_hash="sha256:" + "a" * 64, split_hash="sha256:" + "b" * 64
)


def _experiment(
    root: Path, metric: str, values: list[Any], config_digest: str | None = None
) -> Experiment:
    runs = []
    for number, value in enumerate(values):
        capsule = root / f"i{number}"
        capsule.mkdir(parents=True)
        run = {"item_id": f"i{number}", "capsule_ref": str(capsule)}
        if value == "error":
            runs.append(ItemRun(**run, status=ItemRunStatus.ERROR))
            continue
        ids = []
        if value is not None:
            score = Score(
                subject="sha256:" + hashlib.sha256(str(capsule).encode()).hexdigest(),
                name=metric,
                value=value,
                value_type=ScoreValueType.BOOLEAN
                if isinstance(value, bool)
                else ScoreValueType.NUMERIC,
                source=ScoreSource.CODE,
                evaluator_id="ev",
                eval_card_digest=_CARD,
            )
            append_score(capsule / SCORES_FILENAME, score)
            ids = [score.score_id]
        runs.append(ItemRun(**run, score_ids=ids))
    return finalize_experiment(
        Experiment(
            dataset_ref=_DATASET,
            target=ExperimentTarget(kind=TargetKind.AGENT, ref="agent@1.0"),
            runs=runs,
            aggregate=[],
            status="running",
            score_config_digest=config_digest,
            score_config_ref=f"{metric}@1" if config_digest else None,
        )
    )


def _compare(tmp_path: Path, name: str, **configs: str) -> ExperimentComparison:
    case = CASES[name]
    sides = [
        _experiment(tmp_path / side, case["metric"], case[side], configs.get(side))
        for side in ("baseline", "candidate")
    ]
    return compare_experiments(*sides, metric=case["metric"])


def _tree(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in sorted(root.rglob("*"))
        if p.is_file()
    }


@pytest.mark.parametrize("name", CASES)
def test_report_matches_the_hand_written_expectation(tmp_path: Path, name: str) -> None:
    comparison = _compare(tmp_path, name)
    expected = CASES[name]["expected"]
    assert comparison.significance["sprt"]["verdict"] == expected["verdict"]
    report = comparison.to_policy_regression_report()
    assert report["regression_detected"] is expected["regression_detected"]


@pytest.mark.parametrize("name", ["one_observation_failing", "missing_evidence"])
def test_limit_insufficient_evidence_reaches_the_gate_as_no_regression(
    tmp_path: Path, name: str
) -> None:
    """The gate input is one boolean; ``continue`` and ``accept_h0`` look alike to it."""
    comparison = _compare(tmp_path, name)
    assert comparison.to_policy_regression_report()["regression_detected"] is False
    assert comparison.exit_code == 0
    # The report itself still holds what is needed to tell them apart.
    assert comparison.significance["sprt"]["verdict"] == "continue"


def test_unmatched_items_stay_visible_in_the_report(tmp_path: Path) -> None:
    comparison = _compare(tmp_path, "missing_evidence")
    paired = [i for i in comparison.per_item if i.baseline is not None and i.candidate is not None]
    assert (len(paired), len(comparison.per_item)) == (1, 12)
    assert comparison.significance["candidate"]["n"] == 1


def test_limit_more_harm_is_accepted_as_healthy_for_a_boolean_metric(tmp_path: Path) -> None:
    """``true`` always means pass; nothing says that for ``is_harmful`` it means harm."""
    assert _compare(tmp_path, "inverted_boolean").significance["sprt"]["verdict"] == "accept_h0"


def test_limit_a_numeric_metric_never_blocks_in_either_direction(tmp_path: Path) -> None:
    comparison = _compare(tmp_path, "inverted_numeric")
    drift = comparison.significance["drift"]
    assert drift["detected"] is True and drift["mean_shift"] > 0.7  # the report shows the shift
    assert comparison.exit_code == 0
    assert comparison.to_policy_regression_report()["regression_detected"] is False


def test_limit_incompatible_score_configs_still_produce_a_gate_pass(tmp_path: Path) -> None:
    comparison = _compare(
        tmp_path, "positive", baseline="sha256:" + "1" * 64, candidate="sha256:" + "2" * 64
    )
    assert comparison.score_config is not None
    assert comparison.score_config.comparable is False  # said in the report ...
    report = comparison.to_policy_regression_report()
    assert report["regression_detected"] is False  # ... and not acted on
    assert report["score_config"]["comparable"] is False


def test_unpinned_configs_are_reported_as_unknown_not_equal(tmp_path: Path) -> None:
    comparison = _compare(tmp_path, "positive")
    assert comparison.score_config is not None
    assert comparison.score_config.comparable is None


def test_comparing_changes_no_capsule_file(tmp_path: Path) -> None:
    case = CASES["negative"]
    sides = [
        _experiment(tmp_path / side, case["metric"], case[side])
        for side in ("baseline", "candidate")
    ]
    before = _tree(tmp_path)
    compare_experiments(*sides, metric=case["metric"])
    assert _tree(tmp_path) == before


# ── offline evaluators ────────────────────────────────────────────────────────


def _capsule(root: Path, records: list[dict[str, Any]]) -> Path:
    root.mkdir()
    (root / "capsule.yaml").write_text("run_id: synthetic\n")
    (root / "tool-calls.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))
    return root


def _comparable_fields(score: Score) -> dict[str, Any]:
    return score.model_dump(mode="json", exclude={"score_id", "created_at", "subject"})


def test_limit_a_score_over_no_observations_looks_like_an_earned_one(tmp_path: Path) -> None:
    empty = _capsule(tmp_path / "empty", [])
    full = _capsule(tmp_path / "full", [{"tool_name": "search", "output": "ok"}])
    pairs = [
        (run_coverage(empty, []), run_coverage(full, ["search"])),
        (run_contract(empty, {"type": "string"}), run_contract(full, {"type": "string"})),
        (
            run_metamorphic(empty, [], lambda a, b: a == b),
            run_metamorphic(full, [(1, 1)], lambda a, b: a == b),
        ),
    ]
    for vacuous, earned in pairs:
        assert _comparable_fields(vacuous) == _comparable_fields(earned)
        assert vacuous.subject != earned.subject  # provenance of the subject is kept


def test_required_tools_that_never_ran_score_zero(tmp_path: Path) -> None:
    assert run_coverage(_capsule(tmp_path / "empty", []), ["search"]).value == 0.0


def test_limit_the_evaluator_digest_ignores_the_configuration(tmp_path: Path) -> None:
    """Two different contracts, two different declared tool sets: one identity each."""
    capsule = _capsule(tmp_path / "c", [{"tool_name": "search", "output": "ok"}])
    strict = run_contract(capsule, {"type": "integer"})
    lax = run_contract(capsule, {})
    assert (strict.value, lax.value) == (0.0, 1.0)
    assert strict.eval_card_digest == lax.eval_card_digest
    narrow = run_coverage(capsule, ["search"])
    wide = run_coverage(capsule, ["search", "write"])
    assert narrow.eval_card_digest == wide.eval_card_digest
