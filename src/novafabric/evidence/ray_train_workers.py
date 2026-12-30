"""Derived view of one Ray Train run across its worker capsules (experimental).

Reads capsules written by :mod:`novafabric.adapters.ray_train`: one per execution of the training
loop on one worker. Nothing is written, no capsule is changed, and Ray is not imported.

A single worker's capsule says how *that worker* ended. ``success`` there says nothing about the
others, so whether a run is complete is asked here, over all of them:

* ``partial`` -- something is known to be wrong: a capsule was rejected (a worker that was killed
  leaves an unfinished one) or in conflict, a worker did not succeed, a rank has no usable capsule
  or more than one, or the capsules disagree about the run's name, size or Tune trial;
* ``unknown`` -- none of that, but the caller did not say how many workers the run had;
* ``complete`` -- none of that, and each of the expected ranks has one capsule, which succeeded.

A run that recovered from a failure is ``partial`` when a capsule or an unfinished directory of
the failed worker group is among those given. Capsules do not say which attempt of the group they
belong to, so when the failed execution left nothing here -- capture could not start, or it was
lost with its node or disk -- the restarted workers alone read ``complete``, and capsules of two
attempts can fill each other's ranks. The workers listed are the least there were, which every
report says in ``attempts_observed``.

A capsule holds at most 100 entries of each kind. ``dropped_entries`` says which workers
recorded more, and how many: references, links and conflicts can be missing for them.

``references`` lists the datasets and models the workers named, and ``reference_conflicts`` those
that two of them saw with another digest or revision under one name. ``restored_from`` links an
execution to the capsule that saved the checkpoint it resumed from: both recorded the same
digest. A restore with no such capsule among those given is in ``unlinked_restores``: the
lineage is partial. Neither changes ``completeness``, which is about this run's ranks.

Rank, size, name and Tune trial are claims recorded by the worker, not proof of execution.
``seal`` says how each capsule is sealed, as in :mod:`novafabric.evidence.ray_attempts`.
"""
from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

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
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_SOURCES = ("verified", "self_reported")
#: Facet list → the kind a report gives its entries.
_ReferenceKind = Literal["dataset", "model"]
_REFERENCE_KINDS: tuple[tuple[str, _ReferenceKind], ...] = (
    ("datasets", "dataset"), ("models", "model")
)


class _Entry(BaseModel):
    """One recorded checkpoint, dataset or model, as far as linking needs it."""

    ref: str | None = None
    revision: str | None = None
    digest: str | None = None
    #: ``verified`` or ``self_reported``; ``None`` without a digest.
    digest_source: str | None = None
    #: A restore of what the same execution had saved before it.
    saved_here: bool = False


class RayTrainReference(BaseModel):
    """One dataset or model as some workers of the run recorded it."""

    kind: _ReferenceKind
    ref: str | None
    revision: str | None
    digest: str | None
    #: ``verified`` only when every worker listed computed the digest itself.
    digest_source: str | None
    #: The capsules that recorded it, sorted.
    run_ids: list[str]


class RayTrainRestore(BaseModel):
    """``run_id`` resumed from a checkpoint with the digest ``from_run_id`` recorded."""

    run_id: str
    from_run_id: str
    digest: str
    #: ``self_reported`` when either side did not compute the digest itself.
    digest_source: str


_EntryKind = Literal["checkpoint", "dataset", "model", "restored_checkpoint"]
#: Facet list → the kind of its entries.
_ENTRY_KINDS: tuple[tuple[str, _EntryKind], ...] = (
    ("checkpoints", "checkpoint"), ("datasets", "dataset"), ("models", "model"),
    ("restored_checkpoints", "restored_checkpoint"),
)


class RayTrainDropped(BaseModel):
    """Entries *run_id* recorded beyond what its capsule keeps."""

    run_id: str
    kind: _EntryKind
    count: int


