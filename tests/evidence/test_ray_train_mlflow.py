"""A Train run's worker capsules beside the MLflow receipts and model versions that name them.

A stand-in for ``ray.train``; MLflow is never imported and no server is asked.
"""
from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any

import pytest

from novafabric.adapters.ray_train import capture_train_worker, record_model
from novafabric.evidence.ray_train_mlflow import reconcile_train_mlflow
from novafabric.interop.mlflow_link import MlflowLinkReceipt, link_run
from novafabric.interop.mlflow_registry import record_registered_model
from novafabric.interop.mlflow_scores import ScoreEntry, ScoreReceipt
from novafabric.interop.mlflow_sync import MlflowPublishReceipt, publish_run
from novafabric.provenance.model_provenance import RegisteredModelRef

RUN_A, RUN_B = "a" * 32, "b" * 32


@pytest.fixture(autouse=True)
def no_mlflow(monkeypatch: pytest.MonkeyPatch) -> None:
    """``import mlflow`` fails: reconciliation needs only the saved receipts."""
    monkeypatch.setitem(sys.modules, "mlflow", None)


@pytest.fixture
def worker(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[..., Path]:
    store = tmp_path / "store"

    def run(rank: int, body: Callable[[], object] = lambda: None) -> Path:
        module = ModuleType("ray.train")
        module.get_context = lambda: SimpleNamespace(  # type: ignore[attr-defined]
            get_world_rank=lambda: rank, get_world_size=lambda: 2,
            get_experiment_name=lambda: "exp",
        )
        monkeypatch.setitem(sys.modules, "ray", ModuleType("ray"))
        monkeypatch.setitem(sys.modules, "ray.train", module)
        before = set(store.glob("*"))
        capture_train_worker("train", data_dir=store)(lambda: body())()
        (made,) = set(store.glob("*")) - before
        return made

    return run


def _link(capsule: Path, run_id: str, status: str = "published") -> MlflowLinkReceipt:
    return link_run(capsule, run_id).model_copy(update={"status": status})


def _publish(capsule: Path, run_id: str | None, status: str = "published") -> MlflowPublishReceipt:
    preview = publish_run(capsule, experiment_id="7")
    return preview.model_copy(update={"status": status, "mlflow_run_id": run_id})


def _score(capsule: Path, *names: str, **changes: Any) -> ScoreReceipt:
    link = link_run(capsule, RUN_A)
    entries = tuple(
        ScoreEntry(
            assessment_id=f"a-{name}", name=name, span_id=None, source_type="CODE",
            scorer="s", scorer_version="1", value=True, value_digest=None,
            error=name.startswith("failed"), valid=not name.startswith("overridden"),
            fingerprint=None,
        )
        for name in names
    )
    return ScoreReceipt(
        mlflow_trace_id="tr-1", capsule_run_id=link.capsule_run_id,
        capsule_digest=link.capsule_digest, seal_status="absent", dataset="unknown",
        dataset_revision="unknown", dataset_split="unknown", scores=entries,
        created_at=link.created_at,
    ).model_copy(update=changes)


def _version(capsule: Path, version: str) -> None:
    record_registered_model(capsule, RegisteredModelRef(
        registry="mlflow", name="base", version=version, resolved_at="2026-12-30T00:00:00Z",
    ))


def test_receipts_are_tied_to_the_worker_whose_capsule_they_name(
    worker: Callable[..., Path]
) -> None:
    first, second = worker(0), worker(1)

    report = reconcile_train_mlflow(
        [first, second],
        links=[_link(first, RUN_A), _link(second, RUN_A, "already_linked")],
        publishes=[_publish(second, RUN_B)],
        scores=[_score(first, "accuracy", "failed_judge", "overridden_old")],
    )

    one, two = sorted(report.workers, key=lambda w: w.run_id != first.name)
    assert [(link.mlflow_run_id, link.basis, link.experiment_id) for link in one.links] == [
        (RUN_A, "tagged", None)
    ]
    assert [(link.mlflow_run_id, link.basis, link.experiment_id) for link in two.links] == [
        (RUN_A, "tagged", None), (RUN_B, "tagged", "7")
    ]
    assert (one.score_names, one.trace_ids) == (["accuracy"], ["tr-1"])
    assert report.mlflow_run_ids == [RUN_A, RUN_B]
    assert report.experiment_ids == ["7"]
    assert report.without_mlflow == report.stale == []
    assert report.unmatched_receipts == 0


def test_without_mlflow_nothing_is_guessed(worker: Callable[..., Path]) -> None:
    first, second = worker(0), worker(1)

    report = reconcile_train_mlflow([first, second])

    assert report.without_mlflow == sorted([first.name, second.name])
    assert report.mlflow_run_ids == report.experiment_ids == []
    assert report.model_version_conflicts == []


def test_a_receipt_that_wrote_nothing_is_only_the_callers_statement(
    worker: Callable[..., Path]
) -> None:
    capsule = worker(0)

    report = reconcile_train_mlflow(
        [capsule], links=[_link(capsule, RUN_A, "local_only")],
        publishes=[_publish(capsule, None, "local_only")],
    )

    assert [(link.mlflow_run_id, link.basis) for link in report.workers[0].links] == [
        (RUN_A, "declared")
    ]


@pytest.mark.parametrize(
    "status", ["conflict", "run_unavailable", "run_deleted", "write_failed", "readback_mismatch"]
)
def test_a_link_that_failed_links_nothing(worker: Callable[..., Path], status: str) -> None:
    capsule = worker(0)

    report = reconcile_train_mlflow([capsule], links=[_link(capsule, RUN_A, status)])

    assert report.workers[0].links == [] and report.workers[0].failed_receipts == 1
    assert report.without_mlflow == [capsule.name]


def test_a_receipt_for_another_state_of_the_capsule_is_stale(
    worker: Callable[..., Path]
) -> None:
    capsule = worker(0)
    link, score = _link(capsule, RUN_A), _score(capsule, "accuracy")
    _version(capsule, "3")  # rewrites capsule.yaml, so the digest is another one

    report = reconcile_train_mlflow([capsule], links=[link], scores=[score])

    (only,) = report.workers
    assert (only.links, only.score_names, only.stale_receipts) == ([], [], 2)
    assert only.model_versions == ["base/3"]
    assert report.stale == [capsule.name]
    assert report.without_mlflow == []


@pytest.mark.parametrize("how", ["registry", "ref"])
def test_workers_with_two_versions_of_one_model_are_named(
    worker: Callable[..., Path], how: str
) -> None:
    if how == "ref":
        first = worker(0, lambda: record_model(ref="models:/base/3"))
        second = worker(1, lambda: record_model(ref="models:/base/4"))
    else:
        first, second = worker(0, lambda: record_model(ref="models:/base/3")), worker(1)
        _version(second, "4")

    report = reconcile_train_mlflow([first, second])

    assert report.model_version_conflicts == ["base"]
    assert sorted(v for w in report.workers for v in w.model_versions) == ["base/3", "base/4"]
    assert report.without_mlflow == []


def test_what_names_no_given_capsule_is_counted_not_used(
    worker: Callable[..., Path], tmp_path: Path
) -> None:
    first, second = worker(0), worker(1)
    (tmp_path / "empty").mkdir()

    report = reconcile_train_mlflow(
        [first, tmp_path / "empty"], links=[_link(second, RUN_A)], scores=[_score(second, "x")]
    )

    assert report.unmatched_receipts == 2
    assert [w.run_id for w in report.workers] == [first.name]
    assert [r.name for r in report.rejected] == ["empty"]
