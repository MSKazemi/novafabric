"""The capsule digest a maker-checker proposal or bypass signs (review cli-b-01).

Proposals and bypasses signed ``sha256(capsule_id)`` — a hash of the *id string* —
as their ``capsule_digest``, and nothing compared it with anything: ``nova seal
verify`` passed for a capsule that did not exist, and an approval survived any
change to the capsule. The digest is now the SHA-256 of the capsule's
``capsule.yaml``, which binds every evidence file through ``evidence_digests`` once
the capsule is finalised, and :func:`novafabric.promote.verifier.verify_sod`
recomputes it from the capsule it is given.

``capsule.yaml`` only *names* the files by their digests: :func:`check_evidence_files`
reads them again, without which an approval survived any change to the evidence itself.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from novafabric._capsule_fs import CapsuleEntryError, read_capsule_file
from novafabric._capsule_manifest import parse_manifest_bytes
from novafabric._oneline import visible

#: A capsule manifest larger than this is refused rather than hashed.
_MAX_MANIFEST_BYTES = 16 * 1024 * 1024


class CapsuleDigestError(Exception):
    """The capsule's ``capsule.yaml`` is missing or cannot be read safely.

    The message names the capsule's path on this host.
    """

    #: What a server may answer instead of the message.
    public_message = "the capsule has no usable capsule.yaml to digest"


def capsule_content_digest(capsule_dir: Path) -> str:
    """Hex SHA-256 of *capsule_dir*'s ``capsule.yaml``, read without following links."""
    return hashlib.sha256(read_signed_manifest(capsule_dir)).hexdigest()


def read_signed_manifest(capsule_dir: Path) -> bytes:
    """The bytes of *capsule_dir*'s ``capsule.yaml``, the file a proposal signs a digest of."""
    try:
        manifest = read_capsule_file(
            capsule_dir, "capsule.yaml", operation="nova seal", max_bytes=_MAX_MANIFEST_BYTES
        )
    except FileNotFoundError as exc:
        raise CapsuleDigestError(f"{capsule_dir} has no capsule.yaml") from exc
    except (OSError, ValueError, CapsuleEntryError) as exc:
        raise CapsuleDigestError(f"{capsule_dir}/capsule.yaml not read: {exc}") from exc
    return manifest


@dataclass(frozen=True)
class EvidenceCheck:
    """What re-reading a capsule's evidence files showed. Both None: every file matched."""

    #: Why the capsule must not pass.
    failure: str | None = None
    #: Why no file was compared. Never read as "the files are intact".
    not_checked: str | None = None


def check_evidence_files(
    capsule_dir: Path, manifest: bytes, *, digest_of: str = "the signed capsule.yaml"
) -> EvidenceCheck:
    """Compare the files of *capsule_dir* with the ``evidence_digests`` of *manifest*.

    *manifest* must be the bytes the signed digest was compared with (or is about to be
    taken of), not a second read. *digest_of* names that file in a failure.
    A listed file that is changed, unreadable or gone fails, also when all of them are:
    a capsule reduced to its manifest looks the same as one whose evidence was removed.
    A file that a ``*_ref`` field names and the map does not list fails too, as it does
    under ``nova verify``.
    """
    from novafabric.trust.novaseal.capsule_verify import (  # noqa: PLC0415
        evidence_file_differences,
        refs_added_after_digests,
    )

    try:
        document = parse_manifest_bytes("capsule.yaml", manifest, unique_keys=True)
    except (ValueError, yaml.YAMLError) as exc:
        return EvidenceCheck(failure=f"capsule.yaml cannot be read as a manifest: {exc}")
    if not isinstance(document, dict):
        return EvidenceCheck(failure="capsule.yaml cannot be read as a manifest: not a mapping")
    fields: dict[str, Any] = {k: v for k, v in document.items() if isinstance(k, str)}
    digests = fields.get("evidence_digests")
    if digests is None:
        return EvidenceCheck(not_checked="capsule.yaml lists no evidence_digests")
    if not isinstance(digests, dict) or not all(isinstance(rel, str) for rel in digests):
        return EvidenceCheck(failure="the evidence_digests of capsule.yaml are not a file list")

    changed, missing = evidence_file_differences(capsule_dir, digests)
    added = refs_added_after_digests(capsule_dir, fields, digests)
    found = [
        f"{what} {_listed(files)}"
        for what, files in (
            ("changed or unreadable", changed),
            ("missing", missing),
            ("added after the capsule was finalised", added),
        )
        if files
    ]
    if found:
        return EvidenceCheck(
            failure=f"the evidence files are not those of {digest_of}: " + "; ".join(found)
        )
    if not digests:
        return EvidenceCheck(not_checked="capsule.yaml lists no evidence files")
    return EvidenceCheck()


def _listed(files: tuple[str, ...], limit: int = 10) -> str:
    more = f" (+{len(files) - limit} more)" if len(files) > limit else ""
    return f"({len(files)}): {', '.join(map(visible, files[:limit]))}{more}"


def id_stand_in_digest(capsule_id: str) -> str:
    """The digest releases up to v0.107.0 signed: a hash of the id, not of the capsule."""
    return hashlib.sha256(capsule_id.encode()).hexdigest()
