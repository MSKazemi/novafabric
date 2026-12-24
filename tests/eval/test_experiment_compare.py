"""A/B experiment comparison + gate delegation (ADR-0120 D3/D4).

Synthetic capsule dirs (a ``scores.jsonl`` each) keep these fast — the verdict
must come verbatim from the shipped ADR-0080 ``significance_diff``, the exit
code must follow its contract (3 on ``ACCEPT_H1``), mismatched datasets and
boolean/numeric disagreements must hard-error, and unmatched/errored items must
stay out of the SPRT sequences. Also covers the Rego-gate input shape
(``PolicyResource.regression_report``).
"""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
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
from novafabric.eval.experiment_compare import (
    DatasetMismatchError,
    DuplicateItemError,
    MetricTypeMismatchError,
    NoPairedObservationsError,
    ScoreEvidenceMissingError,
    compare_experiments,
)
from novafabric.eval.scores import (
    SCORES_FILENAME,
    Score,
    ScoreSource,
    ScoreValueType,
    append_score,
)
from novafabric.policy._models import PolicyResource

_DIGEST = "sha256:" + "7" * 64
_DATASET = DatasetRef(
    name="ds", version="1", dataset_hash="sha256:" + "a" * 64, split_hash="sha256:" + "b" * 64
)
_TARGET = ExperimentTarget(kind=TargetKind.AGENT, ref="agent@1.0")
_SCHEMA = Path(__file__).parents[2] / "schemas" / "experiment-comparison.schema.json"


def _make_experiment(
    tmp_path: Path,
    tag: str,
    items: dict[str, object],
    *,
    metric: str = "exact_match",
    dataset: DatasetRef = _DATASET,
) -> Experiment:
    """Build a finalized experiment whose items carry the given metric values.

    Values: ``True``/``False`` (boolean score), a float (numeric score),
    ``None`` (ok item, no scores), or ``"error"`` (errored item).
    """
    runs: list[ItemRun] = []
    for item_id, value in items.items():
        capsule_dir = tmp_path / tag / item_id
        capsule_dir.mkdir(parents=True)
        if value == "error":
            runs.append(
                ItemRun(
                    item_id=item_id,
                    capsule_ref=str(capsule_dir),
                    status=ItemRunStatus.ERROR,
                )
            )
            continue
        score_ids: list[str] = []
        if value is not None:
            value_type = (
                ScoreValueType.BOOLEAN if isinstance(value, bool) else ScoreValueType.NUMERIC
            )
            if isinstance(value, str):
                value_type = ScoreValueType.CATEGORICAL
            score = Score(
                subject=_DIGEST,
                name=metric,
                value=value,
                value_type=value_type,
                source=ScoreSource.CODE,
                evaluator_id="ev",
                eval_card_digest=_DIGEST,
            )
            append_score(capsule_dir / SCORES_FILENAME, score)
            score_ids.append(score.score_id)
        runs.append(ItemRun(item_id=item_id, capsule_ref=str(capsule_dir), score_ids=score_ids))
    return finalize_experiment(
        Experiment(
            dataset_ref=dataset, target=_TARGET, runs=runs, aggregate=[], status="running"
        )
    )


def test_regression_detected_exit_3(tmp_path: Path) -> None:
    items = {f"i{k}": True for k in range(5)}
    baseline = _make_experiment(tmp_path, "base", items)
    candidate = _make_experiment(tmp_path, "cand", dict.fromkeys(items, False))
    comparison = compare_experiments(baseline, candidate, metric="exact_match")
    assert comparison.significance["sprt"]["verdict"] == "accept_h1"
    assert comparison.exit_code == 3
    assert comparison.is_regression()
    assert all(item.changed for item in comparison.per_item)


def test_no_change_exit_0(tmp_path: Path) -> None:
    items = {f"i{k}": True for k in range(12)}
    baseline = _make_experiment(tmp_path, "base", items)
    candidate = _make_experiment(tmp_path, "cand", items)
    comparison = compare_experiments(baseline, candidate, metric="exact_match")
    assert comparison.significance["sprt"]["verdict"] == "accept_h0"
    assert comparison.exit_code == 0
    assert not any(item.changed for item in comparison.per_item)


def test_improvement_exit_0(tmp_path: Path) -> None:
    items = {f"i{k}": False for k in range(12)}
    baseline = _make_experiment(tmp_path, "base", items)
    candidate = _make_experiment(tmp_path, "cand", dict.fromkeys(items, True))
    comparison = compare_experiments(baseline, candidate, metric="exact_match")
    assert comparison.exit_code == 0
    assert not comparison.is_regression()
    assert all(item.changed for item in comparison.per_item)


