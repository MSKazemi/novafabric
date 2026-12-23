"""Signed incident handover: which Evidence Bundles belong to which incident.

A bundle already proves its own files; an incident record is an unsigned local row.
This signs the two together as an in-toto Statement, so a recipient can tell that
neither was swapped on the way. The statement names each bundle by digest and copies
nothing out of it.
"""

from __future__ import annotations

import hashlib
import zipfile
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any

from novafabric.compliance.incident.models import Incident
from novafabric.evidence.bundle_verify import (
    ARCHIVE_OPEN_ERRORS,
    DEFAULT_MAX_MEMBERS,
    DEFAULT_MAX_UNCOMPRESSED_BYTES,
    BundleArchiveError,
    verify_bundle_archive,
)
from novafabric.evidence.intoto import INTOTO_STATEMENT_TYPE, dsse_sign

PREDICATE_HANDOVER = "https://novafabric.io/incident-handover/v0"

#: Signed with the statement, so the limits travel with the claim.
DOES_NOT_PROVE = (
    "why the incident happened: no cause is stated or tested",
    "that the incident record is true or complete: the signer typed it",
    "that these bundles are all the evidence that exists",
    "who holds the signing key, unless its id was obtained separately",
    "when it was signed: created_at is the signer's own clock",
)


class HandoverError(ValueError):
    """A bundle cannot be named in a handover."""


def _bundle_entry(path: Path) -> tuple[str, list[str], bool]:
    """``(sha256, run_ids, members_signed)`` of a bundle that verifies, else refuse."""
    try:
        # One handle for the digest and the check, so both see the same file.
        with path.open("rb") as handle:
            digest = hashlib.sha256()
            while chunk := handle.read(1 << 20):
                digest.update(chunk)
            with zipfile.ZipFile(handle) as zf:
                outcome = verify_bundle_archive(
                    zf,
                    max_uncompressed_bytes=DEFAULT_MAX_UNCOMPRESSED_BYTES,
                    max_members=DEFAULT_MAX_MEMBERS,
                )
    except ARCHIVE_OPEN_ERRORS as exc:
        raise HandoverError(f"{path.name} is not a readable ZIP: {exc}") from exc
    except BundleArchiveError as exc:
        raise HandoverError(f"{path.name} is not a readable Evidence Bundle: {exc}") from exc
    if not outcome.ok:
        raise HandoverError(
            f"{path.name} does not verify; run `nova verify {path.name}` to see why"
        )
    return digest.hexdigest(), sorted(outcome.signatures.signed_run_ids), outcome.members_signed


def build_handover(
    incident: Incident, bundles: Sequence[Path], signer: Any, *, now: datetime
) -> dict[str, Any]:
    """A signed DSSE envelope linking *incident* to *bundles*.

    Raises:
        HandoverError: a bundle does not verify, or holds no run the incident names.
    """
    linked = set(incident.run_ids)
    subjects: list[dict[str, Any]] = []
    entries: list[dict[str, Any]] = []
    covered: set[str] = set()
    for path in bundles:
        sha256, run_ids, members_signed = _bundle_entry(path)
        if not linked.intersection(run_ids):
            raise HandoverError(f"{path.name} holds no run linked to {incident.id}")
        covered.update(run_ids)
        subjects.append({"name": path.name, "digest": {"sha256": sha256}})
        entries.append({"name": path.name, "run_ids": run_ids, "members_signed": members_signed})

    # An allowlist: the title, history and extensions are free text that never
    # passed a redaction boundary.
    record = incident.model_dump(
        mode="json",
        include={
            "id",
            "classification",
            "severity",
            "status",
            "run_ids",
            "occurred_at",
            "aware_at",
        },
    )
    statement = {
        "_type": INTOTO_STATEMENT_TYPE,
        "subject": subjects,
        "predicateType": PREDICATE_HANDOVER,
        "predicate": {
            "created_at": now.isoformat(),
            "incident": {**record, "source": "operator_asserted"},
            "bundles": entries,
            "runs_without_evidence": sorted(linked - covered),
            "cause": "not_stated",
            "does_not_prove": list(DOES_NOT_PROVE),
        },
    }
    return dsse_sign(statement, signer)
