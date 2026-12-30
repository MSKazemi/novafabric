"""Derived view of Ray execution attempts across Run Capsules (experimental).

Reads capsules written by :mod:`novafabric.adapters.ray_core` and groups them by ``logical_id``.
Nothing is written, no capsule is changed, and Ray is not imported. The result is recomputed from
the capsules given, so a late or out-of-order capsule is handled by running it again.

A delivery is identified by capsule ``run_id`` and digest (the capsule Merkle root over its sealed
files). The same pair twice counts once; one ``run_id`` with two digests is invalid and none of
its copies is used. A copy that does not hold what its own manifest lists, such as one whose
transfer stopped half way, is rejected as ``damaged_copy`` and never counts as an attempt.

``completeness`` speaks about logical operations and the parents they name:

* ``partial`` -- something is known to be absent or unusable: an input was rejected (an attempt
  that did not finish is, by the name of its directory) or in conflict, a capsule names a parent
  that has no usable capsule here, or an expected operation has none. An attempt that succeeded
  does not hide the others;
* ``unknown`` -- none of that, but the caller declared no expected set;
* ``complete`` -- none of that, and every expected operation has a usable capsule. It does **not**
  say that every attempt was observed (a worker can die before it writes, or with its disk), or
  that any attempt succeeded.

The attempts listed are therefore the least there were, which every report says in
``attempts_observed``. What the listed ones did is in ``not_successful`` (failed, cancelled or
stopped), ``repeated_logical_ids`` and ``logical_ids_without_success``; none of them changes
``completeness``.

A ``complete`` report also says in ``completeness_assurance`` how far to rely on that word:
``verified`` when the caller declares that the expected set comes from a trusted source, nothing
outside that set was named, each operation shows one attempt and it succeeded, and every capsule
used has a seal that covers its files and checks against a trust anchor the caller pinned; else
``candidate-complete``. It is None for ``partial``
and ``unknown``. Without a pin, whoever can write to the store can seal a capsule again with a
key of their own, so nothing is ``verified``.

A parent may be a capsule of another kind, such as the driver's; it is used only for that link.

``logical_id``, the parent and the Ray identifiers are claims recorded by the worker, not proof of
execution. Their form is checked, their truth is not: whoever can write a capsule without a seal
can name any operation in it.

``seal`` says how each capsule is sealed. A capsule whose seal is broken, or known to have been
removed, is rejected as ``invalid_seal``. A capsule that was never sealed is used and reads
``absent``; so does one whose seal was deleted when neither the capsule nor the seal log of this
host shows it.
"""
from __future__ import annotations

import base64
import json
import logging
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any, Literal, Protocol, TypeVar

import yaml
from cryptography.hazmat.primitives import serialization
from pydantic import BaseModel

from novafabric import _bounded_yaml
from novafabric._bounded_read import read_regular_bytes
from novafabric._capsule_fs import (
    CapsuleEntryError,
    CapsuleRequiredFileError,
    read_capsule_file,
    refuse_capsule_links,
    sha256_required_capsule_file,
)
from novafabric._capsule_incomplete import incomplete_capsule_kind, unfinished_call
from novafabric.capsule._unseal import UnsealError, unseal_state
from novafabric.compliance.export._seal_guard import files_outside_seal, seal_verdict
from novafabric.evidence.merkle import capsule_root
from novafabric.trust.novaseal.capsule_verify import SealVerdict, verify_capsule
from novafabric.trust.novaseal.config import load_signing_profile
from novafabric.trust.novaseal.envelope import (
    SEAL_METADATA_KEY,
    EnvelopeError,
    extract_payload,
    verify_envelope,
)
from novafabric.trust.novaseal.x509_identity import load_ca_bundle

logger = logging.getLogger(__name__)

#: Same value as ``novafabric.adapters.ray_core.EXTENSION_KEY``; not imported, so that reading
#: capsules does not load the capture stack.
EXTENSION_KEY = "io.novafabric.ray"
_MAX_MANIFEST_BYTES = 4 * 1024 * 1024
_OPERATION = "Ray attempt aggregation"
#: Same value as ``novafabric.capture.finalize.FINALIZATION_ERROR_KEY``; not imported, as above.
FINALIZATION_ERROR_KEY = "finalization_error"

Completeness = Literal["complete", "partial", "unknown"]
CompletenessAssurance = Literal["candidate-complete", "verified"]
RejectionReason = Literal[
    "incomplete_capture",
    "invalid_seal",
    "unreadable",
    "damaged_copy",
    "not_a_ray_attempt",
    "not_a_train_worker",
    "not_a_serve_receipt",
    "not_a_client_capsule",
]


