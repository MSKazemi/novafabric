"""A Ray Train run's worker capsules beside what MLflow receipts say about them (experimental).

:func:`reconcile_train_mlflow` reads the capsules of one run, as
:mod:`~novafabric.evidence.ray_train_workers` does, and receipts you saved with
:mod:`novafabric.interop.mlflow_link`, :mod:`~novafabric.interop.mlflow_sync` and
:mod:`~novafabric.interop.mlflow_scores`. It puts beside each worker the MLflow runs,
experiments and scores whose receipts name that capsule, and the model versions the capsule
names. Nothing is written, no server is asked and ``mlflow`` is not imported.

A receipt is a file, not a signature, and it is not checked against a server here: what it
says is what whoever saved it recorded. It counts only while the capsule still has the digest
the receipt names; otherwise it is ``stale``. A worker with nothing is listed in
``without_mlflow``: that says no receipt and no model version was given, not that MLflow was
not used.
"""
from __future__ import annotations

import logging
import re
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from novafabric.evidence.ray_attempts import (
    DamagedCopy,
    RayConflict,
    RayRejected,
    RejectionReason,
    collect_deliveries,
    read_finished_capsule,
)
from novafabric.evidence.ray_train_workers import EXTENSION_KEY
from novafabric.interop.mlflow_link import (
    MlflowLinkError,
    MlflowLinkReceipt,
    _capsule_identity,
)
from novafabric.interop.mlflow_scores import ScoreReceipt
from novafabric.interop.mlflow_sync import MlflowPublishReceipt

logger = logging.getLogger(__name__)

#: ``tagged``: the receipt says the capsule's tags are on that MLflow run. ``declared``: the
#: receipt was made without writing anything, so the pairing is only the caller's statement.
LinkBasis = Literal["tagged", "declared"]
_TAGGED = frozenset({"published", "already_linked", "already_published"})
_DECLARED = frozenset({"local_only", "dry_run"})
#: A model reference that names a version; an alias (``models:/name@alias``) names none.
_MODEL_REF = re.compile(r"models:/([^/@?#]+)/([0-9]+)/?")


class RayTrainMlflowLink(BaseModel):
    """One MLflow run a receipt ties to a worker's capsule."""

    mlflow_run_id: str
    basis: LinkBasis
    #: Known from a publish receipt only.
    experiment_id: str | None = None


class RayTrainMlflowWorker(BaseModel):
    run_id: str
    links: list[RayTrainMlflowLink] = Field(default_factory=list)
    #: Names of the scores in the score receipts; errored and overridden ones are left out.
    score_names: list[str] = Field(default_factory=list)
    #: The MLflow traces those score receipts are about.
    trace_ids: list[str] = Field(default_factory=list)
    #: ``"<name>/<version>"`` from the capsule's registered models and its ``record_model``
    #: references. Each is the caller's statement, as recorded.
    model_versions: list[str] = Field(default_factory=list)
    #: Receipts naming this run with another digest: the capsule is not what they were made of.
    stale_receipts: int = 0
    #: Link and publish receipts whose attempt did not end with the tags on the run.
    failed_receipts: int = 0


class RayTrainMlflowReport(BaseModel):
    #: By ``run_id``.
    workers: list[RayTrainMlflowWorker]
    mlflow_run_ids: list[str]
    experiment_ids: list[str]
    #: ``run_id`` of each worker with no usable receipt and no model version.
    without_mlflow: list[str]
    #: ``run_id`` of each worker with a stale receipt.
    stale: list[str]
    #: Model names for which the capsules name more than one version.
    model_version_conflicts: list[str]
    #: Receipts that name none of the usable capsules.
    unmatched_receipts: int
    conflicts: list[RayConflict]
    rejected: list[RayRejected]


@dataclass(frozen=True)
class _Capsule:
    run_id: str
    digest: str
    models: tuple[tuple[str, str], ...]