def test_dataset_mismatch_is_a_hard_error(tmp_path: Path) -> None:
    other = DatasetRef(
        name="ds",
        version="2",
        dataset_hash="sha256:" + "c" * 64,
        split_hash="sha256:" + "d" * 64,
    )
    baseline = _make_experiment(tmp_path, "base", {"a": True})
    candidate = _make_experiment(tmp_path, "cand", {"a": True}, dataset=other)
    with pytest.raises(DatasetMismatchError):
        compare_experiments(baseline, candidate, metric="exact_match")


def test_boolean_numeric_mismatch_across_sides_errors(tmp_path: Path) -> None:
    baseline = _make_experiment(tmp_path, "base", {"a": True, "b": False})
    candidate = _make_experiment(tmp_path, "cand", {"a": 0.5, "b": 0.7})
    with pytest.raises(MetricTypeMismatchError, match="boolean.*numeric"):
        compare_experiments(baseline, candidate, metric="exact_match")


def test_categorical_metric_not_comparable(tmp_path: Path) -> None:
    baseline = _make_experiment(tmp_path, "base", {"a": "good"})
    candidate = _make_experiment(tmp_path, "cand", {"a": "bad"})
    with pytest.raises(MetricTypeMismatchError, match="categorical"):
        compare_experiments(baseline, candidate, metric="exact_match")


def test_unmatched_and_errored_items_excluded_from_sprt(tmp_path: Path) -> None:
    baseline = _make_experiment(
        tmp_path,
        "base",
        {"a": True, "b": True, "only-base": True, "err": True, "noscore": True},
    )
    candidate = _make_experiment(
        tmp_path,
        "cand",
        {"a": True, "b": False, "err": "error", "noscore": None, "only-cand": True},
    )
    comparison = compare_experiments(baseline, candidate, metric="exact_match")
    per_item = {item.item_id: item for item in comparison.per_item}
    assert set(per_item) == {"a", "b", "only-base", "err", "noscore", "only-cand"}
    # only the two paired items enter the Bernoulli sequences
    assert comparison.significance["baseline"]["n"] == 2
    assert comparison.significance["candidate"]["n"] == 2
    for unmatched in ("only-base", "err", "noscore", "only-cand"):
        item = per_item[unmatched]
        assert item.baseline is None or item.candidate is None
        assert item.changed is False


def test_numeric_metric_uses_drift_block(tmp_path: Path) -> None:
    base_values = {f"i{k}": 1.0 + 0.1 * k for k in range(4)}
    baseline = _make_experiment(tmp_path, "base", base_values, metric="latency")
    candidate = _make_experiment(
        tmp_path, "cand", {k: v + 5.0 for k, v in base_values.items()}, metric="latency"
    )
    comparison = compare_experiments(baseline, candidate, metric="latency")
    # SPRT ran over empty boolean sequences -> inconclusive, never a regression
    assert comparison.significance["sprt"]["verdict"] == "continue"
    assert comparison.exit_code == 0
    drift = comparison.significance["drift"]
    assert drift["detected"] is True  # drift != regression: reported separately
    assert comparison.significance["numeric"]["candidate_mean"] > 5.0
    assert all(item.changed for item in comparison.per_item)


# ── review eval-adapters-query-05: no evidence is not "no regression" ─────────


def test_a_metric_no_item_carries_is_an_error_not_a_pass(tmp_path: Path) -> None:
    """A typo'd --metric gave an empty SPRT, verdict CONTINUE, exit 0 — while the
    candidate failed every item."""
    items = {f"i{k}": True for k in range(5)}
    baseline = _make_experiment(tmp_path, "base", items)
    candidate = _make_experiment(tmp_path, "cand", dict.fromkeys(items, False))
    with pytest.raises(NoPairedObservationsError, match="exact_mtach"):
        compare_experiments(baseline, candidate, metric="exact_mtach")


def test_a_metric_only_one_side_recorded_is_an_error(tmp_path: Path) -> None:
    baseline = _make_experiment(tmp_path, "base", {"a": True, "b": True})
    candidate = _make_experiment(tmp_path, "cand", {"a": None, "b": None})
    with pytest.raises(NoPairedObservationsError, match="no item"):
        compare_experiments(baseline, candidate, metric="exact_match")


def test_a_numeric_metric_with_no_pairs_is_an_error(tmp_path: Path) -> None:
    baseline = _make_experiment(tmp_path, "base", {"a": 1.0}, metric="latency")
    candidate = _make_experiment(tmp_path, "cand", {"b": 2.0}, metric="latency")
    with pytest.raises(NoPairedObservationsError):
        compare_experiments(baseline, candidate, metric="latency")