class RayTrainWorker(BaseModel):
    """One observed execution of the loop: one capsule."""

    run_id: str
    digest: str
    status: str
    #: ``None``: the worker could not read it.
    world_rank: int | None = None
    world_size: int | None = None
    experiment_name: str | None = None
    #: The Ray Tune trial the caller named, ``None`` when it named none.
    tune_trial_id: str | None = None
    #: As :class:`~novafabric.evidence.ray_attempts.RayAttempt`.
    seal: str | None = None
    signer: str | None = None
    datasets: list[_Entry] = Field(default_factory=list, exclude=True)
    models: list[_Entry] = Field(default_factory=list, exclude=True)
    checkpoints: list[_Entry] = Field(default_factory=list, exclude=True)
    restored_checkpoints: list[_Entry] = Field(default_factory=list, exclude=True)
    dropped: list[RayTrainDropped] = Field(default_factory=list, exclude=True)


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
    #: The Tune trials the workers named. More than one: these are not one run either.
    tune_trial_ids: list[str] = Field(default_factory=list)
    conflicts: list[RayConflict]
    rejected: list[RayRejected]
    duplicate_deliveries: int
    #: Datasets and models the workers named, by kind, ref, revision and digest.
    references: list[RayTrainReference] = Field(default_factory=list)
    #: ``"<kind> <ref>"`` recorded with another digest or revision by another entry.
    reference_conflicts: list[str] = Field(default_factory=list)
    restored_from: list[RayTrainRestore] = Field(default_factory=list)
    #: ``run_id`` of each worker with a restored checkpoint no given capsule recorded.
    unlinked_restores: list[str] = Field(default_factory=list)
    #: By ``run_id`` and kind.
    dropped_entries: list[RayTrainDropped] = Field(default_factory=list)
    #: There may have been executions that left no capsule here; no capsule can show that.
    attempts_observed: Literal["lower_bound"] = "lower_bound"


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
    trials = sorted({w.tune_trial_id for w in workers if w.tune_trial_id is not None})

    completeness: Completeness = "unknown" if expected_workers is None else "complete"
    if (
        missing or repeated or not_successful or conflicts or rejected
        or None in {w.world_rank for w in workers}
        or any(rank >= size for rank in ranks)
        or len(names) > 1
        or len(trials) > 1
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
        tune_trial_ids=trials,
        conflicts=conflicts,
        rejected=sorted(rejected, key=lambda item: (item.name, item.reason)),
        duplicate_deliveries=duplicates,
        references=(references := _references(workers)),
        reference_conflicts=_conflicting(references),
        restored_from=_restores(workers),
        unlinked_restores=_unlinked(workers),
        dropped_entries=sorted(
            (item for worker in workers for item in worker.dropped),
            key=lambda item: (item.run_id, item.kind),
        ),
    )


def _references(workers: list[RayTrainWorker]) -> list[RayTrainReference]:
    found: dict[tuple[_ReferenceKind, str, str, str], tuple[set[str], set[str | None]]] = {}
    for worker in workers:
        for attribute, kind in _REFERENCE_KINDS:
            for entry in getattr(worker, attribute):
                key = (kind, entry.ref or "", entry.revision or "", entry.digest or "")
                run_ids, sources = found.setdefault(key, (set(), set()))
                run_ids.add(worker.run_id)
                sources.add(entry.digest_source)
    return [
        RayTrainReference(
            kind=kind,
            ref=ref or None,
            revision=revision or None,
            digest=digest or None,
            digest_source=_weakest(sources) if digest else None,
            run_ids=sorted(run_ids),
        )
        for (kind, ref, revision, digest), (run_ids, sources) in sorted(found.items())
    ]


def _weakest(sources: set[str | None]) -> str:
    return "verified" if sources == {"verified"} else "self_reported"


def _conflicting(references: list[RayTrainReference]) -> list[str]:
    """Names under which two different digests, or two revisions, were recorded."""
    digests: dict[str, set[str]] = {}
    revisions: dict[str, set[str]] = {}
    for item in references:
        if item.ref is None:
            continue
        name = f"{item.kind} {item.ref}"
        if item.digest:
            digests.setdefault(name, set()).add(item.digest)
        if item.revision:
            revisions.setdefault(name, set()).add(item.revision)
    return sorted(
        {name for seen in (digests, revisions) for name, values in seen.items() if len(values) > 1}
    )


