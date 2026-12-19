"""Evidence Bundle verification results as files a GRC platform can import (experimental).

:func:`build_grc_record` runs the verifier behind ``nova verify <bundle>.zip``
(:func:`novafabric.evidence.bundle_verify.verify_bundle_archive`) over one bundle and
projects the outcome into a flat record; :func:`write_grc_export` writes records as
JSON or CSV. Nothing is uploaded, no network is used and no credential is read. The
format is NovaFabric's own: no platform-specific importer has been tested.

A GRC platform tends to reduce a result to one column, so ``status`` is conservative.
``passed`` needs every check to pass, every member to be signed **and** the signer to
be a key the caller trusts. A bundle that is only self-consistent is
``inconclusive``: the key it was checked with ships inside it. A bundle that could not
be read is ``error``, never ``passed``.

The record holds no capsule content (no prompts, responses, environment or logs) and
no local directory path.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import stat
import zipfile
import zlib
from collections.abc import Iterable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import BinaryIO, Final, Literal

from pydantic import BaseModel, ConfigDict, Field

from novafabric._oneline import PATH_LIMIT, one_line
from novafabric.evidence.bundle_verify import (
    DEFAULT_MAX_MEMBERS,
    DEFAULT_MAX_UNCOMPRESSED_BYTES,
    BundleArchiveError,
    BundleVerification,
    SignerTrust,
    verify_bundle_archive,
)
from novafabric.server.usage_export import safe_cell

SCHEMA_VERSION: Final[str] = "novafabric.grc-verification/v0"
#: Bounds on the lists taken from a bundle, which its author controls.
MAX_LIST_ITEMS: Final[int] = 100
#: Bound on the bundle file itself, checked before it is hashed.
MAX_BUNDLE_BYTES: Final[int] = DEFAULT_MAX_UNCOMPRESSED_BYTES

GrcStatus = Literal["passed", "inconclusive", "failed", "error"]
GrcFormat = Literal["json", "csv"]


class GrcExportError(ValueError):
    """The export cannot be written (unknown format)."""


class GrcVerificationRecord(BaseModel):
    """One bundle's verification result."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    schema_version: str = SCHEMA_VERSION
    evaluated_at: str
    bundle_file: str
    bundle_sha256: str | None = None
    status: GrcStatus
    #: Set only when a verified members statement signs the manifest's fields.
    bundle_id: str | None = None
    created_at: str | None = None
    #: Run ids signed by a verified run statement, never the manifest's labels.
    run_ids: list[str] = Field(default_factory=list)
    signer_trust: SignerTrust = "none"
    signer_fingerprints: list[str] = Field(default_factory=list)
    members_signed: bool = False
    #: Control ids the caller attached. NovaFabric does not assess them.
    declared_control_ids: list[str] = Field(default_factory=list)
    #: Checks this record does not cover.
    not_checked: list[str] = Field(default_factory=list)
    problem_count: int = 0
    problems: list[str] = Field(default_factory=list)


CSV_COLUMNS: Final[tuple[str, ...]] = tuple(GrcVerificationRecord.model_fields)


def _clean(values: Iterable[str]) -> list[str]:
    return [one_line(v, PATH_LIMIT) for v in list(values)[:MAX_LIST_ITEMS]]


def _status(outcome: BundleVerification) -> GrcStatus:
    if not outcome.ok:
        return "failed"
    if outcome.fully_verified and outcome.signer_trust == "anchored":
        return "passed"
    return "inconclusive"


def _open_regular(path: Path) -> BinaryIO:
    """Open *path* for reading; a FIFO or device is refused instead of blocking."""
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    handle = os.fdopen(fd, "rb")
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise BundleArchiveError("not a regular file")
        if info.st_size > MAX_BUNDLE_BYTES:
            raise BundleArchiveError(f"the file is larger than {MAX_BUNDLE_BYTES} bytes")
        os.set_blocking(fd, True)
    except BaseException:
        handle.close()
        raise
    return handle


