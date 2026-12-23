"""A seal removed without a record reads as tampering when the log says the run was sealed.

The log is append-only and holds an entry per seal, with the run's ``run_id`` and its
sorted evidence digests. A capsule whose ``.seal/`` is gone, with no
unseal record explaining the removal, but whose ``run_id`` is in that log, was sealed
and is no longer. That is tampering, not "never sealed".

The match is on ``run_id``. The digest set only words the finding: matching on it as a
condition would let whoever removes the seal also rewrite ``capsule.yaml``'s digests
and clear the finding. Matching a single digest is wrong too: identical or empty files
are shared across runs.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Protocol

from novafabric._bounded_yaml import safe_load
from novafabric._capsule_fs import CapsuleEntryError, read_capsule_file
from novafabric._oneline import visible

_OPERATION = "removed seal check"


class RunLog(Protocol):
    """The part of a Merkle log this check reads."""

    def run_entries(self, run_id: str) -> list[dict[str, Any]]: ...


def capsule_manifest(capsule_dir: Path) -> dict[str, Any] | None:
    """The capsule's ``capsule.yaml`` as a mapping, or None when it cannot be read."""
    try:
        manifest = safe_load(read_capsule_file(capsule_dir, "capsule.yaml", operation=_OPERATION))
    except (OSError, ValueError, CapsuleEntryError):
        return None
    return manifest if isinstance(manifest, dict) else None


def removed_seal_finding(capsule_dir: Path, log: RunLog) -> str | None:
    """Why a capsule without ``.seal/`` is tampered with, or None when the log names no run.

    The caller has already established that no unseal record explains the removal.
    """
    from novafabric.trust.novaseal import _run_identity  # noqa: PLC0415

    manifest = capsule_manifest(capsule_dir)
    if manifest is None:
        return None
    run_id = manifest.get("run_id")
    if not isinstance(run_id, str) or not run_id:
        return None
    entries = log.run_entries(run_id)
    if not entries:
        return None
    recorded = _run_identity(manifest).get("evidence_sha256")
    same_evidence = recorded is not None and any(
        entry.get("evidence_sha256") == recorded for entry in entries
    )
    evidence = (
        "The capsule's evidence still matches what was sealed."
        if same_evidence
        else "The capsule's evidence does not match what was sealed."
    )
    return (
        f"run {run_id} was sealed (the NovaSeal log holds its seal), but .seal/ is gone and "
        f"no unseal record explains it: this is tampering, not an unseal. {evidence}"
    )


def unexplained_seal_finding(capsule_dir: Path) -> str | None:
    """Why the kept seals of a capsule with no ``.seal/`` are unexplained, or None.

    A seal renamed away with no record naming it is not "never sealed": ``nova verify``
    reports it, so the exports and ``nova assure`` must too. No log is needed. A record
    that cannot be used explains nothing.
    """
    from novafabric.capsule._unseal import (  # noqa: PLC0415
        UnsealError,
        kept_seal_names,
        unseal_state,
    )

    try:
        state = unseal_state(capsule_dir)
    except UnsealError as exc:
        kept = visible(", ".join(kept_seal_names(capsule_dir)))
        return f"capsule is not sealed, {kept}/ is a kept seal, and {exc}" if kept else None
    if state is None or not state.unexplained:
        return None
    return state.unexplained_message


def removed_seal_finding_here(capsule_dir: Path) -> str | None:
    """The tampering finding against this host's configured log, or None.

    None when a recorded removal (or a kept seal nothing names) explains the missing
    seal, when no log is configured or readable, or when the log names no run. Read-only:
    it never creates a log.
    """
    import sqlite3  # noqa: PLC0415

    from novafabric.capsule._unseal import UnsealError, unseal_state  # noqa: PLC0415
    from novafabric.trust.novaseal.config import (  # noqa: PLC0415
        SealConfigError,
        resolve_merkle_db_uri,
    )
    from novafabric.trust.novaseal.merkle import (  # noqa: PLC0415
        MerkleError,
        open_existing_merkle_log,
    )

    try:
        state = unseal_state(capsule_dir)
    except UnsealError:
        state = None
    if state is not None and (state.event is not None or state.unexplained):
        return None
    try:
        log = open_existing_merkle_log(resolve_merkle_db_uri(), read_only=True)
    except (SealConfigError, MerkleError, sqlite3.DatabaseError, OSError, ValueError):
        return None
    if log is None:
        return None
    try:
        return removed_seal_finding(capsule_dir, log)
    except (MerkleError, sqlite3.DatabaseError, OSError, ValueError):
        return None
    finally:
        log.close()