def test_comparison_matches_graduated_schema(tmp_path: Path) -> None:
    baseline = _make_experiment(tmp_path, "base", {"a": True, "b": False})
    candidate = _make_experiment(tmp_path, "cand", {"a": True, "b": True})
    comparison = compare_experiments(baseline, candidate, metric="exact_match")
    schema = json.loads(_SCHEMA.read_text())
    validator = jsonschema.Draft202012Validator(
        schema, format_checker=jsonschema.FormatChecker()
    )
    document = comparison.model_dump(mode="json")
    errors = list(validator.iter_errors(document))
    assert errors == [], [e.message for e in errors]


def test_gate_input_shape_feeds_policy_resource(tmp_path: Path) -> None:
    """D4: the comparison drops into PolicyResource.regression_report unchanged."""
    items = {f"i{k}": True for k in range(5)}
    baseline = _make_experiment(tmp_path, "base", items)
    candidate = _make_experiment(tmp_path, "cand", dict.fromkeys(items, False))
    comparison = compare_experiments(baseline, candidate, metric="exact_match")

    report = comparison.to_policy_regression_report()
    # the default Rego regression gate reads regression_report.regression_detected
    assert report["regression_detected"] is True
    resource = PolicyResource(kind="asset", ref="agent@1.0", regression_report=report)
    assert resource.regression_report is not None
    assert resource.regression_report["regression_detected"] is True
    assert resource.regression_report["significance"]["sprt"]["verdict"] == "accept_h1"

    improved = compare_experiments(baseline, baseline, metric="exact_match")
    assert improved.to_policy_regression_report()["regression_detected"] is False


def test_a_corrected_score_is_compared_by_its_correction(tmp_path: Path) -> None:
    """Review eval-adapters-query-09: a correction appended after the run (it is not in
    the run's score_ids) must still replace the original it supersedes."""
    items = {f"i{k}": True for k in range(5)}
    baseline = _make_experiment(tmp_path, "base", items)
    candidate = _make_experiment(tmp_path, "cand", dict.fromkeys(items, False))
    assert compare_experiments(baseline, candidate, metric="exact_match").exit_code == 3
    for run in candidate.runs:  # a reviewer corrects every candidate verdict to pass
        capsule = Path(run.capsule_ref)
        (original,) = run.score_ids
        append_score(
            capsule / SCORES_FILENAME,
            Score(
                subject=_DIGEST,
                subject_kind="capsule",
                name="exact_match",
                value=True,
                value_type=ScoreValueType.BOOLEAN,
                source=ScoreSource.HUMAN,
                evaluator_id="reviewer",
                eval_card_digest=_DIGEST,
                supersedes=original,
            ),
        )
    comparison = compare_experiments(baseline, candidate, metric="exact_match")
    assert comparison.exit_code == 0
    assert all(item.candidate == 1.0 for item in comparison.per_item)


# ── a recorded score that is gone is lost evidence, not an unscored item ─────


def _regressing_pair(tmp_path: Path) -> tuple[Experiment, Experiment]:
    """Baseline passes all 10 items; the candidate fails the first 8."""
    items = [f"i{k}" for k in range(10)]
    baseline = _make_experiment(tmp_path, "base", dict.fromkeys(items, True))
    candidate = _make_experiment(
        tmp_path, "cand", {item: k >= 8 for k, item in enumerate(items)}
    )
    return baseline, candidate


def test_deleted_baseline_capsules_are_an_error_not_a_pass(tmp_path: Path) -> None:
    """The items a deleted capsule held were dropped from the pairs, and the gate
    judged the two candidate passes that were left: CONTINUE, exit 0."""
    import shutil

    baseline, candidate = _regressing_pair(tmp_path)
    assert compare_experiments(baseline, candidate, metric="exact_match").exit_code == 3
    for run in baseline.runs[:8]:  # e.g. a retention sweep removed these capsules
        shutil.rmtree(run.capsule_ref)
    with pytest.raises(ScoreEvidenceMissingError, match=r"item 'i0'.*does not hold them"):
        compare_experiments(baseline, candidate, metric="exact_match")


def test_a_replaced_score_log_is_an_error(tmp_path: Path) -> None:
    baseline, candidate = _regressing_pair(tmp_path)
    run = candidate.runs[3]
    log = Path(run.capsule_ref) / SCORES_FILENAME
    log.write_text(  # same metric, but not the record the experiment names
        Score(
            subject=_DIGEST,
            name="exact_match",
            value=True,
            value_type=ScoreValueType.BOOLEAN,
            source=ScoreSource.CODE,
            evaluator_id="ev",
            eval_card_digest=_DIGEST,
        ).model_dump_json()
        + "\n"
    )
    with pytest.raises(ScoreEvidenceMissingError, match=run.score_ids[0]):
        compare_experiments(baseline, candidate, metric="exact_match")