def build_grc_record(
    bundle_path: Path,
    *,
    trusted_public_pems: Sequence[bytes] = (),
    control_ids: Sequence[str] = (),
    evaluated_at: datetime | None = None,
) -> GrcVerificationRecord:
    """Verify one Evidence Bundle and return its record.

    A missing, damaged or oversized bundle yields ``status="error"`` rather than an
    exception, so one bad file does not drop the others from a batch.

    Args:
        bundle_path: the bundle ``.zip``.
        trusted_public_pems: keys the signer must be one of
            (:func:`~novafabric.evidence.bundle_verify.load_trusted_public_keys`).
            Without any, the best status is ``inconclusive``.
        control_ids: control identifiers to attach, e.g. your framework's ids.
        evaluated_at: time of the check; now (UTC) when omitted.
    """
    when = (evaluated_at or datetime.now(timezone.utc)).isoformat()
    name = one_line(bundle_path.name, PATH_LIMIT)
    controls = _clean(control_ids)
    sha256: str | None = None
    try:
        # One handle for the digest and the verification, so a file swapped by
        # rename cannot give the record one bundle's digest and another's verdict.
        with _open_regular(bundle_path) as handle:
            digest = hashlib.sha256()
            for chunk in iter(lambda: handle.read(1 << 20), b""):
                digest.update(chunk)
            sha256 = "sha256:" + digest.hexdigest()
            handle.seek(0)
            with zipfile.ZipFile(handle) as zf:
                outcome = verify_bundle_archive(
                    zf,
                    trusted_public_pems=trusted_public_pems,
                    max_uncompressed_bytes=DEFAULT_MAX_UNCOMPRESSED_BYTES,
                    max_members=DEFAULT_MAX_MEMBERS,
                )
    except (
        OSError,
        ValueError,
        RuntimeError,
        NotImplementedError,
        EOFError,
        zipfile.BadZipFile,
        zlib.error,
    ) as exc:
        # An OSError's message repeats the full path; keep only its reason.
        reason = (exc.strerror if isinstance(exc, OSError) else None) or str(exc)
        return GrcVerificationRecord(
            evaluated_at=when,
            bundle_file=name,
            bundle_sha256=sha256,
            status="error",
            declared_control_ids=controls,
            problem_count=1,
            problems=_clean([f"{type(exc).__name__}: {reason}"]),
        )

    signed = outcome.signatures
    problems = outcome.problems()
    bundle_id = outcome.manifest.get("bundle_id")
    created_at = outcome.manifest.get("created_at")
    trust_fields = outcome.ok and outcome.members_signed
    not_checked = ["local_seal", "key_revocation"]
    if outcome.has_timestamp_token:
        not_checked.append("rfc3161_timestamp")
    return GrcVerificationRecord(
        evaluated_at=when,
        bundle_file=name,
        bundle_sha256=sha256,
        status=_status(outcome),
        bundle_id=one_line(bundle_id) if trust_fields and bundle_id else None,
        created_at=one_line(created_at) if trust_fields and created_at else None,
        run_ids=_clean(signed.signed_run_ids),
        signer_trust=outcome.signer_trust,
        signer_fingerprints=_clean(signed.signer_fingerprints),
        members_signed=outcome.members_signed,
        declared_control_ids=controls,
        not_checked=not_checked,
        problem_count=len(problems),
        problems=_clean(problems),
    )


def _csv_cell(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, list):
        # A JSON array: an item holding a separator cannot split into two.
        return json.dumps(value, ensure_ascii=False) if value else ""
    return safe_cell(str(value))


def render_grc_export(records: Sequence[GrcVerificationRecord], fmt: GrcFormat) -> str:
    """The export file's text: a JSON document, or CSV with one row per bundle.

    CSV list columns hold a JSON array, and a text cell that a spreadsheet would read
    as a formula gets a leading single quote.

    Raises:
        GrcExportError: *fmt* is not ``json`` or ``csv``.
    """
    if fmt == "json":
        document = {
            "schema_version": SCHEMA_VERSION,
            "records": [r.model_dump(mode="json") for r in records],
        }
        return json.dumps(document, indent=2, sort_keys=True) + "\n"
    if fmt == "csv":
        buffer = io.StringIO()
        writer = csv.writer(buffer)
        writer.writerow(CSV_COLUMNS)
        for record in records:
            data = record.model_dump(mode="json")
            writer.writerow([_csv_cell(data[column]) for column in CSV_COLUMNS])
        return buffer.getvalue()
    raise GrcExportError(f"unknown export format {fmt!r}; expected 'json' or 'csv'")


def write_grc_export(
    records: Sequence[GrcVerificationRecord], path: Path, fmt: GrcFormat
) -> Path:
    """Write the export to a new file.

    Raises:
        FileExistsError: *path* exists; an export is never written over a file.
        GrcExportError: *fmt* is not ``json`` or ``csv``.
    """
    from novafabric.capsule._manifest_write import check_export_target  # noqa: PLC0415

    check_export_target(path)
    text = render_grc_export(records, fmt)
    with path.open("x", encoding="utf-8", newline="") as handle:
        handle.write(text)
    return path