class RayAttempt(BaseModel):
    """One observed execution: one capsule."""

    run_id: str
    digest: str
    status: str
    logical_id_source: str
    parent_run_id: str | None = None
    #: ``valid``, or ``absent``: not sealed. None: a report of a version that did not say.
    seal: str | None = None
    #: Certificate subject of a valid seal: the signer's own claim unless you pin a CA.
    signer: str | None = None


class RayOperation(BaseModel):
    """The observed attempts of one logical operation (a lower bound)."""

    logical_id: str
    attempts: list[RayAttempt]


class RayConflict(BaseModel):
    """One capsule ``run_id`` delivered with different content."""

    run_id: str
    digests: list[str]


class RayRejected(BaseModel):
    """A directory that could not be used; ``name`` is its base name.

    ``logical_id`` and ``parent_run_id`` are what an unfinished attempt recorded when it
    started. ``logical_id`` None: not known, and then nothing is known of a parent either.
    ``seal`` is why an ``invalid_seal`` was refused: a reason code of ``nova verify``, such as
    ``seal_removed``, or ``unsealed`` for a capsule that records its own unsealing.
    """

    name: str
    reason: RejectionReason
    logical_id: str | None = None
    parent_run_id: str | None = None
    seal: str | None = None


class RayAttemptReport(BaseModel):
    completeness: Completeness
    #: Only for ``complete``. None too in a report of a version that did not say.
    completeness_assurance: CompletenessAssurance | None = None
    operations: list[RayOperation]
    missing_logical_ids: list[str]
    #: Parents named by a usable or an unfinished attempt that have no usable capsule here.
    missing_parent_run_ids: list[str]
    #: Named by a usable or an unfinished attempt, and not expected.
    unexpected_logical_ids: list[str]
    conflicts: list[RayConflict]
    rejected: list[RayRejected]
    duplicate_deliveries: int
    #: ``run_id`` of every listed attempt whose status is not ``success``. None here and in the
    #: two below: a report of a version that did not say.
    not_successful: list[str] | None = None
    #: Operations with more than one listed attempt: the call ran, or began to run, again.
    repeated_logical_ids: list[str] | None = None
    #: Operations of which no listed attempt succeeded.
    logical_ids_without_success: list[str] | None = None
    #: There may have been attempts that left no capsule here; no capsule can show that.
    attempts_observed: Literal["lower_bound"] = "lower_bound"


def aggregate_ray_attempts(
    capsule_dirs: Iterable[Path],
    *,
    expected_logical_ids: Collection[str] | None = None,
    expected_set_trusted: bool = False,
    signer_ca_bundle: Path | None = None,
    signer_public_key: Path | None = None,
) -> RayAttemptReport:
    """Group the Ray capsules in *capsule_dirs* into logical operations.

    *expected_logical_ids* must come from a source the caller trusts, such as the driver that
    created the invocations; it is never inferred from the capsules.

    *expected_set_trusted* is the caller's declaration that it does: the set was recorded where
    no worker could write it. That cannot be checked here, and only ``True`` counts. Without it
    a complete report is never ``verified``.

    *signer_ca_bundle* (PEM CA certificates) and *signer_public_key* (one PEM public key) are
    the trust anchors the caller pins; pass the ones you hold yourself, not files from the
    capsules. Every seal must check against each one given. Without either, a complete report
    is never ``verified``. They change no other field: a capsule that fails a pin is still used.

    Raises:
        TypeError: *expected_logical_ids* is a single string.
        ValueError: *expected_logical_ids* is empty, which would make anything complete, or a
            pin file holds no certificate or public key.
        OSError: a pin file cannot be read.
    """
    if isinstance(expected_logical_ids, str):
        raise TypeError("expected_logical_ids must be a collection of ids, not one string")
    expected = None if expected_logical_ids is None else set(expected_logical_ids)
    if expected is not None and not expected:
        raise ValueError("expected_logical_ids is empty; pass None when the set is not known")

    pin = _load_pin(signer_ca_bundle, signer_public_key)
    delivered, conflicts, rejected, duplicates = collect_deliveries(
        capsule_dirs, partial(_read_attempt, pin=pin)
    )

    operations: dict[str, list[RayAttempt]] = {}
    parents = {r.parent_run_id for r in rejected if r.parent_run_id is not None}
    others: dict[str, str] = {}  # run_id -> directory name of a capsule without a Ray facet
    linked = {one.ray[1].parent_run_id for one in delivered if one.ray is not None}
    anchored: set[bool] = set()  # of each capsule that the report rests on
    for one in delivered:
        if one.ray is None:
            others[one.run_id] = one.name
            if one.run_id in linked:
                anchored.add(one.anchored)
            continue
        logical_id, attempt = one.ray
        anchored.add(one.anchored)
        operations.setdefault(logical_id, []).append(attempt)
        if attempt.parent_run_id is not None:
            parents.add(attempt.parent_run_id)

    rejected.extend(
        RayRejected(name=name, reason="not_a_ray_attempt")
        for run_id, name in others.items()
        if run_id not in parents
    )
    usable = {a.run_id for attempts in operations.values() for a in attempts} | others.keys()
    missing_parents = sorted(parents - usable)
    missing: list[str] = []
    unexpected: list[str] = []
    if expected is not None:
        missing = sorted(expected - operations.keys())
        named = operations.keys() | {r.logical_id for r in rejected if r.logical_id is not None}
        unexpected = sorted(named - expected)
    not_successful = sorted(
        a.run_id for tried in operations.values() for a in tried if a.status != "success"
    )
    repeated = sorted(key for key, tried in operations.items() if len(tried) > 1)
    without_success = sorted(
        key for key, tried in operations.items() if all(a.status != "success" for a in tried)
    )
    completeness: Completeness = "unknown" if expected is None else "complete"
    if missing or missing_parents or conflicts or rejected:
        completeness = "partial"
    assurance: CompletenessAssurance | None = None
    if completeness == "complete":
        verified = (
            expected_set_trusted is True
            and not unexpected
            and not not_successful
            and not repeated
            and anchored == {True}
        )
        assurance = "verified" if verified else "candidate-complete"
    return RayAttemptReport(
        completeness=completeness,
        completeness_assurance=assurance,
        operations=[
            RayOperation(logical_id=key, attempts=value)
            for key, value in sorted(operations.items())
        ],
        missing_logical_ids=missing,
        missing_parent_run_ids=missing_parents,
        unexpected_logical_ids=unexpected,
        conflicts=conflicts,
        rejected=sorted(rejected, key=lambda item: (item.name, item.reason)),
        duplicate_deliveries=duplicates,
        not_successful=not_successful,
        repeated_logical_ids=repeated,
        logical_ids_without_success=without_success,
    )


