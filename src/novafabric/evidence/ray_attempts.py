"""Derived view of Ray execution attempts across Run Capsules (experimental).

Reads capsules written by :mod:`novafabric.adapters.ray_core` and groups them by ``logical_id``.
Nothing is written, no capsule is changed, and Ray is not imported. The result is recomputed from
the capsules given, so a late or out-of-order capsule is handled by running it again.

A delivery is identified by capsule ``run_id`` and digest (the capsule Merkle root over its sealed
files). The same pair twice counts once; one ``run_id`` with two digests is invalid and none of
its copies is used.

``completeness`` speaks only about logical operations, against a set the caller declares:

* ``unknown`` -- no expected set was given;
* ``complete`` -- every expected operation has at least one usable capsule and no input was
  rejected (a capsule with a finalization error is) or in conflict. It does **not** say that
  every attempt was observed (a worker can die before it writes), or that any attempt succeeded;
* ``partial`` -- anything else.

``logical_id`` and the Ray identifiers are claims recorded by the worker, not proof of execution.
"""
from __future__ import annotations

import logging
from collections.abc import Collection, Iterable
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel

from novafabric import _bounded_yaml
from novafabric._capsule_fs import CapsuleEntryError, read_capsule_file, refuse_capsule_links
from novafabric._capsule_incomplete import incomplete_capsule_kind
from novafabric.compliance.export._seal_guard import (
    CapsuleSealInvalidError,
    files_outside_seal,
    seal_is_valid_or_refuse,
)
from novafabric.evidence.merkle import capsule_root

logger = logging.getLogger(__name__)

#: Same value as ``novafabric.adapters.ray_core.EXTENSION_KEY``; not imported, so that reading
#: capsules does not load the capture stack.
EXTENSION_KEY = "io.novafabric.ray"
_MAX_MANIFEST_BYTES = 4 * 1024 * 1024
_OPERATION = "Ray attempt aggregation"
#: Same value as ``novafabric.capture.finalize.FINALIZATION_ERROR_KEY``; not imported, as above.
FINALIZATION_ERROR_KEY = "finalization_error"

Completeness = Literal["complete", "partial", "unknown"]
RejectionReason = Literal["incomplete_capture", "invalid_seal", "unreadable", "not_a_ray_attempt"]


class RayAttempt(BaseModel):
    """One observed execution: one capsule."""

    run_id: str
    digest: str
    status: str
    logical_id_source: str
    parent_run_id: str | None = None


class RayOperation(BaseModel):
    """The observed attempts of one logical operation (a lower bound)."""

    logical_id: str
    attempts: list[RayAttempt]


class RayConflict(BaseModel):
    """One capsule ``run_id`` delivered with different content."""

    run_id: str
    digests: list[str]


class RayRejected(BaseModel):
    """A directory that could not be used; ``name`` is its base name."""

    name: str
    reason: RejectionReason


class RayAttemptReport(BaseModel):
    completeness: Completeness
    operations: list[RayOperation]
    missing_logical_ids: list[str]
    unexpected_logical_ids: list[str]
    conflicts: list[RayConflict]
    rejected: list[RayRejected]
    duplicate_deliveries: int


