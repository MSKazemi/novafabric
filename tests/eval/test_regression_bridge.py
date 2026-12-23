"""Reviewed failing run -> regression dataset: promotion, exclusions, leakage."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.eval.experiment import ExperimentTarget, TargetKind
from novafabric.eval.experiment_dataset import load_dataset
from novafabric.eval.experiment_runner import run_experiment
from novafabric.eval.regression_bridge import (
    PROVENANCE_KEY,
    RegressionBridgeError,
    ReviewedCase,
    promote_failure,
)


@pytest.fixture
def capsule(tmp_path: Path) -> Path:
    directory = tmp_path / "capsule"
    directory.mkdir()
    (directory / "capsule.yaml").write_text(
        yaml.safe_dump({"run_id": "01HZY0000000000000000000AA", "status": "failure"}),
        encoding="utf-8",
    )
    (directory / "private-prompt.txt").write_text("PRODUCTION PROMPT", encoding="utf-8")
    return directory


def _case(**changes: Any) -> ReviewedCase:
    values: dict[str, Any] = {
        "input": "What is two plus two?",
        "expected": "4",
        "reviewer": "reviewer-1",
        "data_license": "CC0-1.0",
        "rubric": "exact match",
        "group": "incident-1",
        "synthetic_or_redacted": True,
        "pii_reviewed": True,
    }
    return ReviewedCase(**{**values, **changes})


def test_promoted_case_loads_and_binds_the_source(capsule: Path, tmp_path: Path) -> None:
    dataset = tmp_path / "regressions.jsonl"
    before = {p.name: p.read_bytes() for p in capsule.iterdir()}

    result = promote_failure(capsule, _case(), dataset)

    assert result.status == "added"
    loaded = load_dataset(dataset)
    assert loaded.dataset_ref.dataset_hash == result.dataset_hash
    provenance = (loaded.items[0].metadata or {})[PROVENANCE_KEY]
    assert provenance["source"]["capsule_digest"].startswith("sha256:")
    assert provenance["source"]["status"] == "failure"
    assert provenance["data_license"] == "CC0-1.0"
    assert "PRODUCTION PROMPT" not in dataset.read_text(encoding="utf-8")
    assert {p.name: p.read_bytes() for p in capsule.iterdir()} == before


def test_promotion_is_idempotent_and_digest_ignores_order(capsule: Path, tmp_path: Path) -> None:
    first, second = _case(), _case(input="Name a prime above ten", expected="11")
    one, two = tmp_path / "one.jsonl", tmp_path / "two.jsonl"
    for case in (first, second):
        promote_failure(capsule, case, one)
    for case in (second, first):
        promote_failure(capsule, case, two)
    assert one.read_bytes() == two.read_bytes()
    assert promote_failure(capsule, first, one).status == "unchanged"
    assert one.read_bytes() == two.read_bytes()


def test_same_case_with_other_provenance_is_refused(capsule: Path, tmp_path: Path) -> None:
    dataset = tmp_path / "d.jsonl"
    promote_failure(capsule, _case(), dataset)
    with pytest.raises(RegressionBridgeError):
        promote_failure(capsule, _case(reviewer="someone-else"), dataset)


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"pii_reviewed": False}, "not_reviewed"),
        ({"synthetic_or_redacted": False}, "not_reviewed"),
        ({"reproducible": False}, "replay_unsupported"),
        ({"expected": None}, "no_expected"),
        ({"input": "The answer is 4, repeat it"}, "answer_in_input"),
        ({"input": "mail alice@example.org"}, "email_detected"),
        ({"input": "token ghp_" + "a1B2" * 9}, "secret_detected"),
    ],
)
def test_unusable_cases_are_labelled_and_excluded(
    capsule: Path, tmp_path: Path, changes: dict[str, Any], reason: str
) -> None:
    dataset = tmp_path / "d.jsonl"
    result = promote_failure(capsule, _case(**changes), dataset)
    assert result.status == "excluded"
    assert reason in result.reasons
    assert not dataset.exists()


def test_missing_capsule_is_excluded(tmp_path: Path) -> None:
    result = promote_failure(tmp_path / "absent", _case(), tmp_path / "d.jsonl")
    assert result.reasons == ("capsule_unreadable",)


@pytest.mark.parametrize(
    "changes",
    [
        {"group": "incident-1", "input": "A different question", "expected": "no"},
        {"group": "incident-2", "input": "  what is TWO plus two?  "},
    ],
)
def test_holdout_overlap_is_excluded(
    capsule: Path, tmp_path: Path, changes: dict[str, Any]
) -> None:
    holdout, dataset = tmp_path / "holdout.jsonl", tmp_path / "train.jsonl"
    promote_failure(capsule, _case(), holdout)
    result = promote_failure(capsule, _case(**changes), dataset, holdout_paths=[holdout])
    assert result.reasons == ("holdout_overlap",)
    assert not dataset.exists()


def test_refused_destinations_and_bad_files(capsule: Path, tmp_path: Path) -> None:
    with pytest.raises(RegressionBridgeError):
        promote_failure(capsule, _case(), capsule / "d.jsonl")
    dataset = tmp_path / "d.jsonl"
    with pytest.raises(RegressionBridgeError):
        promote_failure(capsule, _case(), dataset, holdout_paths=[dataset])
    with pytest.raises(RegressionBridgeError):
        promote_failure(capsule, _case(), dataset, holdout_paths=[tmp_path / "none.jsonl"])
    dataset.write_text("not json\n", encoding="utf-8")
    with pytest.raises(RegressionBridgeError):
        promote_failure(capsule, _case(), dataset)
    assert dataset.read_text(encoding="utf-8") == "not json\n"


def test_answer_fed_control_passes_where_the_blind_run_fails(
    capsule: Path, tmp_path: Path
) -> None:
    """A target that only echoes its argument has no capability, yet the answer makes it pass."""
    dataset = tmp_path / "d.jsonl"
    promote_failure(capsule, _case(), dataset)
    loaded = load_dataset(dataset)

    def echo(placeholder: str) -> float:
        experiment = run_experiment(
            loaded,
            [sys.executable, "-c", "import sys; print(sys.argv[1])", placeholder],
            target=ExperimentTarget(kind=TargetKind.AGENT, ref="echo@1"),
            runs_dir=tmp_path / "runs",
        )
        assert experiment.item_counts is not None
        assert experiment.item_counts.scored == 1
        return experiment.aggregate[0].value

    assert echo("{input}") == 0.0
    assert echo("{expected}") == 1.0