def reconcile_train_mlflow(
    capsule_dirs: Iterable[Path],
    *,
    links: Iterable[MlflowLinkReceipt] = (),
    publishes: Iterable[MlflowPublishReceipt] = (),
    scores: Iterable[ScoreReceipt] = (),
) -> RayTrainMlflowReport:
    """Put the given receipts and recorded model versions beside each worker's capsule.

    Give the capsule directories of one run. A directory that
    :func:`~novafabric.evidence.ray_train_workers.aggregate_train_workers` would refuse is
    refused here too, and no receipt is matched to it.
    """
    capsules, conflicts, rejected, _ = collect_deliveries(capsule_dirs, _read)
    capsules.sort(key=lambda c: c.run_id)
    by_run = {c.run_id: c for c in capsules}
    workers = {c.run_id: RayTrainMlflowWorker(run_id=c.run_id) for c in capsules}
    unmatched = 0

    def matched(run_id: str, digest: str) -> RayTrainMlflowWorker | None:
        nonlocal unmatched
        capsule = by_run.get(run_id)
        if capsule is None:
            unmatched += 1
            return None
        worker = workers[run_id]
        if capsule.digest != digest:
            worker.stale_receipts += 1
            return None
        return worker

    def add(
        receipt: MlflowLinkReceipt | MlflowPublishReceipt, experiment_id: str | None
    ) -> None:
        worker = matched(receipt.capsule_run_id, receipt.capsule_digest)
        if worker is None:
            return
        if receipt.status not in _TAGGED | _DECLARED:
            worker.failed_receipts += 1
            return
        if receipt.mlflow_run_id is None:
            return  # an offline preview of a publish: there is no run yet
        link = RayTrainMlflowLink(
            mlflow_run_id=receipt.mlflow_run_id,
            basis="tagged" if receipt.status in _TAGGED else "declared",
            experiment_id=experiment_id,
        )
        if link not in worker.links:
            worker.links.append(link)

    for linked in links:
        add(linked, None)
    for published in publishes:
        add(published, published.experiment_id)
    for scored in scores:
        worker = matched(scored.capsule_run_id, scored.capsule_digest)
        if worker is None:
            continue
        names = {s.name for s in scored.scores if s.valid and not s.error}
        worker.score_names = sorted(names.union(worker.score_names))
        worker.trace_ids = sorted({scored.mlflow_trace_id, *worker.trace_ids})

    versions: dict[str, set[str]] = {}
    for capsule in capsules:
        worker = workers[capsule.run_id]
        worker.links.sort(key=lambda x: (x.mlflow_run_id, x.basis, x.experiment_id or ""))
        worker.model_versions = sorted({f"{name}/{version}" for name, version in capsule.models})
        for name, version in capsule.models:
            versions.setdefault(name, set()).add(version)

    found = list(workers.values())
    return RayTrainMlflowReport(
        workers=found,
        mlflow_run_ids=sorted({x.mlflow_run_id for w in found for x in w.links}),
        experiment_ids=sorted({x.experiment_id for w in found for x in w.links if x.experiment_id}),
        without_mlflow=[
            w.run_id for w in found
            if not (w.links or w.trace_ids or w.model_versions or w.stale_receipts)
        ],
        stale=[w.run_id for w in found if w.stale_receipts],
        model_version_conflicts=sorted(n for n, seen in versions.items() if len(seen) > 1),
        unmatched_receipts=unmatched,
        conflicts=conflicts,
        rejected=sorted(rejected, key=lambda item: (item.name, item.reason)),
    )


def _read(capsule_dir: Path) -> _Capsule | DamagedCopy | RayRejected | RejectionReason:
    read = read_finished_capsule(capsule_dir)
    if not isinstance(read, tuple):
        return read
    manifest = read[0]
    facet = _mapping(_mapping(manifest.get("extensions")).get(EXTENSION_KEY))
    if not facet:
        return "not_a_train_worker"
    try:
        # The digest MLflow receipts name, which is not the one the seal readers use.
        run_id, digest, _, _ = _capsule_identity(capsule_dir)
    except MlflowLinkError as exc:
        logger.warning("ray_train_mlflow_capsule_unreadable", extra={"error": type(exc).__name__})
        return "unreadable"
    return _Capsule(run_id=run_id, digest=digest, models=tuple(_models(manifest, facet)))


def _models(manifest: dict[str, Any], facet: dict[str, Any]) -> Iterable[tuple[str, str]]:
    provenance = _mapping(_mapping(manifest.get("facets")).get("model_provenance"))
    for item in _items(provenance.get("registered_models")):
        name, version = item.get("name"), item.get("version")
        if isinstance(name, str) and isinstance(version, str):
            yield name, version
    for item in _items(facet.get("models")):
        ref = item.get("ref")
        if isinstance(ref, str) and (parts := _MODEL_REF.fullmatch(ref)):
            yield parts[1], parts[2]


def _mapping(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _items(value: Any) -> list[dict[str, Any]]:
    return [x for x in value if isinstance(x, dict)] if isinstance(value, list) else []