def test_an_unreadable_score_log_is_an_error(tmp_path: Path) -> None:
    baseline, candidate = _regressing_pair(tmp_path)
    log = Path(baseline.runs[0].capsule_ref) / SCORES_FILENAME
    moved = tmp_path / "elsewhere.jsonl"
    log.rename(moved)
    log.symlink_to(moved)  # a capsule member is never read through a link
    with pytest.raises(ScoreEvidenceMissingError, match="cannot be read"):
        compare_experiments(baseline, candidate, metric="exact_match")


def test_intact_evidence_still_compares_and_unscored_items_stay_unmatched(
    tmp_path: Path,
) -> None:
    baseline = _make_experiment(tmp_path, "base", {"a": True, "b": True, "c": None})
    candidate = _make_experiment(tmp_path, "cand", {"a": True, "b": True, "c": None})
    comparison = compare_experiments(baseline, candidate, metric="exact_match")
    assert comparison.exit_code == 0
    per_item = {item.item_id: item for item in comparison.per_item}
    assert per_item["c"].baseline is None and per_item["c"].candidate is None


def test_cli_compare_exits_2_on_missing_score_evidence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil

    from _help_assert import strip_ansi
    from typer.testing import CliRunner

    from novafabric.cli.main import app
    from novafabric.eval.experiment import save_experiment

    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nfhome"))
    baseline, candidate = _regressing_pair(tmp_path)
    store = tmp_path / "exps"
    save_experiment(baseline, store)
    save_experiment(candidate, store)
    for run in baseline.runs[:8]:
        shutil.rmtree(run.capsule_ref)
    result = CliRunner().invoke(
        app,
        [
            "experiment",
            "compare",
            baseline.experiment_id,
            candidate.experiment_id,
            "--experiments-dir",
            str(store),
        ],
    )
    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 2
    assert "does not hold them" in " ".join(strip_ansi(result.output).split())


@pytest.mark.parametrize("reverse", [False, True])
def test_item_order_does_not_change_the_verdict(tmp_path: Path, reverse: bool) -> None:
    # Stopping early would read accept_h1 failures first and continue passes first.
    outcomes = [False] * 4 + [True] * 6
    if reverse:
        outcomes.reverse()
    items = {f"i{k}": value for k, value in enumerate(outcomes)}
    baseline = _make_experiment(tmp_path, "base", dict.fromkeys(items, True))
    candidate = _make_experiment(tmp_path, "cand", items)
    comparison = compare_experiments(baseline, candidate, metric="exact_match")
    assert comparison.significance["sprt"]["verdict"] == "continue"
    assert comparison.exit_code == 0


def test_a_repeated_item_id_is_refused(tmp_path: Path) -> None:
    """The last run must not overwrite an earlier failure of the same item."""
    baseline = _make_experiment(tmp_path, "base", {"a": True})
    failed = _make_experiment(tmp_path, "failed", {"a": False})
    passed = _make_experiment(tmp_path, "passed", {"a": True})
    candidate = passed.model_copy(update={"runs": [*failed.runs, *passed.runs]})
    with pytest.raises(DuplicateItemError, match="'a'"):
        compare_experiments(baseline, candidate, metric="exact_match")
    with pytest.raises(DuplicateItemError):
        compare_experiments(candidate, baseline, metric="exact_match")
    assert compare_experiments(baseline, passed, metric="exact_match").exit_code == 0


@pytest.mark.parametrize(
    ("n", "drift"), [(5, "drift: detected"), (1, "drift: not tested")]
)
def test_cli_numeric_comparison_prints_the_shift_not_a_pass(
    tmp_path: Path, n: int, drift: str
) -> None:
    from _help_assert import strip_ansi
    from typer.testing import CliRunner

    from novafabric.cli.main import app
    from novafabric.eval.experiment import save_experiment

    store = tmp_path / "exps"
    ids = [f"i{k}" for k in range(n)]
    baseline = _make_experiment(tmp_path, "base", dict.fromkeys(ids, 0.9), metric="f1")
    candidate = _make_experiment(tmp_path, "cand", dict.fromkeys(ids, 0.1), metric="f1")
    save_experiment(baseline, store)
    save_experiment(candidate, store)
    result = CliRunner().invoke(
        app,
        ["experiment", "compare", baseline.experiment_id, candidate.experiment_id,
         "--metric", "f1", "--experiments-dir", str(store)],
    )
    output = " ".join(strip_ansi(result.output).split())
    assert result.exit_code == 0, output  # a numeric shift is reported, not gated
    assert "mean: 0.9 -> 0.1 (shift -0.8" in output
    assert drift in output
    assert "SPRT verdict: not applied" in output
    assert "continue" not in output
