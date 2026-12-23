"""Signed incident handover: which Evidence Bundles belong to which incident.

A bundle already proves its own files; an incident record is an unsigned local row.
This signs the two together as an in-toto Statement, so a recipient can tell that
neither was swapped on the way. The statement names each bundle by digest and copies
none of its records.

The key that checks a bundle ships inside it, so only the operator's evidence trust
list says who signed one. With a list, a bundle from any other key is refused;
without one, the statement says ``unanchored`` for each bundle and run.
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
    BundleVerification,
    TrustedKeysError,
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
    "who signed a bundle marked unanchored: it verifies only under the key it ships",
    "that a run is fully sealed where its bundle carries seal_notes",
)


class HandoverError(ValueError):
    """A bundle cannot be named in a handover."""


def _bundle_entry(path: Path, anchors: Sequence[bytes]) -> tuple[str, BundleVerification]:
    """``(sha256, verification)`` of a bundle that verifies, else refuse."""
    try:
        # One handle for the digest and the check, so both see the same file.
        with path.open("rb") as handle:
            digest = hashlib.sha256()
            while chunk := handle.read(1 << 20):
                digest.update(chunk)
            with zipfile.ZipFile(handle) as zf:
                outcome = verify_bundle_archive(
                    zf,
                    trusted_public_pems=anchors,
                    max_uncompressed_bytes=DEFAULT_MAX_UNCOMPRESSED_BYTES,
                    max_members=DEFAULT_MAX_MEMBERS,
                )
    except ARCHIVE_OPEN_ERRORS as exc:
        raise HandoverError(f"{path.name} is not a readable ZIP: {exc}") from exc
    except BundleArchiveError as exc:
        raise HandoverError(f"{path.name} is not a readable Evidence Bundle: {exc}") from exc
    if outcome.signatures.signer_not_trusted:
        raise HandoverError(
            f"{path.name} is signed by a key that is not in the evidence trust list"
        )
    if not outcome.ok:
        raise HandoverError(
            f"{path.name} does not verify; run `nova verify {path.name}` to see why"
        )
    return digest.hexdigest(), outcome


def build_handover(
    incident: Incident, bundles: Sequence[Path], signer: Any, *, now: datetime
) -> dict[str, Any]:
    """A signed DSSE envelope linking *incident* to *bundles*.

    Raises:
        HandoverError: a bundle does not verify, is signed by a key outside the
            operator's trust list, or holds no run the incident names; or the
            configured trust list cannot be used.
    """
    # Here, as the MCP tool does: importing the CLI does not load the serve package.
    from novafabric.serve.evidence_verify import evidence_trust_anchors  # noqa: PLC0415

    try:
        anchors = evidence_trust_anchors()
    except TrustedKeysError as exc:
        raise HandoverError(str(exc)) from exc
    linked = set(incident.run_ids)
    subjects: list[dict[str, Any]] = []
    entries: list[dict[str, Any]] = []
    covered: set[str] = set()
    anchored: set[str] = set()
    for path in bundles:
        sha256, outcome = _bundle_entry(path, anchors)
        run_ids = sorted(outcome.signatures.signed_run_ids)
        if not linked.intersection(run_ids):
            raise HandoverError(f"{path.name} holds no run linked to {incident.id}")
        covered.update(run_ids)
        if outcome.signer_trust == "anchored":
            anchored.update(run_ids)
        subjects.append({"name": path.name, "digest": {"sha256": sha256}})
        entries.append(
            {
                "name": path.name,
                "run_ids": run_ids,
                "members_signed": outcome.members_signed,
                "signer_trust": outcome.signer_trust,
                "signer_fingerprints": list(outcome.signatures.signer_fingerprints),
                "seal_notes": list(outcome.signatures.seal_notes),
            }
        )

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
            # Covered, but only by bundles whose signer nothing checked.
            "runs_with_unanchored_evidence": sorted((linked & covered) - anchored),
            "cause": "not_stated",
            "does_not_prove": list(DOES_NOT_PROVE),
        },
    }
    return dsse_sign(statement, signer)
