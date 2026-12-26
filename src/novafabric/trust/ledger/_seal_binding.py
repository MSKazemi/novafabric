"""The seal a ledger checkpoint was written beside.

``.ledger/`` is added after a capsule is sealed, so the seal does not cover it. A
checkpoint written on a sealed capsule therefore carries the id of that capsule's
seal (the SHA-256 of the signed payload, as ``derive_capsule_id`` computes it) in its
signed ``extensions`` block, and ledger verification fails a checkpoint that names a
seal the capsule does not carry. This ties a ``.ledger/`` to one capsule's seal; it
does not make the directory trustworthy by itself: the signature still has to verify
with a key the verifier trusts.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

#: Reverse-DNS key in ``CheckpointRecord.extensions`` (the schema requires one).
SEAL_BINDING_KEY = "io.novafabric.seal_capsule_id"

_MAX_ENVELOPE_BYTES = 64 * 1024 * 1024
_OPERATION = "the ledger seal binding"


def _id_of(capsule_dir: Path, envelope: str) -> str | None:
    from novafabric._capsule_fs import CapsuleEntryError, read_capsule_file  # noqa: PLC0415
    from novafabric.trust.novaseal.capsule_verify import derive_capsule_id  # noqa: PLC0415

    try:
        data = read_capsule_file(
            capsule_dir, envelope, operation=_OPERATION, max_bytes=_MAX_ENVELOPE_BYTES
        )
    except (OSError, CapsuleEntryError):
        return None
    return derive_capsule_id(data) or None


def current_seal_id(capsule_dir: Path) -> str | None:
    """The id of the seal *capsule_dir* carries, or None when it has none we can read."""
    from novafabric._capsule_manifest import SEALED_ENVELOPE  # noqa: PLC0415

    return _id_of(capsule_dir, SEALED_ENVELOPE)


def carried_seal_ids(capsule_dir: Path) -> set[str]:
    """The current seal's id and those of the seals the unseal record names.

    A kept directory that no unseal record names is not a seal this capsule carries:
    anyone can plant one, so it never satisfies the binding. An unreadable record names
    nothing, so the binding fails closed.
    """
    from novafabric.capsule._unseal import UnsealError, read_unseal_record  # noqa: PLC0415

    try:
        record = read_unseal_record(capsule_dir)
    except UnsealError:
        record = None
    named = {event.seal_moved_to for event in record.events} if record else set()
    ids = {current_seal_id(capsule_dir)}
    for name in sorted(named):
        ids.add(_id_of(capsule_dir, f"{name}/manifest.dsse"))
    return {i for i in ids if i}


def binding_failure(capsule_dir: Path, checkpoint: dict[str, Any]) -> str | None:
    """Why *checkpoint* names a seal this capsule does not carry, or None.

    A checkpoint with no binding (written before it existed, or on an unsealed
    capsule) is not judged.
    """
    extensions = checkpoint.get("extensions")
    if not isinstance(extensions, dict) or SEAL_BINDING_KEY not in extensions:
        return None
    named = extensions[SEAL_BINDING_KEY]
    if not isinstance(named, str) or not named:
        return f"checkpoint {SEAL_BINDING_KEY} is not a seal id"
    if named in carried_seal_ids(capsule_dir):
        return None
    from novafabric.trust.novaseal._quoted import NOT_WELL_FORMED, SHA256_HEX  # noqa: PLC0415

    # The id is from the file: only one of the expected form is quoted, even in part.
    seal = f"{named[:16]}…" if SHA256_HEX.fullmatch(named) else NOT_WELL_FORMED
    return f"checkpoint was written beside seal {seal}, which this capsule does not carry"