class _Read(Protocol):
    @property
    def run_id(self) -> str: ...
    @property
    def digest(self) -> str: ...


_R = TypeVar("_R", bound=_Read)


@dataclass(frozen=True)
class DamagedCopy:
    """A copy that does not hold what its manifest lists; ``run_id`` None when that is lost too."""

    run_id: str | None
    digest: str


def collect_deliveries(
    capsule_dirs: Iterable[Path],
    read_one: Callable[[Path], _R | DamagedCopy | RayRejected | RejectionReason],
) -> tuple[list[_R], list[RayConflict], list[RayRejected], int]:
    """What *read_one* read from each directory, once per ``run_id`` and in its order; the
    conflicting and the unusable ones; and how many deliveries were repeats."""
    # run_id -> digest -> what was read
    delivered: dict[str, dict[str, _R]] = {}
    damaged: dict[str, set[str]] = {}  # run_id -> digests
    rejected: list[RayRejected] = []
    duplicates = 0
    for capsule_dir in map(Path, capsule_dirs):
        read = read_one(capsule_dir)
        if isinstance(read, str):
            rejected.append(RayRejected(name=capsule_dir.name, reason=read))
            continue
        if isinstance(read, RayRejected):
            rejected.append(read)
            continue
        if isinstance(read, DamagedCopy):
            # Named by its directory, so that the caller can tell it from a whole copy.
            rejected.append(RayRejected(name=capsule_dir.name, reason="damaged_copy"))
            if read.run_id is not None:
                damaged.setdefault(read.run_id, set()).add(read.digest)
            continue
        by_digest = delivered.setdefault(read.run_id, {})
        if read.digest in by_digest:
            duplicates += 1
        else:
            by_digest[read.digest] = read
    single: list[_R] = []
    conflicts: list[RayConflict] = []
    for run_id, by_digest in sorted(delivered.items()):
        digests = by_digest.keys() | damaged.get(run_id, set())
        if len(digests) > 1:
            conflicts.append(RayConflict(run_id=run_id, digests=sorted(digests)))
        else:
            single.extend(by_digest.values())
    return single, conflicts, rejected, duplicates


@dataclass(frozen=True)
class _Delivery:
    """One readable capsule; ``ray`` is ``(logical_id, attempt)``, None without a Ray facet."""

    name: str
    run_id: str
    digest: str
    #: The seal checks against the caller's pin, over this manifest and the files it names.
    anchored: bool = False
    ray: tuple[str, RayAttempt] | None = None


