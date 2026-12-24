"""Signed incident handover: which Evidence Bundles belong to which incident.

A bundle already proves its own files; an incident record is an unsigned local row.
This signs the two together as an in-toto Statement, so a recipient can tell that
neither was swapped on the way. The statement names each bundle by digest and copies
none of its records. It can also carry the operator's references to decisions,
approvals, investigations, pull requests and retests: the signature covers what was
typed, and nothing fetches or checks what a reference points at.

It states no cause. Some values are still words that somebody wrote, and those words can
name a cause: a classification, a run id, a file name, a link, a note of a bundle's
signer. ``text_sources`` says whose words each such field holds.

The key that checks a bundle ships inside it, so only the operator's evidence trust
list says who signed one. With a list, a bundle from any other key is refused;
without one, the statement says ``unanchored`` for each bundle and run.
"""

from __future__ import annotations

import hashlib
import re
import zipfile
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from novafabric.capture.secrets import scan_text_rule_ids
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

PREDICATE_HANDOVER = "https://novafabric.ai/incident-handover/v0"

#: Signed with the statement, so the limits travel with the claim.
DOES_NOT_PROVE = (
    "why the incident happened: no cause is stated or tested here, and one that a field "
    "in text_sources names is the claim of the party given there",
    "that the incident record is true or complete: the signer typed it",
    "that these bundles are all the evidence that exists",
    "who holds the signing key, unless its id was obtained separately",
    "when it was signed: created_at is the signer's own clock",
    "who signed a bundle marked unanchored: it verifies only under the key it ships",
    "that a run is fully sealed where its bundle carries seal_notes",
)

OPERATOR = "operator_asserted"
BUNDLE_SIGNER = "bundle_signer_asserted"
#: Every field that can hold words NovaFabric did not write, and whose they are. The
#: signer of a bundle is the one its ``signer_fingerprints`` and ``signer_trust`` describe.
#: ``links`` is added when there are links. A new field with such words belongs here.
TEXT_SOURCES = {
    "subject.name": OPERATOR,
    "incident": OPERATOR,
    "bundles.name": OPERATOR,
    "bundles.run_ids": BUNDLE_SIGNER,
    "bundles.seal_notes": BUNDLE_SIGNER,
    "runs_without_evidence": OPERATOR,
    "runs_with_unanchored_evidence": OPERATOR,
}

LINK_KINDS = ("decision", "approval", "investigation", "pull_request", "retest")
MAX_LINKS = 100
#: One printable word: an id or a URL, never a sentence that could hold content.
_LINK_REF = re.compile(r"[!-~]{1,2048}")
#: Added to ``does_not_prove`` when links are present.
LINKS_DO_NOT_PROVE = (
    "that a link's target exists, says what the link implies, or concerns this "
    "incident: links are the signer's claims and nothing fetched or checked them"
)


class HandoverError(ValueError):
    """A bundle or a link cannot be named in a handover."""


def _link_entry(number: int, link: str) -> dict[str, str]:
    """``KIND=REF`` as a signed claim. Errors never echo the value: it may be a secret."""
    kind, _, ref = link.partition("=")
    if kind not in LINK_KINDS:
        raise HandoverError(
            f"link {number} is not KIND=REF with KIND one of {', '.join(LINK_KINDS)}"
        )
    if not _LINK_REF.fullmatch(ref):
        raise HandoverError(
            f"link {number} ({kind}): REF must be 1 to 2048 printable ASCII characters "
            "with no spaces"
        )
    # A query string or a user:password@ part is where URLs carry credentials.
    try:
        parts = urlsplit(ref)
    except ValueError as exc:
        raise HandoverError(f"link {number} ({kind}): REF is not a usable URL") from exc
    if parts.query or "@" in parts.netloc:
        raise HandoverError(
            f"link {number} ({kind}): remove the query string or user name from the URL"
        )
    if scan_text_rule_ids(ref):
        raise HandoverError(f"link {number} ({kind}): REF looks like it holds a secret")
    return {"kind": kind, "ref": ref, "source": OPERATOR}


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
    incident: Incident,
    bundles: Sequence[Path],
    signer: Any,
    *,
    now: datetime,
    links: Sequence[str] = (),
) -> dict[str, Any]:
    """A signed DSSE envelope linking *incident* to *bundles* and ``KIND=REF`` *links*.

    Raises:
        HandoverError: a bundle does not verify, is signed by a key outside the
            operator's trust list, or holds no run the incident names; the
            configured trust list cannot be used; or a link is refused.
    """
    # Here, as the MCP tool does: importing the CLI does not load the serve package.
    from novafabric.serve.evidence_verify import evidence_trust_anchors  # noqa: PLC0415

    try:
        anchors = evidence_trust_anchors()
    except TrustedKeysError as exc:
        raise HandoverError(str(exc)) from exc
    if len(links) > MAX_LINKS:
        raise HandoverError(f"at most {MAX_LINKS} links")
    claims = [_link_entry(number, link) for number, link in enumerate(links, 1)]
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
    does_not_prove = list(DOES_NOT_PROVE)
    text_sources = dict(TEXT_SOURCES)
    predicate_links: dict[str, Any] = {}
    # Absent when there are none, so a handover without links is unchanged.
    if claims:
        predicate_links["links"] = claims
        text_sources["links"] = OPERATOR
        does_not_prove.append(LINKS_DO_NOT_PROVE)
    statement = {
        "_type": INTOTO_STATEMENT_TYPE,
        "subject": subjects,
        "predicateType": PREDICATE_HANDOVER,
        "predicate": {
            "created_at": now.isoformat(),
            "incident": {**record, "source": OPERATOR},
            "bundles": entries,
            "runs_without_evidence": sorted(linked - covered),
            # Covered, but only by bundles whose signer nothing checked.
            "runs_with_unanchored_evidence": sorted((linked & covered) - anchored),
            "cause": "not_stated",
            "text_sources": text_sources,
            "does_not_prove": does_not_prove,
            **predicate_links,
        },
    }
    return dsse_sign(statement, signer)