def _resumed(worker: RayTrainWorker) -> list[_Entry]:
    """The restores of *worker* that resumed from another execution: all but a reload of what
    it had saved itself."""
    own = {entry.digest for entry in worker.checkpoints if entry.digest}
    return [
        entry for entry in worker.restored_checkpoints
        if not (entry.saved_here and entry.digest in own)
    ]


def _saved(workers: list[RayTrainWorker]) -> dict[str, list[tuple[str, str | None]]]:
    """Checkpoint digest → ``(run_id, digest source)`` of every capsule it may come from.

    A worker that resumed from a digest and saved it again is not where it came from: its
    copy would otherwise hide that the first capsule is not among those given.
    """
    saved: dict[str, list[tuple[str, str | None]]] = {}
    for worker in workers:
        resumed = {entry.digest for entry in _resumed(worker)}
        for entry in worker.checkpoints:
            if entry.digest and entry.digest not in resumed:
                saved.setdefault(entry.digest, []).append((worker.run_id, entry.digest_source))
    return saved


def _restores(workers: list[RayTrainWorker]) -> list[RayTrainRestore]:
    saved = _saved(workers)
    links: dict[tuple[str, str, str], str] = {}
    for worker in workers:
        for entry in _resumed(worker):
            if not entry.digest:
                continue
            for run_id, source in saved.get(entry.digest, []):
                links[(worker.run_id, run_id, entry.digest)] = _weakest(
                    {source, entry.digest_source}
                )
    return [
        RayTrainRestore(run_id=run_id, from_run_id=origin, digest=digest, digest_source=source)
        for (run_id, origin, digest), source in sorted(links.items())
    ]


def _unlinked(workers: list[RayTrainWorker]) -> list[str]:
    saved = _saved(workers)
    return sorted(
        worker.run_id
        for worker in workers
        if any(e.digest is None or e.digest not in saved for e in _resumed(worker))
    )


def _entries(facet: dict[str, Any], key: str) -> list[_Entry]:
    """The entries of one facet list; a value of another shape is left out."""
    found = facet.get(key)
    entries = []
    for item in found if isinstance(found, list) else []:
        if not isinstance(item, dict):
            continue
        digest, source = item.get("digest"), item.get("digest_source")
        ok = isinstance(digest, str) and _DIGEST.fullmatch(digest) and source in _SOURCES
        entries.append(_Entry(
            ref=item["ref"] if isinstance(item.get("ref"), str) else None,
            revision=item["revision"] if isinstance(item.get("revision"), str) else None,
            digest=digest if ok else None,
            digest_source=source if ok else None,
            saved_here=item.get("saved_here") is True,
        ))
    return entries


def _dropped(facet: dict[str, Any], run_id: str) -> list[RayTrainDropped]:
    return [
        RayTrainDropped(run_id=run_id, kind=kind, count=facet[f"{key}_dropped"])
        for key, kind in _ENTRY_KINDS
        if type(facet.get(f"{key}_dropped")) is int and facet[f"{key}_dropped"] > 0
    ]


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
    trial = facet.get("tune_trial") if isinstance(facet, dict) else None
    trial_id = trial.get("trial_id") if isinstance(trial, dict) else None
    return RayTrainWorker(
        run_id=run_id,
        digest=digest,
        status=status,
        world_rank=rank if _in_range(rank, 0) else None,
        world_size=size if _in_range(size, 1) else None,
        experiment_name=name if isinstance(name, str) else None,
        tune_trial_id=trial_id if isinstance(trial_id, str) else None,
        seal=seal.reason,
        signer=seal.signer,
        dropped=_dropped(facet or {}, run_id),
        **{
            key: _entries(facet or {}, key)
            for key in ("datasets", "models", "checkpoints", "restored_checkpoints")
        },
    )