@dataclass(frozen=True)
class _Pin:
    """The trust anchors the caller pinned; at least one is set."""

    ca_bundle: Path | None
    public_key: bytes | None  # PEM


def _load_pin(ca_bundle: Path | None, public_key: Path | None) -> _Pin | None:
    """The caller's anchors, read up front so that an unusable file is an error."""
    if ca_bundle is None and public_key is None:
        return None
    if ca_bundle is not None:
        load_ca_bundle(read_regular_bytes(ca_bundle))
        ca_bundle = Path(ca_bundle)
    pem = None
    if public_key is not None:
        pem = read_regular_bytes(public_key)
        serialization.load_pem_public_key(pem)
    return _Pin(ca_bundle, pem)


def _signed_by(envelope: bytes, public_key: bytes) -> bool:
    """Whether a signature of *envelope* verifies under *public_key*, whatever key it names."""
    document = json.loads(envelope)
    pubkey = base64.b64encode(public_key).decode("ascii")
    document["signatures"] = [
        {"sig": entry.get("sig"), "pubkey": pubkey} for entry in document["signatures"]
    ]
    try:
        return verify_envelope(json.dumps(document).encode())
    except EnvelopeError:
        return False


def _is_anchored(capsule_dir: Path, manifest: dict[str, Any], pin: _Pin | None) -> bool:
    """Whether the seal holds against *pin* and was made over *manifest* and its files.

    One verification, and everything is asked of the envelope it checked, so that a seal
    swapped while this runs cannot lend its signature to other content.
    """
    if pin is None:
        return False
    try:
        result = verify_capsule(capsule_dir, load_signing_profile(), ca_bundle=pin.ca_bundle)
        envelope = result.result.envelope
        signed = json.loads(extract_payload(envelope))
        signed.pop(SEAL_METADATA_KEY, None)
        chain = result.chain_check
        return (
            result.seal_valid
            and result.binding.digests_present
            and signed == manifest
            and (pin.ca_bundle is None or (chain is not None and chain.ok))
            and (pin.public_key is None or _signed_by(envelope, pin.public_key))
        )
    except Exception as exc:  # noqa: BLE001 — what cannot be checked is not anchored
        logger.warning("ray_attempt_anchor_check_failed", extra={"error": type(exc).__name__})
        return False


def _claimed_call(facet: object) -> dict[str, str] | None:
    """The call a manifest's Ray facet names, in the form a start record has."""
    if not isinstance(facet, dict):
        return None
    from novafabric.capture._run_lock import checked_identity  # noqa: PLC0415

    return checked_identity({k: v for k, v in facet.items() if k != "framework"})


def _call_in_marked_manifest(capsule_dir: Path) -> dict[str, str] | None:
    """For a capture whose last write failed: its lock is gone and its manifest is not final."""
    read = _read_sealed(capsule_dir)
    extensions = read[0].get("extensions") if isinstance(read, tuple) else None
    return _claimed_call(extensions.get(EXTENSION_KEY) if isinstance(extensions, dict) else None)


def _unfinished(name: str, call: dict[str, str] | None) -> RayRejected:
    """An attempt that did not finish, with the call it recorded."""
    call = call or {}
    ray = "logical_id" in call  # another framework's capture names no logical operation
    return RayRejected(
        name=name,
        reason="incomplete_capture",
        logical_id=call.get("logical_id"),
        parent_run_id=call.get("parent_run_id") if ray else None,
    )


_Sealed = tuple[dict[str, Any], str, SealVerdict]


def read_finished_capsule(
    capsule_dir: Path,
) -> _Sealed | DamagedCopy | RayRejected | RejectionReason:
    """The manifest, digest and seal of one finished, whole capsule that no broken or removed
    seal speaks against, or why not."""
    if incomplete_capsule_kind(capsule_dir) is not None:
        return "incomplete_capture"
    read = _read_sealed(capsule_dir)
    if isinstance(read, tuple) and _lost_something(read[0]):
        return "incomplete_capture"
    return read


def _lost_something(manifest: dict[str, Any]) -> bool:
    """Capture finished but says it lost something (the capsule is left unsealed)."""
    metadata = manifest.get("metadata")
    return isinstance(metadata, dict) and bool(metadata.get(FINALIZATION_ERROR_KEY))