def aggregate_ray_attempts(
    capsule_dirs: Iterable[Path],
    *,
    expected_logical_ids: Collection[str] | None = None,
) -> RayAttemptReport:
    """Group the Ray capsules in *capsule_dirs* into logical operations.

    *expected_logical_ids* must come from a source the caller trusts, such as the driver that
    created the invocations; it is never inferred from the capsules.

    Raises:
        TypeError: *expected_logical_ids* is a single string.
        ValueError: *expected_logical_ids* is empty, which would make anything complete.
    """
    if isinstance(expected_logical_ids, str):
        raise TypeError("expected_logical_ids must be a collection of ids, not one string")
    expected = None if expected_logical_ids is None else set(expected_logical_ids)
    if expected is not None and not expected:
        raise ValueError("expected_logical_ids is empty; pass None when the set is not known")

    # run_id -> digest -> (logical_id, attempt)
    delivered: dict[str, dict[str, tuple[str, RayAttempt]]] = {}
    rejected: list[RayRejected] = []
    duplicates = 0
    for capsule_dir in map(Path, capsule_dirs):
        read = _read_attempt(capsule_dir)
        if isinstance(read, str):
            rejected.append(RayRejected(name=capsule_dir.name, reason=read))
            continue
        _, attempt = read
        by_digest = delivered.setdefault(attempt.run_id, {})
        if attempt.digest in by_digest:
            duplicates += 1
        else:
            by_digest[attempt.digest] = read

    operations: dict[str, list[RayAttempt]] = {}
    conflicts: list[RayConflict] = []
    for run_id, by_digest in sorted(delivered.items()):
        if len(by_digest) > 1:
            conflicts.append(RayConflict(run_id=run_id, digests=sorted(by_digest)))
            continue
        ((logical_id, attempt),) = by_digest.values()
        operations.setdefault(logical_id, []).append(attempt)

    completeness: Completeness = "unknown"
    missing: list[str] = []
    unexpected: list[str] = []
    if expected is not None:
        missing = sorted(expected - operations.keys())
        unexpected = sorted(operations.keys() - expected)
        completeness = "partial" if missing or conflicts or rejected else "complete"
    return RayAttemptReport(
        completeness=completeness,
        operations=[
            RayOperation(logical_id=key, attempts=value)
            for key, value in sorted(operations.items())
        ],
        missing_logical_ids=missing,
        unexpected_logical_ids=unexpected,
        conflicts=conflicts,
        rejected=sorted(rejected, key=lambda item: (item.name, item.reason)),
        duplicate_deliveries=duplicates,
    )


def _read_attempt(capsule_dir: Path) -> tuple[str, RayAttempt] | RejectionReason:
    """``(logical_id, attempt)`` of one capsule, or why it cannot be used."""
    if incomplete_capsule_kind(capsule_dir) is not None:
        return "incomplete_capture"
    try:
        # First: nothing below may read through a link the capsule holds.
        refuse_capsule_links(capsule_dir, operation=_OPERATION, capsule_name=capsule_dir.name)
        seal_is_valid_or_refuse(capsule_dir)
        manifest = _bounded_yaml.safe_load(
            read_capsule_file(
                capsule_dir, "capsule.yaml", operation=_OPERATION, max_bytes=_MAX_MANIFEST_BYTES
            )
        )
        # Files added after sealing (annotations) must not turn a redelivery into a conflict.
        outside = {item.path for item in files_outside_seal(capsule_dir)}
        digest = capsule_root(
            capsule_dir, exclude=lambda p: p.relative_to(capsule_dir).as_posix() in outside
        )
    except CapsuleSealInvalidError:
        return "invalid_seal"
    except (OSError, ValueError, CapsuleEntryError, yaml.YAMLError, RecursionError) as exc:
        logger.warning("ray_attempt_capsule_unreadable", extra={"error": type(exc).__name__})
        return "unreadable"
    if not isinstance(manifest, dict):
        return "unreadable"
    # Capture finished but says it lost something (the capsule is left unsealed).
    metadata = manifest.get("metadata")
    if isinstance(metadata, dict) and metadata.get(FINALIZATION_ERROR_KEY):
        return "incomplete_capture"
    extensions = manifest.get("extensions")
    facet = extensions.get(EXTENSION_KEY) if isinstance(extensions, dict) else None
    if not isinstance(facet, dict):
        return "not_a_ray_attempt"
    run_id = manifest.get("run_id")
    status = manifest.get("status")
    logical_id = facet.get("logical_id")
    source = facet.get("logical_id_source")
    parent = facet.get("parent_run_id")
    if not (
        isinstance(run_id, str)
        and isinstance(status, str)
        and isinstance(logical_id, str)
        and isinstance(source, str)
    ):
        return "not_a_ray_attempt"
    return logical_id, RayAttempt(
        run_id=run_id,
        digest=digest,
        status=status,
        logical_id_source=source,
        parent_run_id=parent if isinstance(parent, str) else None,
    )
