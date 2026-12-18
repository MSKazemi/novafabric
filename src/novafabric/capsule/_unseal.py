"""Remove a capsule's NovaSeal seal on purpose, and say so.

A command that must rewrite a sealed evidence file (``nova redact --force-unseal``)
cannot keep the seal: it holds one SHA-256 per file. Rewriting under the seal would
make the capsule look edited by someone else. So the seal is removed first:

* ``.seal/`` is **renamed**, never deleted, to ``.seal.unsealed-<UTC time>/``;
* ``unseal-record.json`` gets who, when, why and where the old seal went;
* ``evidence_digests`` leaves ``capsule.yaml``, since it describes the sealed bytes.
  The removed block is kept, byte for byte, as
  ``.seal.unsealed-<UTC time>/evidence_digests.removed.yaml``.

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
    read_capsule_file,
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
#: The block taken out of ``capsule.yaml``, kept beside the old seal.
REMOVED_DIGESTS_NAME = "evidence_digests.removed.yaml"
_DIGESTS_KEY = "evidence_digests"
#: The only directory names a record may point at (never ``outputs`` or ``..``).
_KEPT_NAME = r"^\.seal\.unsealed-\d{8}T\d{6}Z(-\d+)?$"
_KEPT_DIGESTS = _KEPT_NAME[:-1] + r"/evidence_digests\.removed\.yaml$"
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
    evidence_digests_kept_in: str | None = Field(default=None, pattern=_KEPT_DIGESTS)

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


def _cut_digests(capsule_dir: Path) -> tuple[str, str] | None:
    """``(capsule.yaml without the digests, the removed block)``, or None for none.

    The block is cut out as text, so what is kept is exactly what left the file and
    every other byte of the manifest stays as it was.

    Raises:
        UnsealError: the manifest cannot be read, or the block cannot be cut out
            without changing anything else (flow style, a repeated key, an alias).
    """
    if not os.path.lexists(capsule_dir / MANIFEST_NAME):
        return None
    try:
        text = read_capsule_file(capsule_dir, MANIFEST_NAME, operation="unseal").decode(
            "utf-8"
        )
        manifest = yaml.safe_load(text)
        if not isinstance(manifest, dict) or _DIGESTS_KEY not in manifest:
            return None
        root = yaml.compose(text, Loader=yaml.SafeLoader)
    except (CapsuleEntryError, OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise UnsealError(f"{MANIFEST_NAME} cannot be read ({type(exc).__name__})") from exc

    cut_error = (
        f"{_DIGESTS_KEY} cannot be cut out of {MANIFEST_NAME} without changing the "
        "rest of it"
    )
    if not isinstance(root, yaml.MappingNode) or root.flow_style:
        raise UnsealError(cut_error)
    starts = [key.start_mark.index for key, _ in root.value]
    names = [key.value for key, _ in root.value]
    if _DIGESTS_KEY not in names:
        raise UnsealError(cut_error)
    at = names.index(_DIGESTS_KEY)
    start = starts[at]
    end = starts[at + 1] if at + 1 < len(starts) else len(text)
    rest = text[:start] + text[end:]
    del manifest[_DIGESTS_KEY]
    try:
        unchanged = yaml.safe_load(rest) == manifest
    except yaml.YAMLError as exc:
        raise UnsealError(cut_error) from exc
    if not unchanged:
        raise UnsealError(cut_error)
    return rest, text[start:end]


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
    cut = _cut_digests(capsule_dir)

    moment = now or datetime.now(timezone.utc)
    moved_to = _free_name(capsule_dir, moment.strftime("%Y%m%dT%H%M%SZ"))
    digests_to = None if cut is None else f"{moved_to}/{REMOVED_DIGESTS_NAME}"
    event = UnsealEvent(
        unsealed_at=moment.strftime("%Y-%m-%dT%H:%M:%SZ"),
        unsealed_by=_actor(),
        reason=redact_secrets_in_text(reason),
        command=command,
        seal_moved_to=moved_to,
        seal_verified_before_removal=True,
        evidence_digests_kept_in=digests_to,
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
    if cut is not None and digests_to is not None:
        rest, block = cut
        # Kept before it is removed: a failure here leaves capsule.yaml whole.
        replace_capsule_file(capsule_dir, digests_to, block.encode("utf-8"), operation=command)
        write_capsule_manifest(capsule_dir, rest)
    return event