def _is_whole(capsule_dir: Path, manifest: dict[str, Any], raw: bytes) -> bool:
    """Whether the capsule holds every file its manifest lists, with the bytes it lists.

    It finds a transfer that stopped, not a forger, who would change the list too. A capsule
    without the list (an older one) cannot be checked and passes.
    """
    # The manifest cannot list itself. Capture writes its keys in order and ends the last line,
    # so one that was cut lacks the last key or that newline.
    if not raw.endswith(b"\n") or "working_directory" not in manifest:
        return False
    listed = manifest.get("evidence_digests")
    if listed is None:
        return True
    if not isinstance(listed, dict):
        return False
    try:
        for rel, entry in listed.items():
            found = sha256_required_capsule_file(capsule_dir, rel, operation=_OPERATION)
            if found is None or entry["sha256"] != f"sha256:{found}":
                return False
    except (CapsuleRequiredFileError, KeyError, TypeError):
        return False
    return True


def _seal_of(capsule_dir: Path) -> SealVerdict:
    """The verdict the exports act on. A recorded unsealing is a removed seal here too:
    whoever deletes a seal can also write the record."""
    verdict = seal_verdict(capsule_dir)
    if verdict.coverage != "absent":
        return verdict
    try:
        unsealed = unseal_state(capsule_dir) is not None
    except UnsealError:
        unsealed = True
    return SealVerdict("invalid", "unsealed") if unsealed else verdict


def _read_sealed(
    capsule_dir: Path,
) -> _Sealed | DamagedCopy | RayRejected | RejectionReason:
    try:
        # First: nothing below may read through a link the capsule holds.
        refuse_capsule_links(capsule_dir, operation=_OPERATION, capsule_name=capsule_dir.name)
        seal = _seal_of(capsule_dir)
        if seal.coverage == "invalid":
            return RayRejected(name=capsule_dir.name, reason="invalid_seal", seal=seal.reason)
        raw = read_capsule_file(
            capsule_dir, "capsule.yaml", operation=_OPERATION, max_bytes=_MAX_MANIFEST_BYTES
        )
        manifest = _bounded_yaml.safe_load(raw)
        # Files added after sealing (annotations) must not turn a redelivery into a conflict.
        outside = {item.path for item in files_outside_seal(capsule_dir)}
        digest = capsule_root(
            capsule_dir, exclude=lambda p: p.relative_to(capsule_dir).as_posix() in outside
        )
    except (OSError, ValueError, CapsuleEntryError, yaml.YAMLError, RecursionError) as exc:
        logger.warning("ray_attempt_capsule_unreadable", extra={"error": type(exc).__name__})
        return "unreadable"
    if not isinstance(manifest, dict):
        return "unreadable"
    if not _is_whole(capsule_dir, manifest, raw):
        run_id = manifest.get("run_id")
        return DamagedCopy(run_id if isinstance(run_id, str) else None, digest)
    return manifest, digest, seal


def _read_attempt(
    capsule_dir: Path, *, pin: _Pin | None
) -> _Delivery | DamagedCopy | RayRejected | RejectionReason:
    """One capsule, or why it cannot be used."""
    kind = incomplete_capsule_kind(capsule_dir)
    if kind is not None:
        call = unfinished_call(capsule_dir)
        if call is None and kind == "marker":
            call = _call_in_marked_manifest(capsule_dir)
        return _unfinished(capsule_dir.name, call)
    read = _read_sealed(capsule_dir)
    if not isinstance(read, tuple):
        return read
    manifest, digest, seal = read
    extensions = manifest.get("extensions")
    facet = extensions.get(EXTENSION_KEY) if isinstance(extensions, dict) else None
    if _lost_something(manifest):
        return _unfinished(capsule_dir.name, _claimed_call(facet))
    run_id = manifest.get("run_id")
    if facet is None and isinstance(run_id, str):
        anchored = _is_anchored(capsule_dir, manifest, pin)
        return _Delivery(name=capsule_dir.name, run_id=run_id, digest=digest, anchored=anchored)
    if not isinstance(facet, dict):
        return "not_a_ray_attempt"
    status = manifest.get("status")
    source = facet.get("logical_id_source")
    call = _claimed_call(facet)  # None too when only the parent is malformed: it is no root
    if not (
        isinstance(run_id, str)
        and isinstance(status, str)
        and isinstance(source, str)
        and call is not None
        and "logical_id" in call
        and call.get("parent_run_id") != run_id  # nothing runs under itself
    ):
        return "not_a_ray_attempt"
    attempt = RayAttempt(
        run_id=run_id,
        digest=digest,
        status=status,
        logical_id_source=source,
        parent_run_id=call.get("parent_run_id"),
        seal=seal.reason,
        signer=seal.signer,
    )
    return _Delivery(
        name=capsule_dir.name,
        run_id=run_id,
        digest=digest,
        anchored=_is_anchored(capsule_dir, manifest, pin),
        ray=(call["logical_id"], attempt),
    )
