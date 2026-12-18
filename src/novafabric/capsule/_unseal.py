"""Remove a capsule's NovaSeal seal on purpose, and say so.

A command that must rewrite a sealed evidence file (``nova redact --force-unseal``)
cannot keep the seal: it holds one SHA-256 per file. Rewriting under the seal would
make the capsule look edited by someone else. So the seal is removed first:

* ``.seal/`` is **renamed**, never deleted, to ``.seal.unsealed-<UTC time>/``;
* ``unseal-record.json`` gets who, when, why and where the old seal went;
* ``evidence_digests`` leaves ``capsule.yaml``: it describes the sealed bytes, which
  the old signed payload still holds.

A seal that already fails verification is **not** removed: that would turn evidence
of an edit into a plain "unsealed". The record is not signed, so it says what was
done and proves nothing.
"""

from __future__ import annotations

import getpass
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, ValidationError, field_validator

from novafabric._capsule_fs import (
    CapsuleEntryError,
    read_capsule_text,
    replace_capsule_file,
)
from novafabric.capsule._manifest_write import (
    MANIFEST_NAME,
    SEAL_DIR_NAME,
    UNSEALED_SEAL_PREFIX,
    write_capsule_manifest,
)

UNSEAL_RECORD_NAME = "unseal-record.json"
#: The only directory names a record may point at (never ``outputs`` or ``..``).
_KEPT_NAME = r"^\.seal\.unsealed-\d{8}T\d{6}Z(-\d+)?$"
_MAX_RECORD_BYTES = 1024 * 1024


class UnsealError(Exception):
    """The seal cannot be removed honestly, or the record cannot be used."""


class UnsealEvent(BaseModel):
    """One removal of a seal."""

    unsealed_at: str
    unsealed_by: str
    reason: str
    command: str
    seal_moved_to: str = Field(pattern=_KEPT_NAME)
    seal_verified_before_removal: Literal[True]

    @field_validator("unsealed_at", "unsealed_by", "reason", "command")
    @classmethod
    def _printable(cls, value: str) -> str:
        """The record is unsigned text that reaches a terminal: no control characters."""
        return "".join(c if c.isprintable() else " " for c in value)


class UnsealRecord(BaseModel):
    """``unseal-record.json``: every removal, oldest first."""

    schema_version: Literal["1"] = "1"
    events: list[UnsealEvent] = Field(min_length=1)


def read_unseal_record(capsule_dir: Path) -> UnsealRecord | None:
    """The capsule's unseal record, or None when it has none.

    Raises:
        UnsealError: something is at ``unseal-record.json`` and cannot be used.
    """
    if not os.path.lexists(capsule_dir / UNSEAL_RECORD_NAME):
        return None
    try:
        text = read_capsule_text(
            capsule_dir,
            UNSEAL_RECORD_NAME,
            operation="unseal record",
            max_bytes=_MAX_RECORD_BYTES,
        )
        return UnsealRecord.model_validate_json(text)
    except (CapsuleEntryError, OSError, ValidationError) as exc:
        raise UnsealError(
            f"{UNSEAL_RECORD_NAME} cannot be used ({type(exc).__name__})"
        ) from exc


def _actor() -> str:
    try:
        return getpass.getuser()
    except (KeyError, OSError):
        return "unknown"


def _free_name(capsule_dir: Path, stamp: str) -> str:
    name = f"{UNSEALED_SEAL_PREFIX}{stamp}"
    number = 1
    while os.path.lexists(capsule_dir / name):
        number += 1
        name = f"{UNSEALED_SEAL_PREFIX}{stamp}-{number}"
    return name


def _manifest_without_digests(capsule_dir: Path) -> str | None:
    """New ``capsule.yaml`` text, or None when there is nothing to take out."""
    if not os.path.lexists(capsule_dir / MANIFEST_NAME):
        return None
    try:
        manifest = yaml.safe_load(
            read_capsule_text(capsule_dir, MANIFEST_NAME, operation="unseal")
        )
    except (CapsuleEntryError, OSError, yaml.YAMLError) as exc:
        raise UnsealError(f"{MANIFEST_NAME} cannot be read ({type(exc).__name__})") from exc
    if not isinstance(manifest, dict) or "evidence_digests" not in manifest:
        return None
    del manifest["evidence_digests"]
    return yaml.safe_dump(manifest, sort_keys=False, allow_unicode=True)


def unseal_capsule(
    capsule_dir: Path, *, reason: str, command: str, now: datetime | None = None
) -> UnsealEvent:
    """Rename ``.seal/`` away and record it. The seal must verify first.

    Args:
        capsule_dir: A sealed capsule.
        reason: Why, as typed by the operator. Secrets in it are masked.
        command: The command that removes the seal.
        now: Time of removal (UTC); for tests.

    Raises:
        UnsealError: the seal does not verify, or the capsule cannot be changed
            safely. Nothing is changed unless the message says so.
    """
    from novafabric.capture.secrets import redact_secrets_in_text  # noqa: PLC0415
    from novafabric.trust.novaseal.capsule_verify import capsule_seal_verdict  # noqa: PLC0415

    verdict = capsule_seal_verdict(capsule_dir)
    if verdict.coverage != "bound":
        raise UnsealError(
            f"the seal already fails verification ({verdict.reason}); removing it "
            "would hide that. Run `nova verify` to see what failed"
        )
    previous = read_unseal_record(capsule_dir)
    manifest_text = _manifest_without_digests(capsule_dir)

    moment = now or datetime.now(timezone.utc)
    event = UnsealEvent(
        unsealed_at=moment.strftime("%Y-%m-%dT%H:%M:%SZ"),
        unsealed_by=_actor(),
        reason=redact_secrets_in_text(reason),
        command=command,
        seal_moved_to=_free_name(capsule_dir, moment.strftime("%Y%m%dT%H%M%SZ")),
        seal_verified_before_removal=True,
    )
    record = UnsealRecord(events=[*(previous.events if previous else []), event])
    # Record first: a crash before the rename leaves a sealed, verifying capsule.
    replace_capsule_file(
        capsule_dir,
        UNSEAL_RECORD_NAME,
        record.model_dump_json(indent=2).encode("utf-8"),
        operation=command,
    )
    os.rename(capsule_dir / SEAL_DIR_NAME, capsule_dir / event.seal_moved_to)
    if manifest_text is not None:
        write_capsule_manifest(capsule_dir, manifest_text)
    return event
