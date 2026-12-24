"""The digest that names a sealed manifest, and the reason when there is none.

``nova verify --json`` and the MCP evidence server both return these two fields, built
here so that they mean the same on both. The digest is the ``capsule_id`` the seal
records: the SHA-256 of the signed DSSE payload. It must come from the read whose
signature was checked. A second read could name a manifest nobody checked.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

if TYPE_CHECKING:
    from novafabric.trust.novaseal.capsule_verify import CapsuleVerification

DigestStatus = Literal[
    "signed",  # the signature over this manifest verifies: the only status with a digest
    "not_sealed",  # there is no seal
    "seal_removed",  # there is no seal, and no record explains its absence
    "removal_not_checked",  # there is no seal, and the log that could show a removal was not read
    "seal_invalid",  # there is a .seal, but no signed manifest whose signature verifies
    "changed_during_check",  # the seal was replaced while it was being checked
]


def digest_fields(status: DigestStatus, payload_sha256: str | None = None) -> dict[str, Any]:
    """The two fields. Give *payload_sha256* with the status ``signed`` only.

    The algorithm prefix is needed: the redaction rules read a bare 64-character hex
    string as a key.
    """
    digest = f"sha256:{payload_sha256}" if payload_sha256 else None
    return {"sealed_manifest_digest": digest, "sealed_manifest_digest_status": status}


def report_digest_fields(report: CapsuleVerification) -> dict[str, Any]:
    """The fields for a capsule that ``verify_capsule`` checked.

    Only the report is read. The directory may have changed since the check.
    """
    from novafabric.trust.novaseal.capsule_verify import SEAL_CHANGED_ERROR  # noqa: PLC0415

    if SEAL_CHANGED_ERROR in report.errors:
        return digest_fields("changed_during_check")
    signed = report.result.signed_payload_sha256
    return digest_fields("signed", signed) if signed else digest_fields("seal_invalid")


def no_seal_digest_fields(capsule_dir: Path, *, removed: bool) -> dict[str, Any]:
    """The fields for a capsule with no ``.seal``; *removed* as :func:`removed_seal_detail` says.

    Reads this host's log when nothing says that the seal was removed.
    """
    if removed:
        return digest_fields("seal_removed")
    from novafabric.trust.novaseal.removed_seal import (  # noqa: PLC0415
        removed_seal_log_not_read,
    )

    not_read = removed_seal_log_not_read(capsule_dir)
    return digest_fields("removal_not_checked" if not_read else "not_sealed")


def removed_seal_detail(capsule_dir: Path) -> str | None:
    """Why this capsule, with no ``.seal``, is tampered with; None when it is not.

    The export guard's finding, so every surface and the exports agree: a seal that was
    renamed away with no record naming it, or one the host's NovaSeal log holds for
    this run, was removed, not "never made". The log is only read.
    """
    if os.path.lexists(capsule_dir / ".seal"):
        return None
    from novafabric.compliance.export._seal_guard import seal_verdict_for_reading  # noqa: PLC0415

    verdict = seal_verdict_for_reading(capsule_dir)
    return verdict.detail if verdict.reason == "seal_removed" else None
