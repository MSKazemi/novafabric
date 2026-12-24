"""Derived view of one Ray Train run across its worker capsules (experimental).

Reads capsules written by :mod:`novafabric.adapters.ray_train`: one per execution of the training
loop on one worker. Nothing is written, no capsule is changed, and Ray is not imported.

A single worker's capsule says how *that worker* ended. ``success`` there says nothing about the
others, so whether a run is complete is asked here, over all of them:

* ``partial`` -- something is known to be wrong: a capsule was rejected (a worker that was killed
  leaves an unfinished one) or in conflict, a worker did not succeed, a rank has no usable capsule
  or more than one, or the capsules disagree about the run's name or size;
* ``unknown`` -- none of that, but the caller did not say how many workers the run had;
* ``complete`` -- none of that, and each of the expected ranks has one capsule, which succeeded.

A run that recovered from a failure is therefore ``partial``: a worker of it did fail, and
capsules do not say which attempt of the worker group they belong to, so two halves of different
attempts must not add up to a whole one.

Rank, size and name are claims recorded by the worker, not proof of execution. ``seal`` says how
each capsule is sealed, as in :mod:`novafabric.evidence.ray_attempts`.
"""
from __future__ import annotations

from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from novafabric.evidence.ray_attempts import (
    Completeness,
    DamagedCopy,
    RayConflict,
    RayRejected,
    RejectionReason,
    collect_deliveries,
    read_finished_capsule,
)

#: Same value as ``novafabric.adapters.ray_train.EXTENSION_KEY``; not imported, so that reading
#: capsules does not load the capture stack.
EXTENSION_KEY = "io.novafabric.ray_train"
_MAX_WORKERS = 1_000_000


class RayTrainWorker(BaseModel):
    """One observed execution of the loop: one capsule."""

    run_id: str
    digest: str
    status: str
    #: ``None``: the worker could not read it.
    world_rank: int | None = None
    world_size: int | None = None
    experiment_name: str | None = None
    #: As :class:`~novafabric.evidence.ray_attempts.RayAttempt`.
    seal: str | None = None
    signer: str | None = None


class RayTrainRunReport(BaseModel):
    completeness: Completeness
    #: By rank, then ``run_id``; unknown ranks last.
    workers: list[RayTrainWorker]
    #: Ranks without a usable capsule, of the expected workers or else of the largest size a
    #: worker recorded.
    missing_ranks: list[int]
    #: Ranks with several usable capsules, such as a restarted worker's.
    repeated_ranks: list[int]
    #: ``run_id`` of every usable capsule whose status is not ``success``.
    not_successful: list[str]
    #: More than one: these are not the capsules of one run.
    experiment_names: list[str]
    conflicts: list[RayConflict]
    rejected: list[RayRejected]
    duplicate_deliveries: int


def aggregate_train_workers(
    capsule_dirs: Iterable[Path], *, expected_workers: int | None = None
) -> RayTrainRunReport:
    """Say whether the capsules in *capsule_dirs* cover one Ray Train run.

    Pass every directory the run left, unfinished ones included, and those of no other run.
    *expected_workers* is ``ScalingConfig.num_workers``; it must come from the caller, because a
    worker that never started recorded nothing.

    Raises:
        ValueError: *expected_workers* is not a positive number.
    """
    if expected_workers is not None and not _in_range(expected_workers, 1):
        raise ValueError(f"expected_workers must be between 1 and {_MAX_WORKERS}")
    workers, conflicts, rejected, duplicates = collect_deliveries(capsule_dirs, _read_worker)
    workers.sort(key=lambda w: (w.world_rank is None, w.world_rank or 0, w.run_id))

    ranks = [w.world_rank for w in workers if w.world_rank is not None]
    sizes = {w.world_size for w in workers}
    size = expected_workers or max((s for s in sizes if s is not None), default=0)
    missing = sorted(set(range(size)).difference(ranks))
    repeated = sorted(rank for rank, n in Counter(ranks).items() if n > 1)
    not_successful = [w.run_id for w in workers if w.status != "success"]
    names = {w.experiment_name for w in workers}

    completeness: Completeness = "unknown" if expected_workers is None else "complete"
    if (
        missing or repeated or not_successful or conflicts or rejected
        or None in {w.world_rank for w in workers}
        or any(rank >= size for rank in ranks)
        or len(names) > 1
        or len(sizes) > 1
        or (expected_workers is not None and sizes != {expected_workers})
    ):
        completeness = "partial"
    return RayTrainRunReport(
        completeness=completeness,
        workers=workers,
        missing_ranks=missing,
        repeated_ranks=repeated,
        not_successful=not_successful,
        experiment_names=sorted(name for name in names if name is not None),
        conflicts=conflicts,
        rejected=sorted(rejected, key=lambda item: (item.name, item.reason)),
        duplicate_deliveries=duplicates,
    )


def _in_range(value: Any, low: int) -> bool:
    return type(value) is int and low <= value <= _MAX_WORKERS


def _read_worker(
    capsule_dir: Path,
) -> RayTrainWorker | DamagedCopy | RayRejected | RejectionReason:
    read = read_finished_capsule(capsule_dir)
    if not isinstance(read, tuple):
        return read
    manifest, digest, seal = read
    extensions = manifest.get("extensions")
    facet = extensions.get(EXTENSION_KEY) if isinstance(extensions, dict) else None
    facts = facet.get("worker") if isinstance(facet, dict) else None
    run_id, status = manifest.get("run_id"), manifest.get("status")
    if not (isinstance(facts, dict) and isinstance(run_id, str) and isinstance(status, str)):
        return "not_a_train_worker"
    rank, size, name = (
        facts.get(key) for key in ("world_rank", "world_size", "experiment_name")
    )
    return RayTrainWorker(
        run_id=run_id,
        digest=digest,
        status=status,
        world_rank=rank if _in_range(rank, 0) else None,
        world_size=size if _in_range(size, 1) else None,
        experiment_name=name if isinstance(name, str) else None,
        seal=seal.reason,
        signer=seal.signer,
    )
