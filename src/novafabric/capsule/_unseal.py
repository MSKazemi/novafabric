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
done and proves nothing. It is written after the rename, never before, and a kept
seal that no record names is reported as unexplained.
"""

from __future__ import annotations

import getpass
import logging
import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field, ValidationError, field_validator

from novafabric import _bounded_yaml
from novafabric._capsule_fs import (
    CapsuleEntryError,
    list_capsule_dir_names,
    read_capsule_file,
    read_capsule_text,
    replace_capsule_file,
)
from novafabric._decode_error import without_document
from novafabric._safe_path import fsync_dir
from novafabric.capsule._manifest_write import (
    MANIFEST_NAME,
    SEAL_DIR_NAME,
    UNSEALED_SEAL_PREFIX,
    ManifestWriteError,
    write_capsule_manifest,
)

try:
    import fcntl
except ImportError:  # pragma: no cover - not POSIX
    fcntl = None  # type: ignore[assignment]

log = logging.getLogger(__name__)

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


class PartlyUnsealedError(UnsealError):
    """The seal is gone from ``.seal/`` but a later step failed."""

    def __init__(self, message: str, seal_moved_to: str, advice: str) -> None:
        super().__init__(message)
        self.seal_moved_to = seal_moved_to
        #: What the operator does next.
        self.advice = advice


def _clean(value: str) -> str:
    """Unsigned text that reaches a terminal: no control characters."""
    return "".join(c if c.isprintable() else " " for c in value)


class UnsealEvent(BaseModel):
    """One removal of a seal."""

    unsealed_at: str
    unsealed_by: str
    reason: str
    command: str
    seal_moved_to: str = Field(pattern=_KEPT_NAME)
    seal_verified_before_removal: Literal[True]
    evidence_digests_kept_in: str | None = Field(default=None, pattern=_KEPT_DIGESTS)
    #: Byte offset in ``capsule.yaml`` where the removed block was, so the sealed
    #: manifest can be rebuilt and checked against the kept seal.
    evidence_digests_offset: int | None = Field(default=None, ge=0)

    @field_validator("unsealed_at", "unsealed_by", "reason", "command")
    @classmethod
    def _printable(cls, value: str) -> str:
        return _clean(value)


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


@dataclass(frozen=True)
class UnsealState:
    """What an unsealed capsule says about its removed seals."""

    #: The latest recorded removal; None without a record.
    event: UnsealEvent | None
    #: Kept seal directories that no record event names (printable form).
    unexplained: tuple[str, ...]

    @property
    def unexplained_message(self) -> str:
        return (
            "capsule is unsealed, and unseal-record.json does not explain the removed "
            f"seal at {', '.join(self.unexplained)}/"
        )


def has_kept_seal(capsule_dir: Path) -> bool:
    """True when the capsule holds a seal that was renamed away. Never raises."""
    return bool(kept_seal_names(capsule_dir))


def kept_seal_names(capsule_dir: Path) -> list[str]:
    try:
        names = list_capsule_dir_names(capsule_dir, ".", operation="unseal record")
    except (OSError, CapsuleEntryError):  # a held run that changed is refused to the request
        return []
    return sorted(n for n in names if n.startswith(UNSEALED_SEAL_PREFIX))


def unseal_state(capsule_dir: Path) -> UnsealState | None:
    """None for a capsule with no sign that a seal was removed.

    The record alone is not enough: deleting it must not turn an unsealed capsule
    into one that was never sealed, so the kept directories are looked at too.

    Raises:
        UnsealError: something is at ``unseal-record.json`` and cannot be used.
    """
    record = read_unseal_record(capsule_dir)
    kept = kept_seal_names(capsule_dir)
    if record is None and not kept:
        return None
    events = record.events if record else []
    named = {event.seal_moved_to for event in events}
    return UnsealState(
        event=events[-1] if events else None,
        unexplained=tuple(_clean(name) for name in kept if name not in named),
    )


@contextmanager
def _capsule_lock(
    capsule_dir: Path, warn: Callable[[str], None] | None = None
) -> Iterator[None]:
    """One command at a time changes a capsule's seal. Never waits.

    The lock is on the capsule directory itself, so no file is added to it.

    Raises:
        UnsealError: another command holds the lock.
    """
    if fcntl is None:  # pragma: no cover - not POSIX
        yield
        return
    fd = os.open(capsule_dir, os.O_RDONLY)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise UnsealError(
                "another command is changing the seal of this capsule; try again"
            ) from exc
        except OSError as exc:  # no directory locks here; the rename is still atomic
            message = (
                f"could not lock the capsule directory ({type(exc).__name__}); do not "
                "run another command that unseals it at the same time"
            )
            log.warning("unseal lock unavailable: %s", type(exc).__name__)
            if warn is not None:
                warn(message)
        yield
    finally:
        os.close(fd)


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


def manifest_after_unseal(capsule_dir: Path) -> bytes | None:
    """``capsule.yaml`` as unsealing (or finishing an unseal) will leave it.

    For a caller that reads it before anything is written. None when unsealing leaves the
    file as it is, or cannot cut it: the unseal then says why and changes nothing.
    """
    try:
        cut = _cut_digests(capsule_dir)
    except UnsealError:
        return None
    return None if cut is None else cut[0].encode("utf-8")


def _cut_digests(capsule_dir: Path) -> tuple[str, str, int] | None:
    """``(capsule.yaml without the digests, the removed block, its byte offset)``.

    None when the manifest has no digests.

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
        manifest = _bounded_yaml.safe_load(text)
        if not isinstance(manifest, dict) or _DIGESTS_KEY not in manifest:
            return None
        root = yaml.compose(text, Loader=_bounded_yaml.BoundedSafeLoader)
    except _bounded_yaml.YamlLimitError as exc:
        raise UnsealError(f"{MANIFEST_NAME}: {exc}") from exc
    except (CapsuleEntryError, OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise UnsealError(
            f"{MANIFEST_NAME} cannot be read ({type(exc).__name__})"
        ) from without_document(exc)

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
        unchanged = _bounded_yaml.safe_load(rest) == manifest
    except yaml.YAMLError as exc:
        raise UnsealError(cut_error) from exc
    if not unchanged:
        raise UnsealError(cut_error)
    return rest, text[start:end], len(text[:start].encode("utf-8"))


def _write_record(capsule_dir: Path, events: list[UnsealEvent], command: str) -> None:
    replace_capsule_file(
        capsule_dir,
        UNSEAL_RECORD_NAME,
        UnsealRecord(events=events).model_dump_json(indent=2).encode("utf-8"),
        operation=command,
    )


def unseal_capsule(
    capsule_dir: Path,
    *,
    reason: str,
    command: str,
    now: datetime | None = None,
    warn: Callable[[str], None] | None = None,
) -> UnsealEvent:
    """Rename ``.seal/`` away and record it. The seal must verify first.

    Args:
        capsule_dir: A sealed capsule.
        reason: Why, as typed by the operator. Secrets in it are masked.
        command: The command that removes the seal.
        now: Time of removal (UTC); for tests.
        warn: Told, in words for the operator, when the directory cannot be locked.

    Raises:
        PartlyUnsealedError: ``.seal/`` was renamed and a later step failed.
        UnsealError: the seal does not verify, another command holds the capsule,
            or it cannot be changed safely. Nothing was changed.
    """
    with _capsule_lock(capsule_dir, warn):
        return _unseal_locked(capsule_dir, reason=reason, command=command, now=now)


def _unseal_locked(
    capsule_dir: Path, *, reason: str, command: str, now: datetime | None
) -> UnsealEvent:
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
    event = UnsealEvent(
        unsealed_at=moment.strftime("%Y-%m-%dT%H:%M:%SZ"),
        unsealed_by=_actor(),
        reason=redact_secrets_in_text(reason),
        command=command,
        seal_moved_to=moved_to,
        seal_verified_before_removal=True,
    )
    events = previous.events if previous else []
    os.rename(capsule_dir / SEAL_DIR_NAME, capsule_dir / moved_to)
    fsync_dir(capsule_dir)
    # Only now is there something to record. A crash in between leaves a kept seal
    # that no record names, which `nova verify` reports.
    try:
        _write_record(capsule_dir, [*events, event], command)
    except (OSError, CapsuleEntryError) as exc:
        failed = f"{UNSEAL_RECORD_NAME} cannot be written ({type(exc).__name__})"
        try:
            os.rename(capsule_dir / moved_to, capsule_dir / SEAL_DIR_NAME)
            fsync_dir(capsule_dir)
        except OSError:
            raise PartlyUnsealedError(
                f"{failed} and {SEAL_DIR_NAME}/ could not be put back",
                moved_to,
                f"Rename {moved_to}/ back to {SEAL_DIR_NAME}/ to restore the sealed "
                "capsule.",
            ) from exc
        raise UnsealError(failed) from exc
    if cut is None:
        return event
    return _move_digests(capsule_dir, events, event, cut, command)


def _move_digests(
    capsule_dir: Path,
    earlier: list[UnsealEvent],
    event: UnsealEvent,
    cut: tuple[str, str, int],
    command: str,
) -> UnsealEvent:
    """Take ``evidence_digests`` out of ``capsule.yaml`` and record where it went.

    Raises:
        PartlyUnsealedError: a step failed; running the command again finishes it.
    """
    rest, block, offset = cut
    digests_to = f"{event.seal_moved_to}/{REMOVED_DIGESTS_NAME}"
    try:
        # Kept before it is removed: a failure here leaves capsule.yaml whole.
        replace_capsule_file(
            capsule_dir, digests_to, block.encode("utf-8"), operation=command
        )
        write_capsule_manifest(capsule_dir, rest)
        event = event.model_copy(
            update={
                "evidence_digests_kept_in": digests_to,
                "evidence_digests_offset": offset,
            }
        )
        _write_record(capsule_dir, [*earlier, event], command)
    except (OSError, CapsuleEntryError, ManifestWriteError) as exc:
        raise PartlyUnsealedError(
            f"moving {_DIGESTS_KEY} out of {MANIFEST_NAME} did not finish "
            f"({type(exc).__name__})",
            event.seal_moved_to,
            "Fix the cause. Run `nova redact` again: it finishes this first.",
        ) from exc
    return event


def _unfinished(capsule_dir: Path) -> UnsealRecord | None:
    """The record, when its latest removal does not say where the digests went."""
    if os.path.lexists(capsule_dir / SEAL_DIR_NAME):
        return None
    try:
        record = read_unseal_record(capsule_dir)
    except UnsealError:
        return None  # nothing to go by; `nova verify` reports the unusable record
    if record is None or record.events[-1].evidence_digests_kept_in is not None:
        return None
    kept = capsule_dir / record.events[-1].seal_moved_to
    return record if kept.is_dir() and not kept.is_symlink() else None


def has_unfinished_unseal(capsule_dir: Path) -> bool:
    """True while something is left for :func:`finish_unseal` to do.

    A capsule that was sealed without ``evidence_digests`` has no pointer to
    record either, so the record alone does not say. A manifest that cannot be
    read counts as unfinished.
    """
    record = _unfinished(capsule_dir)
    if record is None:
        return False
    kept = capsule_dir / record.events[-1].seal_moved_to / REMOVED_DIGESTS_NAME
    if os.path.lexists(kept):
        return True
    try:
        return _cut_digests(capsule_dir) is not None
    except UnsealError:
        return True


def finish_unseal(
    capsule_dir: Path, *, command: str, warn: Callable[[str], None] | None = None
) -> str | None:
    """Finish a removal that stopped before ``evidence_digests`` was dealt with.

    Returns:
        Where the block is now kept, or None when there was nothing to finish.

    Raises:
        PartlyUnsealedError: a step failed again.
        UnsealError: the capsule cannot be changed safely, or another command
            holds it.
    """
    if _unfinished(capsule_dir) is None:
        return None
    with _capsule_lock(capsule_dir, warn):
        record = _unfinished(capsule_dir)
        if record is None:
            return None
        *earlier, event = record.events
        digests_to = f"{event.seal_moved_to}/{REMOVED_DIGESTS_NAME}"
        cut = _cut_digests(capsule_dir)
        if cut is not None:
            _move_digests(capsule_dir, earlier, event, cut, command)
            return digests_to
        kept = capsule_dir / digests_to
        if not kept.is_file() or kept.is_symlink():
            return None
        # The block left capsule.yaml and only the record is behind: offset unknown.
        event = event.model_copy(update={"evidence_digests_kept_in": digests_to})
        try:
            _write_record(capsule_dir, [*earlier, event], command)
        except (OSError, CapsuleEntryError) as exc:
            raise UnsealError(
                f"{UNSEAL_RECORD_NAME} cannot be written ({type(exc).__name__})"
            ) from exc
        return digests_to
