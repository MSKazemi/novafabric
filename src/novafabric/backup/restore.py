"""Restore a local-profile backup set (ADR-0181 second slice, experimental).

``restore_backup`` implements the spec's normative restore order
(``the private design/spec/backup-restore-v0.md`` §Restore procedure) for the LOCAL
(SQLite) profile:

1. **Verify the set first** — a set that fails ``verify_backup`` is refused
   before the target home is touched. There is deliberately no way to skip
   this (a restore that is not verified is not a restore).
2. **Prepare the target home** — a non-empty home is refused unless ``force``,
   and even then nothing is silently clobbered: every path the set would
   overwrite is moved into a timestamped ``.pre-restore-…/`` directory first.
   Legal holds beside a capsule store that this takes out of reach are copied
   into ``<home>/registries`` before it; a destination behind a link that does
   not resolve refuses the restore before anything is moved.
3. **Extract members** — path-traversal-safe: only paths listed in the
   manifest are extracted, absolute and ``..`` paths are rejected, and the
   normative key-material deny-filter applies again (defense in depth).
   A capsule that a retention purge erased after the set was taken is not
   restored, nor are its stored scores or index rows (:func:`_erased_since`).
   After such a purge a knowledge graph kept in a capsule store is not restored
   either: it is rebuilt from the capsules (:func:`_is_graph_member`).
   Holds, WORM locks, policies and erasure records that the home already has are
   never overwritten: what can only grow is merged, and anything else of the set
   that differs fails the restore (:mod:`novafabric.backup.live_state`).
   A set holds regular files only, so each restored capsule then gets back
   the format's required ``inputs/`` and ``outputs/`` directories when they
   are missing (an empty directory is not a member of any set).
4. **Migrations** — the registry bootstrap DDL is idempotent and additive, so
   it is re-applied programmatically to bring an older snapshot to head.
5. **Crypto-shred replay (NORMATIVE, ADR-0181 D4)** — every applied
   ``CRYPTO_SHRED`` record in the retention decision log is re-applied against
   the restored DEK store: a DEK the log says was destroyed is destroyed again
   if the backup (or surrounding state) resurrected it. Shredded stays
   shredded, deterministically, before the restore is declared done. Only a log
   whose audit hash chain verifies may destroy a key, each record's erasure
   receipt must name the shredded item, and an active legal hold stops every
   destruction (the step then fails: the hold wins, D4 is reported unmet).
   A completed erasure logged without a key fingerprint, or recorded only in the
   erasure queue, is then applied again where the records prove which key it
   destroyed; otherwise the restore fails and names it
   (:func:`_check_recorded_erasures`).
6. **Verification chain** — the doctor storage check and, when a Merkle log
   exists under the home, ``seal log verify`` — run programmatically. The
   restore is complete ONLY when verification passes (ADR-0181 D6).

``pg-dump`` sets are restored automatically since ADR-0217: pre-flight refuses
a non-empty target DB without ``--force`` (and takes a safety dump with it),
``pg_restore --clean --if-exists --single-transaction --no-owner
--no-privileges`` into an empty target makes failure atomic. With ``--force``
over a database that has tables, one ``psql --single-transaction`` script
replaces the dump's schemas and replays the dump instead (it needs ``psql``,
and a pre-flight refuses a schema holding an extension or a script psql could
run a meta-command from). Then ``alembic upgrade head`` on both
the MetadataStore and the registry track (ADR-0211 D4),
manifest-anchored row-count verification, and RLS re-application + proof run
as recorded steps. The DSN is never logged, never stored, and scrubbed from
every surfaced error.
"""

from __future__ import annotations

import contextlib
import errno
import json
import logging
import os
import re
import shlex
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import partial
from pathlib import Path, PurePosixPath
from typing import IO, TYPE_CHECKING, Callable, Iterator, Optional, Sequence, Union

if TYPE_CHECKING:  # pragma: no cover
    from novafabric.object_capsule_store.worm.base import WormAdapter
    from novafabric.pii.erasure_queue import UnreadableErasureRequest

from novafabric._command_line import gap, nova_command
from novafabric._dsn import connect_bounds, libpq_args
from novafabric._oneline import printable
from novafabric._safe_path import file_is_there, fsync_dir, leads_through_broken_link
from novafabric._sqlite_util import read_database, refuse_database_in_sealed_capsule
from novafabric._stored_record import text_or_bytes
from novafabric.backup._archive import open_set
from novafabric.backup.access_replay import replay_removed_access
from novafabric.backup.coverage import (
    AUDIT_ARC,
    CAPSULE_DIR_ARC,
    CAPSULE_DIR_ORIGIN,
    ERASURE_QUEUE_DB,
    EXTERNAL_PREFIX,
    HOME_CAPSULE_TREES,
    LEGACY_HOLDS,
    PREVIOUS_LOGS,
    RECORD_PATHS,
    REGISTRIES_DIR,
    SEAL_CONFIG_ENV,
    capsule_stores,
    default_audit_log_path,
    resolve_origin_root,
    strip_external_prefix,
)
from novafabric.backup.create import (
    PG_DUMP_MEMBER as _PG_DUMP_MEMBER,
)
from novafabric.backup.create import (
    _database_error_text,
    _dsn_from_env,
    _redact_dsn,
    _run_pg_dump,
    _without_dsn,
    is_denied,
)
from novafabric.backup.live_state import merge_live_state
from novafabric.backup.models import (
    PROFILE_LOCAL_FULL,
    PROFILE_MANIFEST_ONLY,
    PROFILE_PG_DUMP,
    BackupManifest,
    BackupMember,
    RestoreResult,
    RestoreStepResult,
    VerifyResult,
)
from novafabric.backup.seal_restore import (
    PackedSealConfig,
    key_destinations,
    read_packed_seal_config,
    seal_problems,
)
from novafabric.backup.verify import BackupVerifyError, read_manifest, verify_backup
from novafabric.capsule._manifest_write import SealedCapsuleError, check_export_directory
from novafabric.pii.dek.store import (
    DAMAGED_KEY_DOC,
    ErasureReceipt,
    keep_unrecorded_erasures,
    read_unrecorded_erasures,
)
from novafabric.pii.erasure_audit import named_fingerprints, read_erasure_note
from novafabric.retention.actions import RECEIPT_NOT_WRITTEN, bounded_names
from novafabric.retention.derived import drop_index_rows
from novafabric.retention.holds import (
    RETENTION_POLICY_FILENAME,
    UNRESOLVED_LINK_REASON,
    WORM_DB_FILENAME,
    HoldStoreError,
    RegistryStateUnreadableError,
    capsule_base_holds_roots,
    carry_holds,
    deletion_guard,
    entry_present,
    link_does_not_resolve,
    read_holds_to_carry,
    unread_holds_line,
)
from novafabric.retention.models import (
    PURGE_RESIDUE_REASON,
    RetentionActionRecord,
    shred_receipt_name,
)
from novafabric.retention.worm_state import WormStateUnavailableError, read_worm_locks

logger = logging.getLogger(__name__)

#: Where displaced pre-existing data goes under the home when ``force`` is used.
_PRE_RESTORE_PREFIX = ".pre-restore-"

#: Files SQLite and DuckDB keep beside a database that hold part of its content.
#: They move aside with it: one left behind is replayed into the restored database.
_DB_SIDECAR_SUFFIXES = ("-wal", "-shm", "-journal", ".wal")

#: Retention decision-log event type carrying RetentionActionRecord payloads.
_RETENTION_EVENT = "retention.action"
#: ``nova pii erase``, ``POST /api/compliance/pii/erase`` and the erasure queue.
_ERASURE_EVENT = "erasure.request"
#: The line a person completes to erase a subject again after a restore.
_ERASE_AGAIN = nova_command(
    "nova pii erase", gap("subject"), options=[("--retention-months", "0")]
)
#: The per-subject key store, under the home.
DEK_DB = "dek.db"
_FINGERPRINT_RE = re.compile(r"^sha256:[0-9a-f]{64}$")

#: Reason of a shred record whose key an earlier shred had destroyed (``retention.actions``).
_ALREADY_SHREDDED = "already_shredded"

#: The directories every capsule must have, even when empty: ``nova validate``
#: requires them, and the capture tamper sweep recreates the same set. A backup
#: set holds regular-file members only, so an empty one never travels in it.
CAPSULE_REQUIRED_DIRS: tuple[str, ...] = ("inputs", "outputs")

#: A directory holding this file is a capsule root (the marker ``nova validate`` uses).
_CAPSULE_MARKER = "capsule.yaml"



class RestoreError(Exception):
    """Raised when a restore cannot proceed (the target home is left untouched
    for pre-extraction failures)."""


class PgRestoreNotFoundError(RestoreError):
    """``pg_restore`` is not on PATH — pg restore needs the Postgres client tools."""


class PsqlNotFoundError(PgRestoreNotFoundError):
    """``psql`` is not on PATH — ``--force`` over a populated database needs it."""


def _failed_result(
    verdict: VerifyResult,
    home: Path,
    steps: list[RestoreStepResult],
    moved_aside: Optional[Path],
    notices: list[str],
) -> RestoreResult:
    return RestoreResult(
        ok=False,
        set_id=verdict.set_id,
        profile=verdict.profile,
        home=str(home),
        steps=steps,
        moved_aside=str(moved_aside) if moved_aside else None,
        notices=notices,
    )


def _uncovered_holds_notice(manifest: BackupManifest, home: Path) -> Optional[str]:
    """Said when the set was made by a release that never looked for legal holds.

    A set that looked has a ``registries`` coverage row, ``absent`` when there were none.
    v0.122.0 wrote no row and named nothing, so its silence proves nothing.
    """
    if any(row.component == REGISTRIES_DIR for row in manifest.coverage) or any(
        _is_registry_member(m) for m in manifest.members
    ):
        return None
    return (
        "This backup does not cover legal holds, WORM locks, retention policies, sessions, "
        "replays, Evidence Bundles (evidence/, the signed bundles exported from the "
        "dashboard) or signed promotion bundles (promote/), and did not say so when it was "
        "made (backups of v0.122.0 and earlier). "
        "A capsule that was on hold in the old home is not on hold here, unless "
        f"{home / REGISTRIES_DIR} already has that hold. Copy {REGISTRIES_DIR}/, "
        "sessions/, replays/, evidence/ and promote/ from the old home before you delete "
        "anything."
    )


def _left_out_holds_notice(manifest: BackupManifest, home: Path) -> Optional[str]:
    """Said when the set's own coverage names legal holds it did not take along.

    They lay in a legacy place, or could not be looked for. The backup said so to whoever
    made it; this says it to whoever restores.
    """
    found = [
        printable(row.detail or "no detail given")
        for row in manifest.coverage
        if row.component == LEGACY_HOLDS and row.status == "skipped"
    ]
    if not found:
        return None
    return (
        f"This backup left out legal holds, or could not look for them: {'; '.join(found)}. "
        "A capsule that was on hold only there is not on hold here, unless "
        f"{home / REGISTRIES_DIR} already has that hold. Put those holds into "
        f"{home / REGISTRIES_DIR} before you delete anything."
    )


def _left_out_logs_notice(manifest: BackupManifest) -> Optional[str]:
    """Said when the set's own coverage names earlier seal logs it did not take along."""
    found = [
        printable(row.detail or "no detail given")
        for row in manifest.coverage
        if row.component == PREVIOUS_LOGS and row.status == "skipped"
    ]
    if not found:
        return None
    return f"This backup does not hold every seal log: {'; '.join(found)}."


def _left_out_keys_notice(manifest: BackupManifest) -> Optional[str]:
    """Said when keys are restored and the set says that it left some out."""
    mark = "NOT in this set"
    found = [
        printable(detail[detail.index(mark) :])
        for row in manifest.coverage
        if row.component == "keys" and mark in (detail := row.detail or "")
    ]
    if not found:
        return None
    return f"This backup does not hold every key file: {'; '.join(found)}."


def _seal_config_step(
    seal: PackedSealConfig,
    home: Path,
    members: list[BackupMember],
    roots: dict[str, Optional[Path]],
    *,
    default_location: bool,
) -> RestoreStepResult:
    """Whether the restored seal configuration finds the keys that came with it."""
    named = os.environ.get(SEAL_CONFIG_ENV)
    read_by_capture = Path(named) if named else home / "novaseal.yaml"
    problems = seal_problems(
        seal,
        home,
        {m.path: _dest_for(m, home, roots) for m in members if m.origin == "seal-config"},
        config_read_by_capture=read_by_capture if default_location else None,
    )
    if not problems:
        return RestoreStepResult(
            name="seal-config",
            ok=True,
            detail="novaseal.yaml names the restored key and certificate",
        )
    return RestoreStepResult(
        name="seal-config",
        ok=False,
        detail=(
            f"{'; '.join(problems)}. Until that is fixed, new capsules are not sealed as "
            "before: move the files to the paths novaseal.yaml names, or change the paths "
            "in it"
        ),
    )


def restore_backup(
    set_path: Path,
    *,
    home: Path,
    force: bool = False,
    decision_log_path: Optional[Path] = None,
    restore_keys: bool = False,
    audit_log_path: Optional[Path] = None,
    keyring_dir: Optional[Path] = None,
    seal_config_dir: Optional[Path] = None,
    dsn: Optional[str] = None,
    adapter: Optional[object] = None,
    backend: Optional[str] = None,
    sample: int = 0,
    capsule_dir: Optional[Path] = None,
    signer_key: Optional[str] = None,
) -> RestoreResult:
    """Restore the local-profile backup set at *set_path* into *home*.

    Args:
        set_path: Backup-set archive (``.tar.gz``) produced by ``create_backup``.
        home: Target NovaFabric home directory.
        force: Allow restoring into a non-empty home (or over existing
            external-origin files such as the audit log). Displaced data is
            moved into a timestamped ``.pre-restore-…/`` directory, never
            deleted.
        decision_log_path: Retention decision log (hash-chained audit JSONL)
            to replay crypto-shreds from. Defaults to the deployment's audit
            log path — which, when the set carried the audit log, is exactly
            where it was just restored.
        restore_keys: ADR-0216 D4 — restore ``key_material`` members. Default
            OFF: key members in the set are skipped (with a step detail), so
            key restoration requires an explicit opt-in on BOTH sides.
        audit_log_path: Audit-log destination override (tests / relocated
            deployments). Defaults to the deployment's audit log path.
        keyring_dir: Keyring destination override (tests).
        seal_config_dir: ``novaseal.yaml``/PEM destination override; defaults
            to the target home.
        capsule_dir: Destination of ``capsule-dir`` members (a capsule store that
            lived outside the home when the set was taken). Default: the capture
            rule on the target, ``NOVAFABRIC_CAPSULE_DIR`` else ``<home>/capsules``.
        signer_key: ADR-0331 pinned signer fingerprint (``sha256:<hex>``, see
            :func:`novafabric.backup.verify.resolve_signer_key`). When given, a
            set not signed with that key fails step 1 and nothing is written.

    Returns:
        A :class:`RestoreResult`; ``ok`` is True only when every step —
        including the closing verification chain — passed.

    Raises:
        RestoreError: verification of the set failed, the profile is not
            restorable in this slice, the home is non-empty without *force*,
            a WORM lock beside a store link that *force* replaces would no
            longer be read, or a member path is unsafe. In all these cases the
            target home has not been modified. A member that is refused only when
            it is written also raises: by then the holds are put back and the
            shreds replayed, and the message says not to use the home.
    """
    home = home.expanduser()
    try:
        check_export_directory(home)
    except SealedCapsuleError as exc:
        raise RestoreError(str(exc)) from exc
    steps: list[RestoreStepResult] = []

    # --- 1. verify the set first (abort before touching the home) -----------
    verdict = _verify_set(set_path, signer_key=signer_key)
    steps.append(
        RestoreStepResult(
            name="verify-set",
            ok=True,
            detail=(
                f"{len(verdict.ok_members)}/{len(verdict.checks)} members ok; "
                f"signing: {verdict.signing_status}"
                + ("; signer key matches the pinned key" if verdict.signer_pinned else "")
            ),
        )
    )

    # ADR-0217 D1: the VERIFIED manifest's profile drives dispatch — there is
    # no restore-side --profile flag.
    if verdict.profile == PROFILE_MANIFEST_ONLY:
        from novafabric.backup.restore_manifest import restore_manifest_backup

        resolved_adapter = _resolve_object_store_adapter(adapter, backend)
        return restore_manifest_backup(
            set_path,
            home=home,
            adapter=resolved_adapter,
            force=force,
            decision_log_path=decision_log_path,
            audit_log_path=audit_log_path,
            sample=sample,
        )
    is_pg = verdict.profile == PROFILE_PG_DUMP
    if verdict.profile not in (PROFILE_LOCAL_FULL, PROFILE_PG_DUMP):
        raise RestoreError(
            f"Set {verdict.set_id} has profile {verdict.profile!r} — only the "
            f"{PROFILE_LOCAL_FULL!r}, {PROFILE_PG_DUMP!r}, and "
            f"{PROFILE_MANIFEST_ONLY!r} profiles are restorable."
        )

    manifest = read_manifest(set_path)
    said = (
        _uncovered_holds_notice(manifest, home),
        _left_out_holds_notice(manifest, home),
        _left_out_logs_notice(manifest),
        _left_out_keys_notice(manifest) if restore_keys else None,
    )
    notices = [notice for notice in said if notice]

    # Pg pre-flight runs BEFORE anything is touched (ADR-0217 D4).
    resolved_dsn: Optional[str] = None
    target_tables = 0
    if is_pg:
        resolved_dsn = _resolve_restore_dsn(dsn)
        _require_psycopg()
        _require_pg_restore()  # before extraction: the set's key store would go unreplayed
        target_tables = _check_target_db(resolved_dsn, force=force)
        replaced: list[str] = []
        if target_tables:
            # Everything a --force restore over tables can refuse is checked
            # here, before the home, the safety dump or any extraction.
            replaced = _preflight_replace(set_path, resolved_dsn)
        steps.append(
            RestoreStepResult(
                name="check-target-db",
                ok=True,
                detail=(
                    f"target {_redact_dsn(resolved_dsn)}: {target_tables} "
                    "pre-existing table(s)"
                    + (" — safety dump will be taken" if target_tables else "")
                    + (
                        f"; schemas to replace: {', '.join(replaced)} (pre-flight passed)"
                        if replaced
                        else ""
                    )
                ),
            )
        )
    for member in manifest.members:
        _reject_unsafe_member(member.path, allow_keys=manifest.includes_keys)
        _reject_misplaced_member(member)
    _reject_non_regular_members(set_path, [m.path for m in manifest.members])
    _reject_member_path_collisions(manifest.members)

    roots = {
        "audit_log_path": audit_log_path,
        "keyring_dir": keyring_dir,
        "seal_config_dir": seal_config_dir if seal_config_dir is not None else home,
        "capsule_dir": capsule_dir,
    }
    restorable = [
        m for m in manifest.members
        if m.kind != "key_material" or restore_keys
    ]
    skipped_keys = len(manifest.members) - len(restorable)
    # Read before anything is moved aside, which takes the live decision log with it.
    decision_log = decision_log_path or audit_log_path or default_audit_log_path()
    decision_logs = _decision_logs_or_refuse(home, decision_log)
    erased = _erased_since(set_path, manifest, decision_logs)
    # The pg dump member is restored into the DATABASE, never into the home.
    pg_dump_member = next(
        (m for m in restorable if is_pg and m.path == _PG_DUMP_MEMBER), None
    )
    restorable = [m for m in restorable if m is not pg_dump_member]
    # A key goes where the set's novaseal.yaml names it, which is where capture looks.
    seal = read_packed_seal_config(set_path, restorable)  # None without --restore-keys
    if seal is not None:
        taken = {
            _dest_for(m, home, roots).resolve() for m in restorable if m.origin != "seal-config"
        }
        roots.update(key_destinations(seal, home, taken))
    # What is moved aside follows the whole set; an erased capsule is only never
    # written, so a live file under its id stays where it is.
    set_members = restorable
    restorable = [m for m in set_members if _erased_capsule(m, erased) is None]
    erased_in_set = sorted(
        {run_id for m in set_members if (run_id := _erased_capsule(m, erased))}
    )
    # The graph in the set was written before the purge: it can hold the erased runs.
    graph_members = [
        m.path for m in restorable if erased and _is_graph_member(m, home, roots)
    ]
    restorable = [m for m in restorable if m.path not in graph_members]
    # Holds, WORM locks and policies are never overwritten: a hold placed after the
    # backup must survive a restore. What the set has of them is merged (step 3).
    live_registry_files = {
        m.path for m in restorable if _is_registry_member(m) and os.path.lexists(home / m.path)
    }
    # Erasure and import records follow the same rule.
    live_records = {
        m.path for m in restorable if _is_record_member(m) and os.path.lexists(home / m.path)
    }

    # Read before anything is moved aside: moving the home can take a store, or
    # the link to it, out of reach of the holds beside it.
    held_before = _active_hold_ids(home, capsule_dir)

    # --- 2. prepare the target home (and external destinations) -------------
    # A record is never moved aside (its top-level directory holds other things).
    # An absent queue database is listed so that stale sidecars of it are.
    home_paths = [
        m.path
        for m in set_members
        if m.origin == "home"
        and not _is_registry_member(m)
        and (not _is_record_member(m) or m.path == ERASURE_QUEUE_DB)
        and m.path not in live_records
    ]
    moving = _entries_to_move(home, home_paths) if force else []
    _reject_unresolved_destinations(
        home,
        [m for m in restorable if m.path not in live_registry_files | live_records],
        roots,
        moving,
    )
    carried = _carry_holds_from_replaced_store(home, capsule_dir, moving, restorable)
    moved: list[Path] = []
    moved_aside: Optional[Path] = None
    # Files are moved and written from here on: an error has to become a report.
    try:
        moved_aside = _prepare_home(home, home_paths, force=force, moved=moved)
        moved_aside = _prepare_external(
            home, restorable, roots, force=force, pre_restore=moved_aside, moved=moved
        )
        steps.append(
            RestoreStepResult(
                name="prepare-home",
                ok=True,
                detail=(
                    (
                        f"pre-existing data moved to {moved_aside}"
                        if moved_aside
                        else f"target home {home} ready"
                    )
                    + carried.detail
                ),
                command=carried.command,
            )
        )

        # ADR-0217 D4: the database analogue of move-aside is a safety dump.
        if is_pg and target_tables > 0:
            if moved_aside is None:
                moved_aside = _new_aside_dir(home)
            steps.append(_safety_dump_db(resolved_dsn or "", moved_aside))
            if not steps[-1].ok:
                return _failed_result(verdict, home, steps, moved_aside, notices)

        # --- 3. extract members (manifest-listed paths only) --------------------
        # Merged first: a restore that stops part-way then has the set's holds too.
        merged = merge_live_state(
            set_path,
            home,
            [m for m in restorable if m.path in live_registry_files | live_records],
            taken_at=manifest.created_at,
        )
        restorable = [
            m for m in restorable if m.path not in live_registry_files | live_records
        ]
        extracted = _extract_members(set_path, home, restorable, roots)
        # Again: a registry file from the set may have been written where a hold was copied.
        carry_holds(home / REGISTRIES_DIR, carried.lines)
        detail = f"{extracted} member(s) extracted"
        if erased_in_set:
            detail += (
                f"; {len(erased_in_set)} capsule(s) NOT restored: a retention purge erased them "
                f"after this set was taken ({bounded_names(erased_in_set)}); they remain only "
                "in the set"
            )
        if graph_members:
            detail += (
                f"; knowledge graph NOT restored ({bounded_names(graph_members)}): it may hold "
                "capsules that a retention purge erased after this set was taken. Ingest the "
                "restored capsules again: `nova serve` does it, or run `nova kg ingest --all "
                "--path <graph file>`"
            )
        replaced_in_set = _conflicting_copies(home, restorable, roots)
        if replaced_in_set:
            detail += (
                f"; {len(replaced_in_set)} file(s) are in the set twice with different content "
                "(capsules/ and the external capsule store): the later copy was written, the "
                "other stays only in the set "
                f"({', '.join(replaced_in_set[:5])})"
            )
        if live_registry_files:
            detail += (
                f"; {len(live_registry_files)} live {REGISTRIES_DIR}/ file(s) kept, not "
                "overwritten (holds, WORM locks and policies are never rolled back)"
            )
        if live_records:
            detail += (
                f"; {len(live_records)} live erasure and import record file(s) kept, not "
                "overwritten"
            )
        detail += "".join(f"; {note}" for note in merged.applied)
        recreated = _recreate_required_capsule_dirs(home, restorable, roots)
        if recreated:
            detail += (
                f"; {recreated} empty capsule director{'y' if recreated == 1 else 'ies'} "
                f"recreated ({'/, '.join(CAPSULE_REQUIRED_DIRS)}/)"
            )
        if skipped_keys:
            detail += (
                f"; {skipped_keys} key member(s) SKIPPED — pass --restore-keys to "
                "restore key material"
            )
        steps.append(RestoreStepResult(name="extract", ok=True, detail=detail))
        if merged.not_applied:
            steps.append(_not_applied_step(set_path, merged.not_applied))

        # --- 3b. pg profile: restore the dump into the target DB (ADR-0217) -----
        if is_pg:
            if pg_dump_member is None:
                steps.append(
                    RestoreStepResult(
                        name="pg-restore",
                        ok=False,
                        detail=f"pg-dump set has no {_PG_DUMP_MEMBER} member",
                    )
                )
            else:
                try:
                    steps.append(
                        _run_pg_restore(
                            set_path,
                            resolved_dsn or "",
                            manifest,
                            replace_existing=target_tables > 0,
                        )
                    )
                except Exception as exc:  # noqa: BLE001 - a tool's output included, any of it
                    steps.append(
                        RestoreStepResult(
                            name="pg-restore",
                            ok=False,
                            detail=_without_dsn(f"{type(exc).__name__}: {exc}", resolved_dsn or ""),
                        )
                    )
            if not steps[-1].ok:
                # The set's registry is in the home already, removed keys and all.
                if any(m.path == "registry.db" for m in restorable):
                    steps.extend(
                        _replay_access_removals(home, moved_aside, manifest.created_at)
                    )
                steps.append(_replay_did_not_run(home))
                return _failed_result(verdict, home, steps, moved_aside, notices)
            steps.append(_run_pg_migrations(resolved_dsn or ""))

        # --- 4. migrations to head ----------------------------------------------
        steps.append(_run_migrations(home))
        if any(m.path == "registry.db" for m in restorable):
            steps.extend(_replay_access_removals(home, moved_aside, manifest.created_at))
        index_dbs = {m.path for m in restorable} & {"registry.db", "metadata.db"}
        if erased and (index_dbs or is_pg):
            stores = {home / name for name in HOME_CAPSULE_TREES} | {
                resolve_origin_root(CAPSULE_DIR_ORIGIN, home, capsule_dir=capsule_dir)
            }
            steps.append(
                _replay_capsule_erasures(
                    home, sorted(erased), index_dbs, is_pg=is_pg, stores=sorted(stores)
                )
            )

        # --- 5. NORMATIVE crypto-shred replay (ADR-0181 D4) ----------------------
        # Default decision log = the deployment audit-log path; when the set
        # carried the audit log it was just restored there, so a fresh-machine DR
        # restore replays the shreds it brought along. CRUCIALLY, when a LIVE
        # audit log was moved aside by --force, it is a superset of the restored
        # (older) one — shreds applied AFTER the backup was taken live only there.
        # The same holds for the log every EARLIER --force restore into this home
        # moved aside: the log restored over it never held those shreds. All are
        # replayed; replay is idempotent, so the union is safe and the only correct
        # choice (D4: shredded stays shredded).
        steps.extend(
            _replay_destructions(
                home,
                decision_log,
                set_taken_at=(
                    manifest.created_at if any(m.path == DEK_DB for m in restorable) else None
                ),
                record_log=audit_log_path or default_audit_log_path(),
                capsule_dir=capsule_dir,
                held_before=held_before,
            )
        )

        # --- 6. ratchet epoch-regression handling (ADR-0216 D5) -----------------
        steps.append(_ratchet_advance(home, audit_log_path or default_audit_log_path()))

        if seal is not None:
            steps.append(
                _seal_config_step(
                    seal, home, restorable, roots, default_location=seal_config_dir is None
                )
            )

        # --- 7. verification chain (restore complete ONLY when this passes) -----
        if is_pg:
            steps.append(_verify_pg_counts(resolved_dsn or "", manifest))
            steps.append(_verify_pg_rls(resolved_dsn or ""))
        steps.append(_verify_storage(home, is_pg=is_pg))
        steps.append(_verify_seal_log(home))
        steps.append(_verify_state_dbs(home, restorable))

        return RestoreResult(
            ok=all(step.ok for step in steps),
            set_id=verdict.set_id,
            profile=verdict.profile,
            home=str(home),
            steps=steps,
            moved_aside=str(moved_aside) if moved_aside else None,
            notices=notices,
        )
    except Exception as exc:  # noqa: BLE001 - whatever it is, the operator needs the report
        prepared = any(step.name == "prepare-home" for step in steps)
        if not prepared and not moved:
            raise  # nothing was moved or written: a refusal, or an error to be told as it is
        if moved_aside is None and moved:
            moved_aside = home / moved[0].relative_to(home).parts[0]
        stopped = _stopped_restore(
            exc,
            steps,
            home=home,
            carried=carried,
            decision_log=decision_log,
            record_log=audit_log_path or default_audit_log_path(),
            set_taken_at=(
                manifest.created_at
                if prepared and any(m.path == DEK_DB for m in restorable)
                else None
            ),
            capsule_dir=capsule_dir,
            held_before=held_before,
            dsn=resolved_dsn,
            purged=bool(erased),
            replay_access=(
                partial(_replay_access_removals, home, moved_aside, manifest.created_at)
                if prepared and any(m.path == "registry.db" for m in restorable)
                else None
            ),
        )
        if isinstance(exc, RestoreError):  # a refused member stays a refusal
            raise _refusal(exc, steps, stopped) from exc
        steps.extend(stopped)
        return _failed_result(verdict, home, steps, moved_aside, notices)


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------

def _not_applied_step(set_path: Path, not_applied: list[str]) -> RestoreStepResult:
    """The failed step for what the set holds and the home does not have after it."""
    return RestoreStepResult(
        name="live-state",
        ok=False,
        detail=(
            f"{len(not_applied)} file(s) of this set were NOT applied, because the home has "
            f"its own, which are never overwritten: {'; '.join(not_applied)}. The other steps "
            "ran. Extract the set's copy into an empty directory (`tar -xzf "
            f"{printable(str(set_path))} <path>`), compare, and apply by hand what you need. "
            "A rerun fails at this step again while the files differ"
        ),
    )


def _verify_set(set_path: Path, *, signer_key: Optional[str] = None) -> VerifyResult:
    try:
        verdict = verify_backup(set_path, signer_key=signer_key)
    except BackupVerifyError as exc:
        raise RestoreError(f"Backup set cannot be read: {exc}") from exc
    if not verdict.ok:
        problems = [f"{c.status}: {c.path}" for c in verdict.mismatched + verdict.missing]
        problems.extend(verdict.errors)
        if verdict.signature_verified is False:
            problems.append("DSSE signature verification failed")
        raise RestoreError(
            f"Backup set {verdict.set_id} failed verification — refusing to "
            f"restore ({'; '.join(problems) or 'unknown error'})"
        )
    return verdict


def _reject_unsafe_member(path: str, *, allow_keys: bool = False) -> None:
    pure = PurePosixPath(path)
    if pure.is_absolute() or path.startswith(("/", "\\", "~")) or (
        len(path) > 1 and path[1] == ":"
    ):
        raise RestoreError(f"Unsafe member path in set (absolute): {path!r}")
    if ".." in pure.parts:
        raise RestoreError(f"Unsafe member path in set (traversal): {path!r}")
    if is_denied(pure, allow_keys=allow_keys):
        raise RestoreError(
            f"Set lists excluded path {path!r} — key material must never be "
            "restored from a backup set"
        )


def _reject_misplaced_member(member: BackupMember) -> None:
    """Refuse a member whose path and origin are not as ``create_backup`` writes them.

    The listed path decides what is kept and what is moved aside first, and with the
    origin it decides where the member lands, so the two must agree.
    """
    path = PurePosixPath(member.path)
    if member.origin == "home":
        if path.parts[:1] == (EXTERNAL_PREFIX,):
            raise RestoreError(
                f"Member {member.path!r} is under {EXTERNAL_PREFIX}/ but claims origin "
                "'home' — refusing to restore"
            )
        return
    if len(path.parts) < 3 or path.parts[:2] != (EXTERNAL_PREFIX, member.origin):
        raise RestoreError(
            f"Member {member.path!r} claims origin {member.origin!r} but is not under "
            f"{EXTERNAL_PREFIX}/{member.origin}/"
        )
    if member.origin == "audit" and str(path) != AUDIT_ARC:
        raise RestoreError(f"Member {member.path!r}: the only audit member is {AUDIT_ARC}")
    # A seal configuration is restored beside the home's own stores: its files are
    # keys, opted into with --restore-keys, and never named like a store.
    if member.origin in ("keyring", "seal-config") and (
        len(path.parts) != 3
        or member.kind != "key_material"
        or path.suffix.startswith((".db", ".duckdb", ".jsonl"))
    ):
        raise RestoreError(
            f"Member {member.path!r} is not a key file of {member.origin!r} — refusing "
            "to restore"
        )


def _reject_non_regular_members(set_path: Path, paths: list[str]) -> None:
    """Refuse a set whose listed member is a link, directory or device entry.

    ``tarfile.extractfile`` resolves a symlink or hard-link entry to the member
    it names, so a crafted set can alias one member's bytes under another
    member's path and still pass the digest check. A set written by
    ``create_backup`` only ever holds regular-file members.
    """
    with open_set(set_path) as tar:
        for path in paths:
            try:
                info = tar.getmember(path)
            except KeyError:
                continue  # verification already reported it missing
            if not info.isreg():
                raise RestoreError(
                    f"Set member {path!r} is not a regular file (tar type "
                    f"{info.type!r}) — a backup set never holds links; refusing to restore"
                )


def _reject_member_path_collisions(members: list[BackupMember]) -> None:
    """Refuse a set that lists a member path that is also a parent of another member.

    ``registries`` and ``registries/a.db`` cannot both be written: one is a file,
    the other needs it as a directory. Each passes every per-member check, so
    without this the restore failed part-way through extraction with an
    ``IsADirectoryError`` or ``FileExistsError`` traceback, after the home was
    prepared and some members written. Archive paths are compared within each
    origin; a pair split across two origins whose roots overlap is not caught
    here. A set written by ``create_backup`` never holds such a pair.
    """
    by_origin: dict[str, set[PurePosixPath]] = {}
    for member in members:
        by_origin.setdefault(member.origin, set()).add(PurePosixPath(member.path))
    for paths in by_origin.values():
        for path in sorted(paths):
            for parent in path.parents:
                if parent != PurePosixPath(".") and parent in paths:
                    raise RestoreError(
                        f"Set lists both {str(parent)!r} and {str(path)!r}: a member "
                        "cannot be a file and a directory — refusing to restore"
                    )


def _write_member_bytes(fh: IO[bytes], dst: Path, *, mode: int = 0o644) -> None:
    """Write *fh* to *dst* at *mode*, never following a symlink at *dst* itself.

    The mode is set on the descriptor before the first byte, so a sensitive
    member (a signing key) is never readable at a wider mode, not even briefly.
    """
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0)
    try:
        fd = os.open(dst, flags, mode)
    except OSError as exc:
        if dst.is_symlink():
            raise RestoreError(
                f"Restore target {dst} is a symlink — refusing to write through it"
            ) from exc
        raise
    try:
        with os.fdopen(fd, "wb") as out:
            # O_CREAT's mode is umask-filtered, and ignored if the file exists.
            os.fchmod(out.fileno(), mode)
            shutil.copyfileobj(fh, out)
            out.flush()
            os.fsync(out.fileno())
    except BaseException:
        # A torn audit log would be moved aside by the retry and break its chain for good.
        with contextlib.suppress(OSError):
            os.unlink(dst)
        raise


def _dest_for(
    member: BackupMember, home: Path, roots: dict[str, Optional[Path]]
) -> Path:
    """Destination path for a member, honoring its origin (ADR-0216 D1).

    *roots* also holds, under its member path, the destination of a single key file.
    """
    if member.origin == "seal-config" and (named := roots.get(member.path)) is not None:
        return named
    if member.origin == "audit" and member.path == AUDIT_ARC:
        # The configured log file itself, not the archive's name in its directory:
        # NOVAFABRIC_AUDIT_LOG_PATH may name any file, and the shred replay reads it.
        return roots.get("audit_log_path") or default_audit_log_path()
    root = resolve_origin_root(
        member.origin,
        home,
        audit_log_path=roots.get("audit_log_path"),
        keyring_dir=roots.get("keyring_dir"),
        seal_config_dir=roots.get("seal_config_dir"),
        capsule_dir=roots.get("capsule_dir"),
    )
    return root / strip_external_prefix(member.path)


def _prepare_external(
    home: Path,
    members: list[BackupMember],
    roots: dict[str, Optional[Path]],
    *,
    force: bool,
    pre_restore: Optional[Path],
    moved: Optional[list[Path]] = None,
) -> Optional[Path]:
    """Never silently overwrite external-origin files (audit log above all).

    An existing destination is refused without *force*; with it, the file is
    moved into the same timestamped ``.pre-restore-…/`` directory as displaced
    home data, under ``external/<origin>/``.
    """
    external = [m for m in members if m.origin != "home"]
    if not external:
        return pre_restore
    for member in external:
        dst = _dest_for(member, home, roots)
        if not dst.exists():
            continue
        if not force:
            raise RestoreError(
                f"Restore target {dst} already exists (member {member.path!r}) — "
                "refusing to overwrite live external state (it may be the "
                "hash-chained audit log). Pass --force to move it aside."
            )
        if pre_restore is None:
            pre_restore = _new_aside_dir(home)
        aside = pre_restore / "external" / member.origin / strip_external_prefix(member.path)
        aside.parent.mkdir(parents=True, exist_ok=True)
        _move_aside(dst, aside, moved)
        fsync_dir(dst.parent)
        fsync_dir(aside.parent)
    return pre_restore


def _is_registry_member(member: BackupMember) -> bool:
    parts = PurePosixPath(member.path).parts
    return member.origin == "home" and parts[:1] == (REGISTRIES_DIR,)


def _is_record_member(member: BackupMember) -> bool:
    path = PurePosixPath(member.path)
    return member.origin == "home" and any(path.is_relative_to(p) for p in RECORD_PATHS)


def _move_aside(src: Path, dst: Path, moved: Optional[list[Path]]) -> None:
    """Move *src* to *dst* and add *dst* to *moved*, leaving no half-written file behind.

    Across file systems a move is a copy. A torn copy of an audit log would break the chain
    check of every later restore. Only a file is removed, and only while *src* is there.
    """
    try:
        shutil.move(str(src), str(dst))
    except OSError:
        if os.path.lexists(src) and not os.path.isdir(src):
            with contextlib.suppress(OSError):
                os.unlink(dst)
        raise
    if moved is not None:
        moved.append(dst)
    # Here and not only in the callers: a later move that fails skips their fsync.
    fsync_dir(dst.parent)


def _prepare_home(
    home: Path,
    member_paths: list[str],
    *,
    force: bool,
    moved: Optional[list[Path]] = None,
) -> Optional[Path]:
    """Refuse a non-empty home unless *force*; move aside what would be written."""
    if not home.exists() or not any(home.iterdir()):
        home.mkdir(parents=True, exist_ok=True)
        return None
    if not force:
        raise RestoreError(
            f"Target home {home} is not empty — refusing to overwrite. "
            "Pass --force to move existing data aside into a "
            f"{_PRE_RESTORE_PREFIX}<timestamp>/ directory."
        )

    pre_restore: Optional[Path] = None
    for name in _entries_to_move(home, member_paths):
        if pre_restore is None:
            pre_restore = _new_aside_dir(home)
        _move_aside(home / name, pre_restore / name, moved)
        if name in ("registry.db", *(f"registry.db{end}" for end in _DB_SIDECAR_SUFFIXES)):
            _close_to_others(pre_restore / name)
    if pre_restore is not None:
        fsync_dir(home)
        fsync_dir(pre_restore)
    return pre_restore


def _close_to_others(moved: Path) -> None:
    """Take group and other permissions from a registry file that was moved aside.

    It can hold webhook signing secrets, and the server's own check looks only at the live
    file. For a link nothing is done: its target was not moved, and others may use it.
    """
    if moved.is_symlink():
        return
    try:
        moved.chmod(moved.stat().st_mode & 0o700)
    except OSError as exc:  # the data is moved already; the restore must go on
        logger.warning("%s can hold webhook secrets and keeps its mode: %s", moved, exc)


def _entries_to_move(home: Path, member_paths: list[str]) -> list[str]:
    """The entries of *home* that a ``--force`` restore of *member_paths* moves aside."""
    top_level = {PurePosixPath(p).parts[0] for p in member_paths}
    sidecars = {
        name + suffix
        for name in top_level
        if name.endswith((".db", ".duckdb"))
        for suffix in _DB_SIDECAR_SUFFIXES
    }
    return [name for name in sorted(top_level | sidecars) if os.path.lexists(home / name)]


def _reject_unresolved_destinations(
    home: Path,
    members: list[BackupMember],
    roots: dict[str, Optional[Path]],
    moving: list[str],
) -> None:
    """Refuse, before anything moves, to write through a link that does not resolve.

    Extraction would otherwise stop part-way (``FileExistsError`` on the link),
    with the home already moved aside. A link that is itself moved aside is fine.
    """
    replaced = [home / name for name in moving]
    seen: set[Path] = set()
    for member in members:
        dst = _dest_for(member, home, roots)
        for path in (dst, *dst.parents):
            if path in seen:
                break
            seen.add(path)
            if link_does_not_resolve(path) and not any(
                path.is_relative_to(entry) for entry in replaced
            ):
                raise RestoreError(
                    f"{path} {UNRESOLVED_LINK_REASON}: nothing can be restored there. "
                    "Mount the storage or fix the link, then restore again. Nothing was "
                    "changed."
                )


@dataclass(frozen=True)
class _CarriedHolds:
    """Hold lines copied into ``<home>/registries``, and what to say about them."""

    lines: dict[str, list[str]]
    detail: str = ""
    #: The command that the detail asks for, printed apart from it.
    command: Optional[str] = None


def _reached_through(store: Path, entries: list[Path]) -> bool:
    """True when the path to *store* goes through one of *entries*, as written or resolved."""

    def readings(path: Path) -> list[Path]:
        written = Path(os.path.abspath(path))
        try:
            return [written, path.resolve()]
        except (OSError, RuntimeError):  # a link loop
            return [written]

    targets = [target for entry in entries for target in readings(entry)]
    return any(path.is_relative_to(t) for path in readings(store) for t in targets)


def _worm_dbs_in(root: Path) -> list[Path]:
    """Every ``<root>/<registry>/worm.db`` entry, a dangling link included.

    Not ``Path.glob``: it leaves out a dangling link, which is a file that cannot
    be read. What cannot be examined is left out, see the caller.
    """
    try:
        entries = [root / name / WORM_DB_FILENAME for name in sorted(os.listdir(root))]
    except OSError:
        return []
    found = []
    for path in entries:
        with contextlib.suppress(RegistryStateUnreadableError):
            if entry_present(path):
                found.append(path)
    return found


def _reject_lost_worm_locks(old_roots: list[Path], canonical: Path) -> None:
    """Refuse, before anything changes, to put a WORM lock out of every reader's sight.

    *old_roots* are the registry locations nothing reads once the store link is
    replaced. A lock there may be left behind only when it has expired, or when
    the ``worm.db`` of the **same** registry under *canonical* locks the capsule at
    least as long: a crypto-shred sweep reads its own registry's file only.

    A location that cannot be looked into (storage not mounted) does not refuse:
    the stand-in hold that :func:`_carry_holds_from_replaced_store` places keeps
    deletion refused, and a restore must work when that storage is lost.
    """
    now = datetime.now(tz=timezone.utc)
    problems: list[str] = []
    for root in old_roots:
        for old in _worm_dbs_in(root):
            kept = canonical / old.parent.name / WORM_DB_FILENAME
            try:
                locks = read_worm_locks([], required=[old])
                binding = {run: until for run, until in locks.items() if until > now}
                covered = read_worm_locks([kept]) if binding else {}
            except WormStateUnavailableError as exc:
                problems.append(f"{exc.path} cannot be read ({exc.reason})")
                continue
            lost = sorted(r for r, until in binding.items() if covered.get(r, now) < until)
            if lost:
                problems.append(
                    f"{old} locks {len(lost)} capsule(s) ({bounded_names(lost)}) that "
                    f"{kept} does not lock as long"
                )
    if problems:
        raise RestoreError(
            "this restore replaces the link to a capsule store, and the WORM locks beside "
            f"that store would no longer be read: {'; '.join(problems)}. Add the locks to "
            f"{canonical}/<registry>/{WORM_DB_FILENAME}, or repair a file that cannot be "
            "read, then restore again (docs/ops/backup-restore.md, 'WORM locks beside a "
            "linked capsule store'). Nothing was changed."
        )


def _carry_holds_from_replaced_store(
    home: Path,
    capsule_dir: Optional[Path],
    moving: list[str],
    members: list[BackupMember],
) -> _CarriedHolds:
    """Copy holds that moving *moving* aside would take out of every reader's sight.

    Holds written by older servers sit beside the capsule store. When a store
    (:func:`capsule_stores`) is reached through a link this restore replaces,
    nothing points at them afterwards, so their active lines go into
    ``<home>/registries`` first. A location that cannot be read becomes a hold of
    its own, in every registry the restored home has: in doubt, a hold stays in
    force. WORM locks there are not copied: one still in force refuses the restore
    (:func:`_reject_lost_worm_locks`).
    """
    replaced = [home / name for name in moving]
    canonical = home / REGISTRIES_DIR
    # By real path: stores that share a parent must not have their holds copied twice.
    by_real_path: dict[str, Path] = {}
    for store in capsule_stores(home, capsule_dir):
        if _reached_through(store, replaced):
            for root in capsule_base_holds_roots(store):
                by_real_path.setdefault(os.path.realpath(root), root)
    by_real_path.pop(os.path.realpath(canonical), None)
    old_roots = list(by_real_path.values())
    if not old_roots:
        return _CarriedHolds({})
    _reject_lost_worm_locks(old_roots, canonical)
    try:
        found = read_holds_to_carry(old_roots)
        lines = {registry: list(kept) for registry, kept in found.lines.items()}
        detail = ""
        command = None
        copied = sum(len(kept) for kept in lines.values())
        if copied:
            detail += (
                f"; {copied} legal hold record(s) beside the replaced capsule store copied "
                f"into {REGISTRIES_DIR}/"
            )
        if found.unread:
            hold_id = f"hold-unread-{os.urandom(4).hex()}"
            registries = {
                PurePosixPath(m.path).parts[1]
                for m in members
                if _is_registry_member(m) and len(PurePosixPath(m.path).parts) > 2
            }
            if canonical.is_dir():
                registries.update(p.name for p in canonical.iterdir() if p.is_dir())
            registries.update(lines, ["restore-unread-holds"])
            for registry in sorted(registries):
                lines.setdefault(registry, []).append(
                    unread_holds_line(hold_id, registry, found.unread)
                )
            detail += (
                f"; legal holds could not be read at {', '.join(found.unread)}: hold "
                f"{hold_id} keeps deletion refused — check the holds and WORM locks "
                "there, then run the command printed below this step"
            )
            command = nova_command("nova hold release", hold_id)
        carry_holds(canonical, lines)
    except (OSError, HoldStoreError, SealedCapsuleError) as exc:
        raise RestoreError(
            "cannot keep the legal holds beside the capsule store that this restore "
            f"replaces ({exc}). Copy them into {canonical}, then restore again. Nothing "
            "was moved aside."
        ) from exc
    left = [
        str(path)
        for root in old_roots
        # A root that cannot be listed yields nothing here; the hold above covers it.
        for path in sorted(root.glob(f"*/{RETENTION_POLICY_FILENAME}"))
    ]
    if left:
        detail += (
            "; WARNING: retention policies beside the replaced store are "
            f"no longer read ({bounded_names(left)}): move them into {REGISTRIES_DIR}/"
        )
    return _CarriedHolds(lines, detail, command)


def _erased_since(
    set_path: Path, manifest: BackupManifest, decision_logs: list[Path]
) -> set[str]:
    """Run ids of capsules a retention purge erased after the set was taken.

    Read from the retention decision logs and from the audit log in the set (a
    purge can run while a set is being written). Only a purge: a ``nova capsule
    delete`` or an API delete is an ordinary delete and is restored. A purge older
    than the set says nothing about what the set holds, which was written later.
    A record whose time cannot be compared counts.

    The log's hash chain is not consulted here: leaving a capsule in the set
    destroys nothing, and a broken chain fails the restore in the replay step.
    """
    erased: set[str] = set()
    try:
        for log_path in decision_logs:
            if file_is_there(log_path):
                erased |= _purged_ids(log_path, manifest.created_at)
        with tempfile.TemporaryDirectory(prefix="nova-restore-log-") as tmp:
            for member in manifest.members:
                if member.origin != "audit" or member.path != AUDIT_ARC:
                    continue
                copy = Path(tmp) / "audit.jsonl"
                with open_set(set_path) as tar:
                    fh = tar.extractfile(member.path)
                    if fh is not None:
                        with fh:
                            _write_member_bytes(fh, copy, mode=0o600)
                        erased |= _purged_ids(copy, manifest.created_at)
    except OSError as exc:
        raise RestoreError(
            f"cannot read the retention decision log ({exc}), so capsules erased since "
            f"the set was taken cannot be told apart. Nothing was changed. {_KEEP_THE_HOME}"
        ) from exc
    return erased


def _purged_ids(log_path: Path, since: str) -> set[str]:
    """``item_id`` of every purge in *log_path* at or after *since* that removed a capsule."""
    purged: set[str] = set()
    for entry in _iter_log_entries(log_path):
        if entry is None or entry.get("event_type") != _RETENTION_EVENT:
            continue
        details = entry.get("details")
        if not isinstance(details, dict) or details.get("action") != "purge":
            continue
        removed = details.get("outcome") == "applied" or (
            details.get("outcome") == "error"
            and str(details.get("reason", "")).startswith(PURGE_RESIDUE_REASON)
        )
        item_id = details.get("item_id")
        if removed and isinstance(item_id, str) and _not_before(details.get("swept_at"), since):
            purged.add(item_id)
    return purged


def _not_before(stamp: object, since: str) -> bool:
    """False only when *stamp* is certainly earlier than *since* (ISO 8601 times)."""
    try:
        return datetime.fromisoformat(
            str(stamp).replace("Z", "+00:00")
        ) >= datetime.fromisoformat(since.replace("Z", "+00:00"))
    except (ValueError, TypeError):  # unreadable, or one of them has no offset
        return True


def _erased_capsule(member: BackupMember, erased: set[str]) -> Optional[str]:
    """The erased run id whose capsule or stored scores *member* is part of."""
    parts = PurePosixPath(member.path).parts
    if member.origin == "home" and parts[:1] and parts[0] in (*HOME_CAPSULE_TREES, "scores"):
        rest = parts[1:]
    elif member.origin == CAPSULE_DIR_ORIGIN and parts[:2] == PurePosixPath(CAPSULE_DIR_ARC).parts:
        rest = parts[2:]
    else:
        return None
    return rest[0] if len(rest) > 1 and rest[0] in erased else None


def _is_graph_member(
    member: BackupMember, home: Path, roots: dict[str, Optional[Path]]
) -> bool:
    """Whether *member* is a graph file, or the ingest tracker, kept in a capsule store.

    That is the default place in the store, or the one ``NOVA_KG_PATH`` names. The
    tracker goes with the graph: it would mark the capsules as ingested.
    """
    tree = _capsule_tree_root(member)
    if tree is None:
        return False
    if PurePosixPath(member.path).relative_to(tree).parts[:2] == (".nova", "kg"):
        return True
    configured = os.environ.get("NOVA_KG_PATH")
    if not configured:
        return False
    graph = Path(configured).resolve()
    path = _dest_for(member, home, roots).resolve()
    names = (graph.name, "ingest_tracker.db")  # each with its write-ahead files
    return path.parent == graph.parent and path.name.startswith(names)


def _replay_capsule_erasures(
    home: Path,
    erased: list[str],
    index_dbs: set[str],
    *,
    is_pg: bool,
    stores: Sequence[Path],
) -> RestoreStepResult:
    """Remove erased runs from the restored index databases.

    As the purge did, except for the lineage and metadata rows of a run that a
    capsule in one of the capsule *stores* still has.
    """
    name = "capsule-erasure-replay"
    try:
        remains, unclear = drop_index_rows(
            erased,
            registry=home / "registry.db" if "registry.db" in index_dbs else None,
            metadata=home / "metadata.db" if "metadata.db" in index_dbs else None,
            stores=stores,
        )
    except (OSError, sqlite3.Error) as exc:
        return RestoreStepResult(
            name=name,
            ok=False,
            detail=(
                f"index rows of {len(erased)} erased capsule(s) "
                f"({bounded_names(erased)}) could not be removed ({exc}) — restore failed"
            ),
        )
    if remains:
        return RestoreStepResult(
            name=name,
            ok=False,
            detail=(
                f"rows of erased capsules ({bounded_names(erased)}) were kept in "
                f"{', '.join(remains)}: the manifest of {bounded_names(unclear)} does not "
                "say which run it has, so it may need them — restore failed. Delete the "
                "rows yourself, or, if that manifest is not from this set, repair it and "
                "restore again"
            ),
        )
    detail = (
        f"{len(erased)} capsule(s) erased by a retention purge since the set was taken "
        f"({bounded_names(erased)}): their index rows were removed from "
        f"{', '.join(sorted(index_dbs)) or 'no restored database'}, except lineage and "
        "metadata rows of a run that another stored capsule has"
    )
    if is_pg:
        detail += (
            "; the restored PostgreSQL database may hold rows for them again — delete "
            "them there"
        )
    return RestoreStepResult(name=name, ok=True, detail=detail)


def _replay_access_removals(
    home: Path, moved_aside: Optional[Path], set_taken_at: str
) -> list[RestoreStepResult]:
    """Keep the keys, tokens and users that were removed since the set was taken removed.

    Read from the registry this restore replaced, from those that earlier restores moved
    aside, and from the deployment's present one (a restore into another directory).
    """
    from novafabric._paths import nova_home  # noqa: PLC0415
    from novafabric.registry.store import get_db_path  # noqa: PLC0415

    target = home / "registry.db"
    current = [moved_aside / "registry.db"] if moved_aside is not None else []
    current.append(get_db_path())
    replaced = [*current, nova_home() / "registry.db"]
    # _decision_logs_or_refuse listed these directories before anything was changed.
    earlier = [
        aside / "registry.db" for root in (home, nova_home()) for aside in _aside_dirs(root)
    ]
    sources: dict[str, Path] = {}
    for db in (*replaced, *earlier):
        if file_is_there(db) and os.path.realpath(db) != os.path.realpath(target):
            sources.setdefault(os.path.realpath(db), db)
    # What happened after the set was taken: the replaced registry, the deployment's present
    # one, and those that a restore moved aside since. The replaced one alone is a copy of
    # the set after a stopped restore, or on a second restore into another directory.
    newer = [sources[real] for db in current if (real := os.path.realpath(db)) in sources]
    newer += [db for db in sources.values() if _moved_aside_since(db, set_taken_at)]
    step = replay_removed_access(
        target, list(sources.values()), newer=newer, set_taken_at=set_taken_at
    )
    return [] if step is None else [step]


def _moved_aside_since(db: Path, since: str) -> bool:
    """Whether *db* is in a ``.pre-restore-…/`` directory that was made after *since*."""
    stamp = db.parent.name.removeprefix(_PRE_RESTORE_PREFIX)
    if stamp == db.parent.name:
        return False
    try:
        moved = datetime.strptime(stamp[:16], "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
        taken = datetime.fromisoformat(since.replace("Z", "+00:00"))
        return moved >= taken.replace(microsecond=0)
    except (ValueError, TypeError):
        return False


def _new_aside_dir(home: Path) -> Path:
    """Create a ``.pre-restore-…/`` directory no other restore has used.

    The timestamp has one-second resolution. Reusing a directory would move this
    restore's data over what an earlier one kept there, so a name already taken
    gets a ``-NN`` suffix; the exclusive ``mkdir`` also holds between processes.
    """
    stem = f"{_PRE_RESTORE_PREFIX}{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}"
    path = home / stem
    for attempt in range(2, 101):
        try:
            path.mkdir()
            return path
        except FileExistsError:
            path = home / f"{stem}-{attempt:02d}"
    raise RestoreError(f"No unused {stem} directory under {home}; retry in a second.")


def _extract_members(
    set_path: Path,
    home: Path,
    members: list[BackupMember],
    roots: dict[str, Optional[Path]],
) -> int:
    """Extract exactly the manifest-listed members, safely, as regular files.

    Home members land under *home* (0.1.x behaviour, byte-identical);
    external members land under their origin roots. Sensitive members are
    chmod'd 0600 after writing (ratchet dirs 0700) — tar metadata is never
    trusted for modes (ADR-0216 D3).
    """
    home_resolved = home.resolve()
    count = 0
    with open_set(set_path) as tar:
        for member in members:
            fh = tar.extractfile(member.path)
            if fh is None:  # verify guarantees presence; belt-and-suspenders
                raise RestoreError(f"Member {member.path!r} vanished from the archive")
            dst = _dest_for(member, home, roots)
            if member.origin == "home" and not dst.resolve().is_relative_to(
                home_resolved
            ):
                raise RestoreError(f"Member {member.path!r} escapes the target home")
            if member.origin == CAPSULE_DIR_ORIGIN:
                _check_capsule_dir_member(member, dst, home, roots)
            ratchet_dir = home / "seal" / "ratchet"
            if dst.parent == ratchet_dir and not ratchet_dir.exists():
                # The ratchet's chain keys: private before the first one lands
                # (review storage-backup-16).
                ratchet_dir.parent.mkdir(parents=True, exist_ok=True)
                ratchet_dir.mkdir(mode=0o700)
            dst.parent.mkdir(
                parents=True,
                exist_ok=True,
                mode=0o700 if member.kind == "key_material" else 0o777,
            )
            with fh:
                # The registry can hold webhook signing secrets and the audit log is
                # created private; no set marks either sensitive.
                private = (
                    member.sensitive or member.kind == "registry" or member.origin == "audit"
                )
                _write_member_bytes(fh, dst, mode=0o600 if private else 0o644)
            count += 1
    ratchet_dir = home / "seal" / "ratchet"
    if ratchet_dir.is_dir():
        os.chmod(ratchet_dir, 0o700)
    return count


def _conflicting_copies(
    home: Path, members: list[BackupMember], roots: dict[str, Optional[Path]]
) -> list[str]:
    """Destinations that two members with different content were both written to.

    A set holds ``<home>/capsules`` and an external capsule store side by side; a
    target that keeps its store in ``<home>/capsules`` writes both there.
    """
    written: dict[Path, str] = {}
    conflicts: list[str] = []
    for member in members:
        dst = _dest_for(member, home, roots).resolve()
        if written.setdefault(dst, member.sha256) != member.sha256:
            conflicts.append(str(dst))
            written[dst] = member.sha256
    return conflicts


def _capsule_tree_root(member: BackupMember) -> Optional[PurePosixPath]:
    """The capsule-tree prefix a member's path is under, or ``None``."""
    path = PurePosixPath(member.path)
    if member.origin == "home" and path.parts[:1] and path.parts[0] in HOME_CAPSULE_TREES:
        return PurePosixPath(path.parts[0])
    if member.origin == CAPSULE_DIR_ORIGIN and member.path.startswith(f"{CAPSULE_DIR_ARC}/"):
        return PurePosixPath(CAPSULE_DIR_ARC)
    return None


def _restored_capsule_roots(members: list[BackupMember]) -> list[BackupMember]:
    """The ``capsule.yaml`` member of each restored capsule, outermost capsules only.

    A capsule root is a directory strictly below a capsule tree (``capsules/``,
    ``runs/``, ``external/capsule-dir/``) holding a restored ``capsule.yaml``. A
    marker nested inside another capsule (a workload that wrote a capsule into
    its ``outputs/``) is that capsule's data, not a root, and is left alone.
    """
    markers: dict[tuple[str, PurePosixPath], BackupMember] = {}
    for member in members:
        tree = _capsule_tree_root(member)
        path = PurePosixPath(member.path)
        if tree is None or path.name != _CAPSULE_MARKER or path.parent == tree:
            continue
        markers[(member.origin, path.parent)] = member
    return [
        member
        for (origin, root), member in sorted(markers.items(), key=lambda kv: str(kv[0][1]))
        if not any((origin, parent) in markers for parent in root.parents)
    ]


def _recreate_required_capsule_dirs(
    home: Path, members: list[BackupMember], roots: dict[str, Optional[Path]]
) -> int:
    """Give each restored capsule back its required ``inputs/`` and ``outputs/``.

    Only a directory that is missing is created, only directly under a restored
    capsule root, and only when that root resolves inside its origin root. An
    existing entry of any kind (a directory, or a file or link ``nova validate``
    will report) is never touched. Returns the number of directories created.
    """
    created = 0
    for marker in _restored_capsule_roots(members):
        capsule = _dest_for(marker, home, roots).parent
        origin_root = resolve_origin_root(
            marker.origin, home, capsule_dir=roots.get("capsule_dir")
        )
        if not capsule.resolve().is_relative_to(origin_root.resolve()):
            raise RestoreError(f"Capsule {marker.path!r} escapes {origin_root}")
        made_here = False
        for name in CAPSULE_REQUIRED_DIRS:
            target = capsule / name
            if os.path.lexists(target):
                continue
            target.mkdir()
            created += 1
            made_here = True
        if made_here:
            fsync_dir(capsule)
    return created


def _check_capsule_dir_member(
    member: BackupMember, dst: Path, home: Path, roots: dict[str, Optional[Path]]
) -> None:
    """A ``capsule-dir`` member lives under ``external/capsule-dir/`` and lands in that store."""
    if not member.path.startswith(f"{CAPSULE_DIR_ARC}/"):
        raise RestoreError(
            f"Member {member.path!r} claims origin {CAPSULE_DIR_ORIGIN!r} but is not "
            f"under {CAPSULE_DIR_ARC}/"
        )
    root = resolve_origin_root(
        CAPSULE_DIR_ORIGIN, home, capsule_dir=roots.get("capsule_dir")
    )
    if not dst.resolve().is_relative_to(root.resolve()):
        raise RestoreError(f"Member {member.path!r} escapes the capsule store {root}")


def _run_migrations(home: Path) -> RestoreStepResult:
    """Bring the restored registry to schema head via the idempotent bootstrap DDL."""
    registry_db = home / "registry.db"
    if not registry_db.exists():
        return RestoreStepResult(
            name="migrations", ok=True, detail="no registry.db in set — nothing to migrate"
        )
    from novafabric.registry.store import get_connection, init_schema

    try:
        conn = get_connection(registry_db)
        try:
            init_schema(conn)
            row = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
            revision = row[0] if row else None
        finally:
            conn.close()
    except sqlite3.Error as exc:
        return RestoreStepResult(
            name="migrations",
            ok=False,
            detail=f"registry migration failed ({exc}) — run `nova db upgrade` manually",
        )
    return RestoreStepResult(
        name="migrations",
        ok=True,
        detail=f"registry schema at head (schema_version={revision})",
    )


class _ReplayedKeys:
    """What the replay did with each key in the restored store that a log or the queue names."""

    #: Several records can judge one key: the word of the highest rank counts.
    _RANK = {
        "newer_key": 0,
        "not_proven": 1,
        "cannot_be_told": 2,
        "holds_not_locked": 3,
        "legal_hold_active": 3,
    }

    def __init__(self) -> None:
        #: By subject, which never leaves this object: ``(rank, evidence, details)``.
        self.keys: dict[Union[str, bytes], tuple[int, str, dict[str, object]]] = {}

    def kept(
        self,
        subject: Union[str, bytes],
        dek_hex: object,
        reason: str,
        evidence: str,
        **details: object,
    ) -> None:
        self._note(
            subject, dek_hex, self._RANK[reason], evidence,
            {"outcome": "kept", "reason": reason, **details},
        )

    def destroyed(
        self,
        subject: Union[str, bytes],
        dek_hex: object,
        evidence: str,
        *,
        error: Optional[str],
        text_left: bool,
        copies_left: int = 0,
        other_key_copies: int = 0,
        **details: object,
    ) -> None:
        outcome = "destroyed" if error is None else "failed"
        if text_left:
            details["key_text_may_remain"] = True
        if copies_left:
            details["key_copies_may_remain"] = copies_left
        if other_key_copies:
            details["other_key_copies_kept"] = other_key_copies
        self._note(
            subject, dek_hex, 5 if error is None else 4, evidence,
            {"outcome": outcome, **details},
        )

    def _note(
        self,
        subject: Union[str, bytes],
        dek_hex: object,
        rank: int,
        evidence: str,
        details: dict[str, object],
    ) -> None:
        from novafabric.pii.dek.store import dek_fingerprint  # noqa: PLC0415

        if subject in self.keys and self.keys[subject][0] > rank:
            return
        with contextlib.suppress(UnicodeEncodeError):
            if isinstance(dek_hex, str):
                details["dek_fingerprint"] = dek_fingerprint(dek_hex)
        self.keys[subject] = (rank, evidence, details)


def _record_replayed_keys(
    replayed: _ReplayedKeys, home: Path, audit_log: Path
) -> RestoreStepResult:
    """One ``restore.key_replay`` entry per key in *audit_log*, the log this restore writes to.

    An entry names the key by its fingerprint, and by the record that says it was
    destroyed; never the subject. *home* tells a restore drill from the real one.
    """
    from novafabric.audit import AuditEventType, AuditLog  # noqa: PLC0415

    name = "key-replay-record"
    found = [(evidence, details) for _, evidence, details in replayed.keys.values()]
    lost: list[str] = []
    why = ""
    for evidence, details in found:
        try:
            AuditLog(audit_log).append(
                event_type=AuditEventType.RESTORE_KEY_REPLAY,
                actor="nova restore",
                resource_id=evidence,
                details={"home": str(home), **details},
            )
        except (OSError, ValueError) as exc:
            why = why or str(exc)
            lost.append(f"{details['outcome']} {details.get('dek_fingerprint', evidence)}")
    if lost:
        return RestoreStepResult(
            name=name,
            ok=False,
            detail=(
                f"the audit log {audit_log} did not take the entry of {len(lost)} key(s) ({why}). "
                f"Keep this line as their record: {', '.join(lost)} — restore failed"
            ),
        )
    outcomes = [details["outcome"] for _, details in found]
    failed = outcomes.count("failed")
    text_left = sum("key_text_may_remain" in details for _, details in found)
    copies = sum("key_copies_may_remain" in details for _, details in found)
    copied = (
        f". Files in dek-row-backups/ may still hold {copies} destroyed key(s): check them "
        "and delete them"
    )
    other = sum(int(str(details.get("other_key_copies_kept", 0))) for _, details in found)
    kept_copies = (
        f". {other} file(s) in dek-row-backups/ hold another key under the name of a subject "
        "whose key was destroyed again, and were kept: check whether that key is to be erased too"
    )
    still = (
        f". The text of {text_left} destroyed key(s) may still be in dek.db, because another "
        "program is reading it: stop every program that uses this home"
    )
    return RestoreStepResult(
        name=name,
        ok=True,
        detail=(
            f"{outcomes.count('destroyed')} key(s) destroyed again and {outcomes.count('kept')} "
            f"kept{f', {failed} not destroyed' if failed else ''}: "
            f"each has a restore.key_replay entry in {audit_log}{still if text_left else ''}"
            f"{copied if copies else ''}{kept_copies if other else ''}"
        ),
    )


#: What not to do about a replay that could not read something: it passes and helps nothing.
_KEEP_THE_HOME = (
    "Keep NOVAFABRIC_HOME and NOVAFABRIC_AUDIT_LOG_PATH as they are: a restore that names "
    "another NOVAFABRIC_HOME can pass without reading this one, and leave the destroyed key "
    "in place."
)


def _replay_destructions(
    home: Path,
    decision_log: Path,
    *,
    set_taken_at: Optional[str],
    record_log: Path,
    capsule_dir: Optional[Path] = None,
    held_before: Sequence[str] = (),
) -> list[RestoreStepResult]:
    """Destroy again what was destroyed, check the recorded erasures, record what was done.

    The files are restored by now. An error has to be a failed step in the report: left to
    propagate, it ends the command like a bucket that cannot be reached, with advice to name
    another home, and that restore passes with the key back.
    """
    steps: list[RestoreStepResult] = []
    replayed = _ReplayedKeys()
    try:
        decision_logs = _decision_logs(home, decision_log)
        queue_unread = _queue_unread(home)
        steps.append(
            _replay_crypto_shreds(
                home,
                decision_logs,
                capsule_dir=capsule_dir,
                held_before=held_before,
                replayed=replayed,
                queue_unread=queue_unread,
            )
        )
        check = _check_recorded_erasures(
            home,
            decision_logs,
            set_taken_at=set_taken_at,
            capsule_dir=capsule_dir,
            held_before=held_before,
            replayed=replayed,
        )
        if check is not None:
            steps.append(check)
    except (OSError, RuntimeError, sqlite3.Error, SealedCapsuleError) as exc:
        steps.append(
            RestoreStepResult(
                name="erasure-record-check" if steps else "crypto-shred-replay",
                ok=False,
                detail=(
                    f"the replay stopped at an error ({type(exc).__name__}: {exc}). Not every "
                    "destroyed key was checked, so one may be back — restore failed. Do not use "
                    "the restored home. Fix what the error names (permissions, storage that is "
                    f"not mounted) and restore again. {_KEEP_THE_HOME}"
                ),
            )
        )
    if replayed.keys:
        steps.append(_record_replayed_keys(replayed, home, record_log))
    return steps


def _replay_crypto_shreds(
    home: Path,
    decision_log_paths: Path | list[Path],
    *,
    capsule_dir: Optional[Path] = None,
    held_before: Sequence[str] = (),
    replayed: Optional[_ReplayedKeys] = None,
    queue_unread: bool = False,
) -> RestoreStepResult:
    """:func:`_replay_shred_evidence`, failed when a key store could not be read.

    Such a store may hold the only proof that a key of the restored store was destroyed
    (:func:`_read_shred_notes`). The step fails while the restored store may hold a key;
    what the logs and the other stores prove is replayed all the same.
    """
    notes, damaged_notes, unread = _read_shred_notes(home)
    step = _replay_shred_evidence(
        home,
        decision_log_paths,
        notes,
        damaged_notes,
        capsule_dir=capsule_dir,
        held_before=held_before,
        replayed=replayed,
        keep_home=queue_unread or bool(unread),
    )
    if not unread:
        return step
    named = "; ".join(f"{db} cannot be read" for db in unread)
    detail = (
        f"{step.detail}; {named}, so a shred that only such a file holds as not yet on record "
        "was not replayed"
    )
    if step.ok and not _has_keys(home / DEK_DB):
        return RestoreStepResult(name=step.name, ok=True, detail=detail)
    return RestoreStepResult(
        name=step.name,
        ok=False,
        detail=(
            f"{detail}, and a destroyed key may be back — restore failed. Fix the access "
            "(permissions, storage that is not mounted) or stop the process that holds the "
            "file, then restore again. If a file cannot be recovered, check in the restored "
            f"home every subject that was shredded (`{_ERASE_AGAIN}` with "
            "NOVAFABRIC_HOME set to it), then move it aside "
            "yourself, under another name, and restore again. "
            f"{_KEEP_THE_HOME}"
        ),
    )


def _replay_shred_evidence(
    home: Path,
    decision_log_paths: Path | list[Path],
    notes: dict[str, _ShredNote],
    damaged_notes: dict[str, list[Path]],
    *,
    capsule_dir: Optional[Path],
    held_before: Sequence[str],
    replayed: Optional[_ReplayedKeys],
    keep_home: bool = False,
) -> RestoreStepResult:
    """Re-apply every applied CRYPTO_SHRED from the retention decision log(s) (D4).

    For each applied shred record, the corresponding DEK must be absent from
    the restored DEK store — and is deleted if anything resurrected it. A
    record whose data subject cannot be resolved (no erasure receipt) fails
    the step: shred preservation cannot be proven for it. Multiple logs (the
    restored one plus a moved-aside live one) are merged; replay is
    idempotent, so the union is always safe.

    Destroying a key is irreversible, so the replay acts only on evidence it can
    check (adversarial review, 2026-10-22):

    * **The log's hash chain must verify** (:meth:`AuditLog.verify`), for every
      log that exists, whether or not any record was found in it. A log with
      any chain error contributes no records — a line appended or edited outside
      the chain cannot destroy a key, and a removed shred record cannot pass as
      "no records" — and the step fails. The chain is unkeyed:
      this stops edits that do not recompute the chain, not a writer who
      rewrites it (NovaSeal is the keyed layer).
    * **The receipt must be about the record**: a regular file (not a symbolic
      link) named ``<item_id>.receipt.json``, or ``shred.<record_id>.receipt.json``
      where a sweep could not use that name — the names the receipt writers use
      (the retention executor and the erasure queue) — so a record cannot borrow
      another erasure's receipt. Otherwise the record is unresolvable. The exception is
      an ``already_shredded`` record: when one sweep shreds a subject with several
      capsules, the later ones name the receipt of the first. It counts as a repeat when
      a shred record in these logs owns that receipt; that record is replayed itself.
      Without one, the receipt is taken when it lists the record's capsule
      (:func:`_sibling_receipt`) and names a key of the restored store by its fingerprint.
      So a set taken after the shred, which holds no such key, fails the step.
    * **The key must be one the shred destroyed**: the receipt carries its fingerprint, or
      it was made before the time in the receipt. A subject captured again has a new key,
      which is kept. A key made between that time and the later one in the record may be
      either: it is kept and the step fails, as when a time cannot be read.
    * **Erasures outside the sweep** (``nova pii erase``, the REST routes, the
      erasure queue) are logged as ``erasure.request``; a ``COMPLETED`` one carries
      ``dek_fingerprint``, a fingerprint of the destroyed key that never names the
      subject. Any restored DEK row whose key has a logged fingerprint is destroyed
      again, under the same chain and hold rules. A completed entry without a
      fingerprint (logged before fingerprints were recorded, or a repeat of an
      earlier erasure) cannot be matched to a key here: it is counted in the detail
      and judged by :func:`_check_recorded_erasures`, the next step.
    * **A shred that is not on record yet** is in the key store, committed with the
      deletion of the key (:func:`_read_shred_notes`): a sweep was cut off, or could not
      write its receipt. The key with the fingerprint in a note is destroyed, and no other,
      whatever a receipt file says; a logged record with no receipt takes the note's. The
      notes are kept in the restored store, so that its next sweep records them.
    * **Legal holds win** (ADR-0031, ADR-0134 D4, as in ``DEKStore.erase_subject``).
      With any active hold — in the deployment's hold store or in the restored
      home's ``registries/`` — no resurrected DEK is destroyed, and the step
      fails: a key the log records as destroyed exists again, and only a person
      can decide what
      the hold requires. Release the hold (or establish that it does not cover
      the subject) and restore again.
    """
    name = "crypto-shred-replay"
    paths = (
        decision_log_paths
        if isinstance(decision_log_paths, list)
        else [decision_log_paths]
    )
    records: Optional[list[dict[str, object]]] = None
    fingerprints: set[str] = set()
    unfingerprinted: set[str] = set()
    unverified: list[str] = []
    for log_path in paths:
        found = _read_shred_records(log_path)
        if found is None:
            continue
        erasures = _read_erasure_fingerprints(log_path)
        # Every existing log is chain-checked, records or not (A76): "no records"
        # is only true of a log whose chain verifies. A record removed from the
        # middle of the log, or damaged past parsing, leaves the readers nothing
        # to find; only the chain shows it.
        chain_errors = _audit_chain_errors(log_path)
        if chain_errors:
            unverified.append(_describe_chain_break(log_path, chain_errors))
            found = []
            erasures = (set(), set())
        records = found if records is None else records + found
        fingerprints |= erasures[0]
        unfingerprinted |= erasures[1]
    if unverified:
        return RestoreStepResult(
            name=name,
            ok=False,
            detail=(
                "decision log hash chain does not verify: "
                + "; ".join(unverified)
                + ". No crypto-shred or erasure was replayed, so shred preservation "
                "cannot be proven: the restore FAILED and the restored home must not "
                "serve reads (its files were extracted; what was there before was "
                "moved aside, not deleted). If this log predates v0.107.0 or contains "
                f"a torn line from a crash, see {CHAIN_BREAK_DOC}"
            ),
        )
    if records is None:
        if not notes and not damaged_notes:
            return RestoreStepResult(
                name=name,
                ok=True,
                detail=(
                    "no retention decision log at "
                    f"{', '.join(str(p) for p in paths)} — nothing to replay"
                ),
            )
        records = []
    erasure_note = ""
    if fingerprints or unfingerprinted:
        erasure_note = f"; {len(fingerprints)} erasure fingerprint(s)"
        if unfingerprinted:
            erasure_note += (
                f"; {len(unfingerprinted)} completed erasure(s) carry no key fingerprint "
                "(logged before fingerprints were recorded, or a repeat of an earlier "
                "erasure) and cannot be matched to a key"
            )
    if not records and not fingerprints and not notes and not damaged_notes:
        return RestoreStepResult(
            name=name,
            ok=True,
            detail="decision log has no applied crypto-shred records" + erasure_note,
        )

    dek_db = home / "dek.db"
    try:
        store_there = file_is_there(dek_db)
    except OSError as exc:
        # Stop here: SQLite would make an empty store behind a link that does not resolve.
        return RestoreStepResult(
            name=name,
            ok=False,
            detail=(
                f"{len(records)} applied crypto-shred record(s){erasure_note}; DEK store "
                f"{dek_db} cannot be read ({exc.strerror}), so nothing was re-shredded and a "
                "destroyed key may be back — restore failed. Fix the access, then restore "
                f"again. {_KEEP_THE_HOME}"
            ),
        )
    if not store_there:
        return RestoreStepResult(
            name=name,
            ok=True,
            detail=(
                f"{len(records)} applied crypto-shred record(s); "
                "DEK store checked: none — nothing to re-shred" + erasure_note
            ),
        )

    absent = 0
    if replayed is None:
        replayed = _ReplayedKeys()
    re_shredded = 0
    noop = 0
    repeats = 0
    owners: dict[str, list[dict[str, object]]] = {}
    for owner in records:
        own = _own_receipt_ref(owner)
        if own is not None and owner.get("reason") != _ALREADY_SHREDDED:
            owners.setdefault(Path(own).name, []).append(owner)
    #: Subjects whose key was kept, until another record shows that it was destroyed:
    #: ``(dek_hex, created_at, item_id, record_id)``.
    newer: dict[str, tuple[object, object, str, object]] = {}
    #: The subject of the receipt of each replayed record, by record id.
    subject_of: dict[str, str] = {}
    #: ``(record id whose receipt names the subject, swept_at, item_id)`` of the records of
    #: sweeps that found the subject's key already destroyed: for the next capsule a shred
    #: covers, with a late receipt, or later (:func:`_named_receipt_may_be_old` says which
    #: records with their own receipt name count).
    found_gone: list[tuple[str, object, str]] = []
    unclear: dict[str, str] = {}
    unresolved: list[str] = []
    #: Records that name a readable receipt which does not prove the shred of their capsule.
    uncovered: list[str] = []
    #: Items whose receipt, from the present home, names no key of the restored store.
    unnamed: list[str] = []
    #: Items whose receipt is of another capsule's shred and names no key of the store.
    unproven: list[str] = []
    #: ``(subject_id, fingerprint)`` of the keys that this replay destroyed.
    gone: set[tuple[str, str]] = set()
    held: list[str] = []
    destroy_errors: list[str] = []
    held_by: dict[str, None] = {}  # every hold that stopped a record, not only the last one's
    held_subjects: set[object] = set()
    record_ids = {str(record.get("record_id")) for record in records}
    problem = _keep_shred_notes(dek_db, notes, record_ids)  # before any key is judged
    if problem is not None:
        destroy_errors.append(problem)
    for record in records:
        if record.get("reason") == "no_dek":
            noop += 1  # nothing was ever shredded for this record
            continue
        if record.get("reason") == _ALREADY_SHREDDED and _own_receipt_ref(record) is None:
            repeated = _shreds_repeated_by(record, owners, home)
            if repeated:
                repeats += 1  # the record that owns the receipt is replayed itself
                found_gone.extend(
                    (owner, record.get("swept_at"), str(record.get("item_id")))
                    for owner in repeated
                )
                continue
        receipt = _shred_receipt(record, home)
        note = notes.get(str(record.get("record_id")))
        if receipt is None and note is not None:
            receipt = note.receipt
        # Nothing ties another file to this record, so it is taken only if it names the key.
        moved = receipt is None
        sibling = False
        if moved:
            receipt = _sibling_receipt(record, home)
            sibling = receipt is not None
            receipt = receipt or _receipt_of_a_moved_home(record, home, owners)
        if receipt is None:
            ref = record.get("erasure_receipt_ref")
            readable = (
                _own_receipt_ref(record) is None
                and isinstance(ref, str)
                and _read_receipt(Path(ref), home) is not None
            )
            (uncovered if readable else unresolved).append(
                str(record.get("record_id") or record.get("item_id"))
            )
            continue
        subject_id = str(receipt["subject_id"])
        subject_of[str(record.get("record_id"))] = subject_id
        if record.get("reason") == _ALREADY_SHREDDED and _named_receipt_may_be_old(record, home):
            found_gone.append(
                (str(record.get("record_id")), record.get("swept_at"), str(record.get("item_id")))
            )
        try:
            key = _dek_row(dek_db, subject_id)
        except sqlite3.Error:  # must not count as "already absent"
            destroy_errors.append(f"{record.get('item_id')}: DEK store unreadable")
            continue
        # That receipt is taken on its contents alone, so it must show which key it is of.
        if moved and not (
            any((subject_id, f) in gone for f in named_fingerprints(receipt))
            if key is None
            else _carries_fingerprint(receipt, key[0])
        ):
            (unproven if sibling else unnamed).append(str(record.get("item_id")))
            if key is not None:
                replayed.kept(
                    subject_id, key[0], "cannot_be_told", str(record.get("item_id")),
                    record_id=record.get("record_id"),
                )
            continue
        if key is not None:
            item_id, record_id = str(record.get("item_id")), record.get("record_id")
            shredded = _was_shredded(key, record, receipt)
            if shredded is None:
                unclear[subject_id] = item_id
                replayed.kept(
                    subject_id, key[0], "cannot_be_told", item_id, record_id=record_id
                )
                continue
            if not shredded:
                newer[subject_id] = (key[0], key[1], item_id, record_id)
                replayed.kept(subject_id, key[0], "newer_key", item_id, record_id=record_id)
                continue
            with _placements_kept_out(home, capsule_dir) as not_locked:
                if not_locked is not None:
                    destroy_errors.append(f"{item_id}: {not_locked}")
                    replayed.kept(
                        subject_id, key[0], "holds_not_locked", item_id, record_id=record_id
                    )
                    continue
                hold_ids = _holds_binding_replay(
                    home, capsule_dir, held_before, dek_db, subject_id
                )
                if hold_ids:
                    held.append(item_id)
                    held_by.update(dict.fromkeys(hold_ids))
                    held_subjects.add(subject_id)
                    replayed.kept(
                        subject_id, key[0], "legal_hold_active", item_id,
                        record_id=record_id, hold_ids=hold_ids,
                    )
                    continue
                error, text_left, copies_left, other = _try_force_shred(dek_db, subject_id, key[0])
                replayed.destroyed(
                    subject_id, key[0], item_id, error=error, text_left=text_left,
                    copies_left=copies_left, other_key_copies=other, record_id=record_id,
                )
            if error is not None:
                destroy_errors.append(f"{record.get('item_id')}: {error}")
                continue
            re_shredded += 1
            fingerprint = _fingerprint_of(key[0])
            if fingerprint is not None:
                gone.add((subject_id, fingerprint))
            newer.pop(subject_id, None)
            unclear.pop(subject_id, None)
        else:
            absent += 1

    erased_again = noted_again = 0
    #: Fingerprint to record id of every note. Its key is destroyed also when the record is
    #: logged: the receipt file read for that record may be of something else.
    noted = {
        fingerprint: record_id
        for record_id, note in notes.items()
        for fingerprint in named_fingerprints(note.receipt)
    }
    wanted = fingerprints | noted.keys()
    if wanted:
        try:
            stored = _dek_rows(dek_db)
        except sqlite3.Error:
            return RestoreStepResult(
                name=name,
                ok=False,
                detail=(
                    f"DEK store {dek_db} cannot be read to match "
                    f"{len(wanted)} erasure fingerprint(s) — erasure preservation "
                    "cannot be proven, restore failed"
                ),
            )
        for name_in_store, dek_hex, fingerprint in _subjects_with_fingerprints(stored, wanted):
            logged = fingerprint in fingerprints
            erasure = f"erasure {fingerprint[:19]}" if logged else f"shred {noted[fingerprint]}"
            if not logged and name_in_store in held_subjects:
                continue  # its record was stopped by the hold, and is named
            with _placements_kept_out(home, capsule_dir) as not_locked:
                if not_locked is not None:
                    destroy_errors.append(f"{erasure}: {not_locked}")
                    replayed.kept(name_in_store, dek_hex, "holds_not_locked", erasure)
                    continue
                hold_ids = _holds_binding_replay(
                    home, capsule_dir, held_before, dek_db, name_in_store
                )
                if hold_ids:
                    held.append(erasure)
                    held_by.update(dict.fromkeys(hold_ids))
                    replayed.kept(
                        name_in_store, dek_hex, "legal_hold_active", erasure, hold_ids=hold_ids
                    )
                    continue
                error, text_left, copies_left, other = _try_force_shred(
                    dek_db, name_in_store, dek_hex
                )
                replayed.destroyed(
                    name_in_store, dek_hex, erasure, error=error, text_left=text_left,
                    copies_left=copies_left, other_key_copies=other,
                )
            if error is not None:
                destroy_errors.append(f"{erasure}: {error}")
                continue
            if logged:
                erased_again += 1
            else:
                noted_again += 1
            if isinstance(name_in_store, str):
                newer.pop(name_in_store, None)
                unclear.pop(name_in_store, None)
        damaged = sum(not isinstance(dek_hex, str) for _, dek_hex, _ in stored)
        if damaged:
            destroy_errors.append(_unreadable_keys(damaged))
    if len(records) > noop or noted:  # by their names: an unreadable one may be any of them
        try:
            nameless = sum(not isinstance(name, str) for name, _, _ in _dek_rows(dek_db))
        except sqlite3.Error:
            destroy_errors.append("DEK store unreadable")
        else:
            if nameless:
                destroy_errors.append(_unreadable_keys(nameless))

    # A sweep that found no key after this one was made means that it was destroyed, by a
    # shred that the logs do not hold: it is not to be reported as newer. Judged last, when
    # the shreds and erasures that the logs do hold have been repeated.
    denied: dict[str, str] = {}
    for named_by, swept_at, item_id in found_gone:
        gone_subject = subject_of.get(named_by)
        if gone_subject is None or gone_subject not in newer:
            continue
        kept_hex, created_at, kept_item, kept_record = newer[gone_subject]
        if _not_before(swept_at, str(created_at)):
            denied[gone_subject] = item_id
            replayed.kept(
                gone_subject, kept_hex, "cannot_be_told", kept_item, record_id=kept_record
            )

    detail = (
        f"{len(records)} applied crypto-shred record(s): {absent} already absent, "
        f"{re_shredded} resurrected DEK(s) re-destroyed, {noop} no-DEK no-op(s)"
    )
    if repeats:
        detail += f"; {repeats} further record(s) of the same shred"
    if noted_again:
        detail += (
            f"; {noted_again} DEK(s) of shred(s) not yet on record destroyed again (the next "
            "`nova retention apply` on the restored home records them)"
        )
    kept_newer = newer.keys() - unclear.keys() - denied.keys()
    if kept_newer:
        detail += f"; {len(kept_newer)} newer key(s) kept, made after the shred"
    if fingerprints or unfingerprinted:
        detail += erasure_note.replace(
            " erasure fingerprint(s)",
            f" erasure fingerprint(s): {erased_again} erased DEK(s) re-destroyed by "
            "fingerprint",
            1,
        )
    if destroy_errors:
        return RestoreStepResult(
            name=name,
            ok=False,
            detail=(
                f"{detail}; {len(destroy_errors)} key(s) the log records as destroyed "
                f"could not be checked or destroyed ({'; '.join(destroy_errors[:5])}) — "
                "they may exist again, restore failed"
            ),
        )
    if held:
        return RestoreStepResult(
            name=name,
            ok=False,
            detail=(
                f"{detail}; {len(held)} resurrected DEK(s) left in place for item(s) "
                f"{', '.join(held)}: legal hold(s) {', '.join(held_by)} active, "
                "and a hold forbids destroying keys — a key the log records as destroyed "
                "exists again, "
                "restore failed. Release the hold (or establish that it does not cover "
                "these subjects) and restore again."
            ),
        )
    torn = {key: dbs for key, dbs in damaged_notes.items() if key not in notes}
    if torn and _has_keys(dek_db):
        stores = dict.fromkeys(str(db) for dbs in torn.values() for db in dbs)
        return RestoreStepResult(
            name=name,
            ok=False,
            detail=(
                f"{detail}; {len(torn)} note(s) of a shred that is not on record cannot be read "
                f"({bounded_names([printable(key) for key in torn])}), in table "
                f"unrecorded_erasures of {', '.join(stores)}. Each was written when a key was "
                "destroyed and nothing shows which, so it may exist again, restore failed. "
                f"Find the subject in your own records, run `{_ERASE_AGAIN}` with "
                "NOVAFABRIC_HOME set to the restored home, then "
                "delete the row from that table"
            ),
        )
    if unclear:
        return RestoreStepResult(
            name=name,
            ok=False,
            detail=(
                f"{detail}; the key found for item(s) {', '.join(unclear.values())} cannot be told "
                "from one made after the shred and was kept, restore failed. It was made between "
                "the time in the erasure receipt and the time in the log, or a time is missing. "
                "Compare when the subject's last shred was logged with when the set was taken "
                "(created_at in its manifest.json). If the shred ran while the set was being made, "
                "or the hosts' clocks differ, keep the key and decide by hand. Otherwise, a shred "
                "logged after the set means this is the destroyed key: run nova pii erase for the "
                "subject, with NOVAFABRIC_HOME set to the restored home and --retention-months 0. "
                "A shred logged before the set means the key is in use: keep it. "
                f"See {UNCLEAR_KEY_DOC}"
            ),
        )
    if denied:
        return RestoreStepResult(
            name=name,
            ok=False,
            detail=(
                f"{detail}; a sweep recorded for item(s) {', '.join(denied.values())} found no "
                "key although the key kept here was made before it: a shred may be missing from "
                "the logs. The key was kept, restore failed. Do not use the restored home until "
                f"you have decided about the key. See {UNCLEAR_KEY_DOC}"
            ),
        )
    if unresolved or unnamed or unproven or uncovered:
        why, remedy = [], ""
        if unresolved:
            why.append(
                f"{len(unresolved)} record(s) unresolvable "
                f"(no readable erasure receipt: {', '.join(unresolved)})"
            )
        if unnamed:
            why.append(
                f"the receipt read from the present home does not name a key of the restored "
                f"store for item(s) {', '.join(unnamed)}"
            )
        if unresolved or unnamed:
            remedy += (
                "If the deployment home was moved, set NOVAFABRIC_HOME to the home that the "
                "deployment uses now (one that no one else can write to) and restore again. Or "
                "copy the receipts from the evidence/erasure/ of the home that ran the sweep, "
                "and from no other, into "
                f"{home / 'evidence' / 'erasure'} and restore again. "
            )
        not_written = sum(
            str(record.get("reason")).startswith(RECEIPT_NOT_WRITTEN)
            and str(record.get("record_id") or record.get("item_id")) in unresolved
            for record in records
        )
        if not_written:
            remedy += (
                f"{not_written} of the records are of a sweep that could not write its receipt: "
                "there may be no file to copy, but the key store (dek.db) of the home that ran "
                "the sweep holds it until a later sweep has written it, so NOVAFABRIC_HOME "
                "must name that home. "
            )
        if unproven:
            why.append(
                f"the receipt that item(s) {', '.join(dict.fromkeys(unproven))} name is of the "
                "shred of another "
                "capsule, the logs hold no record of that shred, and it names no key of the "
                "restored store by its fingerprint: it may be of another deployment or subject, "
                "or this is a set taken after that shred, which holds no such key"
            )
            remedy += (
                "Every restore that reads this log fails the same way. With NOVAFABRIC_HOME set "
                "to the restored home (and NOVA_PII_PEPPER, if the capture used one), `nova pii "
                "status <capsule>` says whether it holds a key for the subject of the capsule. "
                "If it holds none, there is nothing to destroy. If it holds one, find out before "
                "you use the home when that shred ran: a key from a set taken after it "
                "(created_at in manifest.json) is in use, so keep it; otherwise destroy it with "
                f"`{_ERASE_AGAIN}`, taking the subject from the "
                "capsule or your own records, not from the receipt. "
            )
        if uncovered:
            why.append(
                f"{len(uncovered)} record(s) unresolvable (the erasure receipt that they name "
                f"can be read but does not prove the shred of their capsule: "
                f"{', '.join(uncovered)})"
            )
            remedy += (
                "Check which subject that receipt names: one written by v0.122.0 or earlier "
                "lists the first capsule only. If it is the subject of those capsules, erase it "
                "in the restored home. "
            )
        if keep_home:
            # Naming another home would leave the file that was not read unread for good.
            remedy = (
                "First deal with each file that this report names as unreadable or empty, and "
                "leave NOVAFABRIC_HOME as it is until then; the restore after that says what "
                "the receipts need. "
            )
        return RestoreStepResult(
            name=name,
            ok=False,
            detail=(
                f"{detail}; {'; '.join(why)} — shred preservation cannot be proven, restore "
                f"failed. The restored home {home} may still hold the key(s): do not use it. "
                f"{remedy}See {MISSING_RECEIPT_DOC}"
            ),
        )
    return RestoreStepResult(name=name, ok=True, detail=detail)


@dataclass(frozen=True)
class _QueueErasure:
    """One COMPLETED row of the erasure queue."""

    request_id: str
    subject_id: str
    erased_at: str
    #: The receipt's hash, or None when the receipt does not say that it is of this subject.
    receipt_sha256: Optional[str]
    #: The receipt of the erasure that destroyed the key, when this one was a repeat.
    prior_sha256: Optional[str]


def _check_recorded_erasures(
    home: Path,
    decision_logs: list[Path],
    *,
    set_taken_at: Optional[str],
    capsule_dir: Optional[Path] = None,
    held_before: Sequence[str] = (),
    replayed: Optional[_ReplayedKeys] = None,
) -> Optional[RestoreStepResult]:
    """Judge the completed erasures that the fingerprint replay could not.

    Two kinds: an ``erasure.request`` log entry without a key fingerprint, and a
    COMPLETED row of the erasure queue whose log entry was never written.

    A key is destroyed only when a chain-verified log entry carries the hash of a
    queue receipt, that receipt names the subject, and the key was made before
    the erasure; a key made later is a new one. Holds win, as in
    :func:`_replay_crypto_shreds`. Everything else that may have come back fails
    the step and is named, never guessed at: the queue is not hash-chained, so a
    row alone destroys nothing.

    A log entry that no receipt explains counts only when the restored key store
    comes from the set (*set_taken_at*, else None) and the erasure is not older
    than the set. Returns None when there is nothing to judge. No subject id is
    ever put in the detail.
    """
    from novafabric.pii.erasure_queue import DAMAGED_REQUEST_DOC  # noqa: PLC0415

    name = "erasure-record-check"
    dek_db = home / DEK_DB
    if not file_is_there(dek_db):
        return None
    entries: dict[str, dict[str, object]] = {}
    for log_path in decision_logs:
        # A log that does not verify proves nothing; the replay step fails on it.
        if file_is_there(log_path) and not _audit_chain_errors(log_path):
            entries.update(_completed_erasure_entries(log_path))
    try:
        rows, damaged_rows = _queue_erasures(home)
        if not entries and not rows and not damaged_rows:
            return None
        stored = _dek_rows(dek_db)
    except _EmptyErasureQueue as exc:
        return _empty_queue_step(name, os.path.abspath(exc.filename))
    except (sqlite3.Error, OSError) as exc:
        at = getattr(exc, "filename", None)
        return RestoreStepResult(
            name=name,
            ok=False,
            detail=(
                f"the erasure queue or the DEK store cannot be read ({type(exc).__name__}"
                f"{f' at {at}' if at else ''}), so keys erased since the set was taken cannot "
                f"be told apart — restore failed. Fix the access and restore again. "
                f"{_KEEP_THE_HOME}"
            ),
        )

    if replayed is None:
        replayed = _ReplayedKeys()
    keys = {name: str(created) for name, _, created in stored if isinstance(name, str)}
    hexes = {name: dek_hex for name, dek_hex, _ in stored if isinstance(name, str)}
    nameless = sum(not isinstance(name, str) for name, _, _ in stored)
    by_receipt = {row.receipt_sha256: row for row in rows if row.receipt_sha256}
    proven: set[str] = set()
    unexplained: list[tuple[str, str]] = []
    for entry in entries.values():
        details = entry["details"]
        assert isinstance(details, dict)  # _completed_erasure_entries keeps only these
        row = _erasure_behind(details.get("receipt_sha256"), by_receipt)
        if row is not None:
            proven.add(row.request_id)
        elif not _FINGERPRINT_RE.match(str(details.get("dek_fingerprint"))):
            stamp = str(entry.get("timestamp"))
            if set_taken_at is not None and _not_before(stamp, set_taken_at):
                unexplained.append((str(entry.get("resource_id")), stamp))

    destroyed = 0
    held: list[str] = []
    held_subjects: set[str] = set()
    errors: list[str] = []
    returned: list[str] = []
    held_by: dict[str, None] = {}  # every hold that stopped a request, not only the last one's
    for row in sorted(rows, key=lambda r: r.request_id not in proven):
        created = keys.get(row.subject_id)
        if created is None:
            continue
        subject, dek_hex, request = row.subject_id, hexes[row.subject_id], row.request_id
        if not _not_before(row.erased_at, created):  # one made after the erasure
            replayed.kept(subject, dek_hex, "newer_key", request, request_id=request)
            continue
        if row.subject_id in held_subjects:
            continue  # a repeat of the request the hold already stopped
        if row.request_id not in proven or _not_before(created, row.erased_at):
            returned.append(row.request_id)
            replayed.kept(subject, dek_hex, "not_proven", request, request_id=request)
            continue
        with _placements_kept_out(home, capsule_dir) as not_locked:
            if not_locked is not None:
                errors.append(f"{request}: {not_locked}")
                replayed.kept(
                    subject, dek_hex, "holds_not_locked", request, request_id=request
                )
                continue
            hold_ids = _holds_binding_replay(
                home, capsule_dir, held_before, dek_db, row.subject_id
            )
            if hold_ids:
                held.append(row.request_id)
                held_subjects.add(row.subject_id)
                held_by.update(dict.fromkeys(hold_ids))
                replayed.kept(
                    subject, dek_hex, "legal_hold_active", request,
                    request_id=request, hold_ids=hold_ids,
                )
                continue
            error, text_left, copies_left, other = _try_force_shred(
                dek_db, row.subject_id, dek_hex
            )
            replayed.destroyed(
                subject, dek_hex, request, error=error, text_left=text_left,
                copies_left=copies_left, other_key_copies=other, request_id=request,
            )
        if error is not None:
            errors.append(f"{row.request_id}: {error}")
            continue
        del keys[row.subject_id]
        destroyed += 1
    # A row that cannot be read may be a completed erasure of any key it does not exclude.
    undecided = [row for row in damaged_rows if any(row.may_be_of(name) for name in keys)]
    unmatched = [
        f"{resource} at {stamp}"
        for resource, stamp in unexplained
        if any(_not_before(stamp, created) for created in keys.values())
    ]

    detail = (
        f"{len(rows)} completed request(s) in the erasure queue: {destroyed} erased "
        "DEK(s) in the restored store destroyed again"
    )
    problems: list[str] = []
    if nameless:
        problems.append(_unreadable_keys(nameless))
    if undecided:
        named = bounded_names([row.request_id or "no readable id" for row in undecided])
        problems.append(
            f"{len(undecided)} request(s) in the erasure queue cannot be read ({named}), and "
            f"may be completed erasures of keys that exist again (see {DAMAGED_REQUEST_DOC})"
        )
    if held:
        problems.append(
            f"the DEK(s) of erasure request(s) {', '.join(held)} exist again and were left "
            f"in place: legal hold(s) {', '.join(held_by)} active, and a hold forbids "
            "destroying keys. Release the hold and restore again"
        )
    if errors:
        problems.append(f"erased DEK(s) could not be destroyed again ({'; '.join(errors)})")
    if returned:
        problems.append(
            f"the DEK(s) of erasure request(s) {bounded_names(returned)} exist again, and no "
            "verified audit entry proves which key was erased. `nova pii erasure-queue list` "
            "shows the requests: run `nova pii erase` again for those subjects"
        )
    if unmatched:
        problems.append(
            f"{len(unmatched)} erasure(s) completed after the set was taken name no key "
            f"({bounded_names(unmatched)}), and the restored DEK store holds keys older than "
            "they are, so an erased key may be back. Find the subjects in your erasure "
            "receipts and run `nova pii erase` again for them"
        )
    if problems:
        detail += "; " + "; ".join(problems) + " — restore failed"
    return RestoreStepResult(name=name, ok=not problems, detail=detail)


def _completed_erasure_entries(log_path: Path) -> dict[str, dict[str, object]]:
    """COMPLETED ``erasure.request`` entries, keyed so that one seen in two logs is one."""
    found: dict[str, dict[str, object]] = {}
    for entry in _iter_log_entries(log_path):
        if entry is None or entry.get("event_type") != _ERASURE_EVENT:
            continue
        details = entry.get("details")
        if isinstance(details, dict) and details.get("state") == "COMPLETED":
            identity = [entry.get("timestamp"), entry.get("resource_id"), details]
            found[json.dumps(identity, sort_keys=True, default=str)] = entry
    return found


class _EmptyErasureQueue(OSError):
    """An ``erasure.db`` that holds no queue: a file of no bytes, or one with no table."""

    def __init__(self, db: Path) -> None:
        super().__init__(errno.EINVAL, "the erasure queue is empty", str(db))


def _empty_queue_step(name: str, db: str) -> RestoreStepResult:
    """What to do about an ``erasure.db`` that holds nothing: there is no access to fix."""
    make = shlex.join(
        [
            sys.executable,
            "-c",
            "import pathlib, sys; from novafabric.pii.erasure_queue import ErasureQueue; "
            "ErasureQueue(pathlib.Path(sys.argv.pop())).close()",
            db,
        ]
    )
    return RestoreStepResult(
        name=name,
        ok=False,
        command=make,
        detail=(
            f"{db} holds no erasure queue (it is empty), so keys erased since the set was "
            "taken cannot be told apart — restore failed. If you have a copy of the file from "
            "that home, put it in its place. If not, rename it, with any -wal and -shm file "
            "beside it (keep them), make an empty queue there with the command printed below "
            "this step, and restore again. An erasure since the set was taken whose audit "
            "entry was never written cannot be found that way: check your own records of "
            f"erasure requests. {_KEEP_THE_HOME}"
        ),
    )


def _queue_unread(home: Path) -> bool:
    """Whether an erasure queue that the replay judges from cannot be read."""
    try:
        _queue_erasures(home)
    except (sqlite3.Error, OSError):
        return True
    return False


def _queue_erasures(home: Path) -> tuple[list[_QueueErasure], list[UnreadableErasureRequest]]:
    """COMPLETED rows of the erasure queues of the restored home and this deployment.

    And the rows that cannot be read, except one that the other queue has whole and finished:
    a finished request does not change.

    Raises ``sqlite3.Error`` when an existing queue cannot be read.
    """
    from novafabric._paths import nova_home  # noqa: PLC0415
    from novafabric.pii.erasure_queue import (  # noqa: PLC0415
        STATE_COMPLETED,
        TERMINAL_STATES,
        ErasureRequestRecord,
        all_rows,
    )

    found: dict[str, _QueueErasure] = {}
    finished: set[Optional[str]] = set()
    damaged: list[UnreadableErasureRequest] = []
    queues: dict[str, Path] = {}
    for root in (home, nova_home()):
        db = root / ERASURE_QUEUE_DB
        if not file_is_there(db):  # asked before a link is followed
            continue
        if db.stat().st_size == 0:  # as for the key store: it has its table from the start
            raise _EmptyErasureQueue(db)
        queues.setdefault(os.path.realpath(db), db)
    for db in queues.values():
        try:
            rows = read_database(db, lambda conn: list(all_rows(conn)))
        except sqlite3.OperationalError as exc:
            if "no such table" not in str(exc):
                raise
            raise _EmptyErasureQueue(db) from exc  # a set made from an empty file
        for row in rows:
            if not isinstance(row, ErasureRequestRecord):
                damaged.append(row)
                continue
            if row.state in TERMINAL_STATES:
                finished.add(row.request_id)
            if row.state == STATE_COMPLETED:
                receipt = row.receipt or {}
                proves = "prior_receipt_sha256" in receipt or (
                    receipt.get("subject_id") == row.subject_id
                )
                found[row.request_id] = _QueueErasure(
                    request_id=row.request_id,
                    subject_id=row.subject_id,
                    # Before the erasure: a key made meanwhile must not look older than it.
                    erased_at=str(receipt.get("erased_at") or row.requested_at),
                    receipt_sha256=row.receipt_sha256 if proves else None,
                    prior_sha256=receipt.get("prior_receipt_sha256"),
                )
    return list(found.values()), [row for row in damaged if row.request_id not in finished]


def _erasure_behind(
    receipt_sha256: object, by_receipt: dict[str, _QueueErasure]
) -> Optional[_QueueErasure]:
    """The queue row that destroyed the key, following repeats back by receipt hash."""
    seen: set[object] = set()
    while isinstance(receipt_sha256, str) and receipt_sha256 not in seen:
        seen.add(receipt_sha256)
        row = by_receipt.get(receipt_sha256)
        if row is None or row.prior_sha256 is None:
            return row
        receipt_sha256 = row.prior_sha256
    return None


def _dek_rows(
    dek_db: Path, subject_id: Optional[str] = None
) -> list[tuple[object, object, object]]:
    """``(subject_id, dek_hex, created_at)`` of every key in the store, or of one subject's.

    Text that is not UTF-8 comes back as its bytes: one such row stops nothing.
    """

    def look(conn: sqlite3.Connection) -> list[tuple[object, object, object]]:
        conn.text_factory = text_or_bytes
        return conn.execute(
            "SELECT subject_id, dek_hex, created_at FROM data_subject_deks"
            + ("" if subject_id is None else " WHERE subject_id = ?"),
            () if subject_id is None else (subject_id,),
        ).fetchall()

    return read_database(dek_db, look)


def _unreadable_keys(count: int) -> str:
    return (
        f"{count} key(s) in the DEK store cannot be read, and may be erased ones "
        f"(see {DAMAGED_KEY_DOC})"
    )


def _resolve_object_store_adapter(
    adapter: Optional[object], backend: Optional[str]
) -> "WormAdapter":
    """Adapter for a manifest-only restore: injected, or built from --backend."""
    from novafabric.object_capsule_store.worm.base import WormAdapter

    if adapter is not None:
        if not isinstance(adapter, WormAdapter):
            raise RestoreError("adapter must be a WormAdapter instance")
        return adapter
    resolved_backend = backend or os.environ.get("NOVA_OCS_BACKEND")
    if not resolved_backend:
        raise RestoreError(
            "Restoring a manifest-only set requires an object-store backend — "
            "pass --backend (or set NOVA_OCS_BACKEND)"
        )
    from novafabric.object_capsule_store._failure import store_failure_text
    from novafabric.object_capsule_store.backend_router import make_adapter

    try:
        return make_adapter(backend=resolved_backend)
    except Exception as exc:  # noqa: BLE001 — surface a legible restore error
        raise RestoreError(
            f"Cannot initialise object-store backend {resolved_backend!r}: "
            f"{store_failure_text(exc)}"
        ) from exc


# ---------------------------------------------------------------------------
# Pg-profile steps (ADR-0217)
# ---------------------------------------------------------------------------

def _resolve_restore_dsn(dsn: Optional[str]) -> str:
    resolved = dsn or _dsn_from_env()
    if resolved is None:
        raise RestoreError(
            "Restoring a pg-dump set requires a DSN — pass --dsn or set "
            "NOVA_DSN (or NOVAFABRIC_POSTGRES_DSN). The DSN is never logged."
        )
    return resolved


def _require_psycopg() -> None:
    try:
        import psycopg  # noqa: F401
    except ImportError as exc:
        raise RestoreError(
            "Restoring a pg-dump set requires psycopg — install the server "
            "extra: pip install 'novafabric[server]'"
        ) from exc


def _check_target_db(dsn: str, *, force: bool) -> int:
    """Pre-flight (ADR-0217 D4): refuse a non-empty target DB without force.

    Returns the number of pre-existing tables in schema ``public``. Runs
    before ANYTHING is touched; failure leaves home and DB unmodified.
    """
    import psycopg

    try:
        # The first connection of a restore; the later ones go to a server that answered.
        with psycopg.connect(dsn, **connect_bounds(dsn)) as conn:
            row = conn.execute(
                "SELECT count(*) FROM information_schema.tables "
                "WHERE table_schema = 'public'"
            ).fetchone()
    except psycopg.Error as exc:
        raise RestoreError(
            "Cannot reach the target database "
            f"({_redact_dsn(dsn)}): {_database_error_text(exc, dsn)}"
        ) from None
    count = int(row[0]) if row else 0
    if count and not force:
        raise RestoreError(
            f"Target database {_redact_dsn(dsn)} is not empty ({count} "
            "table(s) in schema public) — refusing to overwrite. Pass --force "
            "to proceed; a pre-restore safety dump is taken first and pg_restore "
            "runs in a single transaction (rollback leaves the DB unchanged)."
        )
    return count


def _safety_dump_db(dsn: str, pre_restore: Path) -> RestoreStepResult:
    """Dump-before-restore: the DB analogue of the home move-aside (D4)."""
    name = "safety-dump"
    pre_restore.mkdir(parents=True, exist_ok=True)
    dump_path = pre_restore / "db.pre-restore.pgdump"
    try:
        _run_pg_dump(dsn, dump_path)
    except Exception as exc:  # noqa: BLE001 — a failed safety dump fails the restore
        return RestoreStepResult(
            name=name,
            ok=False,
            detail=f"pre-restore safety dump failed: {exc} — restore aborted",
        )
    return RestoreStepResult(
        name=name, ok=True, detail=f"pre-restore state dumped to {dump_path}"
    )


def _require_pg_restore() -> str:
    """The path of ``pg_restore``."""
    import shutil as _shutil

    pg_restore = _shutil.which("pg_restore")
    if pg_restore is None:
        raise PgRestoreNotFoundError(
            "pg_restore not found on PATH — restoring a pg-dump set needs the "
            "Postgres client tools (Debian/Ubuntu: `apt install "
            "postgresql-client`; macOS: `brew install libpq`)"
        )
    return pg_restore


def _refusal(
    exc: RestoreError,
    done: Sequence[RestoreStepResult],
    stopped: Sequence[RestoreStepResult],
) -> RestoreError:
    """A refusal after writing began, with what a report would have said.

    Each command is on a line of its own, so that it can be pasted.
    """
    shown = [step for step in done if step.command] + list(stopped)
    said = [f"{exc}. " + " ".join(step.detail for step in shown)]
    said += [step.command for step in shown if step.command]
    return RestoreError("\n".join(said))


def _stopped_restore(
    exc: Exception,
    done: Sequence[RestoreStepResult],
    *,
    home: Path,
    carried: _CarriedHolds,
    decision_log: Path,
    record_log: Path,
    set_taken_at: Optional[str],
    capsule_dir: Optional[Path] = None,
    held_before: Sequence[str] = (),
    dsn: Optional[str] = None,
    purged: bool = False,
    replay_access: Optional[Callable[[], list[RestoreStepResult]]] = None,
) -> list[RestoreStepResult]:
    """The steps of a restore that an error stopped once it had begun to move or write.

    The home may hold a destroyed key or a revoked one by then: the holds are put back, and
    the removed access (*replay_access*, given when the set's registry is in the home) and
    the shreds are replayed as far as that can be done. Nothing of it is reported as proven.
    """
    said = f"{type(exc).__name__}: {exc}"
    if dsn:
        said = _without_dsn(said, dsn)
    names = {step.name for step in done}
    detail = (
        f"stopped at an error ({said}) — restore failed. Do not use {home}: not all of the "
        "set was written and checked. Fix what the error names (free space, permissions, "
        f"storage that is not mounted) and restore into this home again with --force. "
        f"{_KEEP_THE_HOME}"
    )
    if purged and "capsule-erasure-replay" not in names:
        detail += (
            " The rows of capsules that a retention purge erased were not removed from the "
            "indexes."
        )
    if "prepare-home" not in names:  # what it had to say about the holds is said here
        first = RestoreStepResult(
            name="prepare-home",
            ok=False,
            detail=detail + carried.detail,
            command=carried.command,
        )
    else:
        stage = "restore-stopped" if "extract" in names else "extract"
        first = RestoreStepResult(name=stage, ok=False, detail=detail)
    steps = [first]
    try:
        carry_holds(home / REGISTRIES_DIR, carried.lines)  # the set's ledger may be over them
    except Exception as hold_exc:  # noqa: BLE001 - said in the report, the rest goes on
        steps.append(
            RestoreStepResult(
                name="legal-holds",
                ok=False,
                detail=(
                    f"the legal holds of the replaced store are not all in "
                    f"{home / REGISTRIES_DIR} ({type(hold_exc).__name__}: {hold_exc}): put "
                    "them there before anything in this home is erased or purged"
                ),
            )
        )
    if "crypto-shred-replay" in names:
        return steps
    if replay_access is not None and "access-revocation-replay" not in names:
        try:
            steps.extend(replay_access())
        except Exception as access_exc:  # noqa: BLE001 - named as not run
            steps.append(
                RestoreStepResult(
                    name="access-revocation-replay",
                    ok=False,
                    detail=(
                        f"did not run ({type(access_exc).__name__}: {access_exc}): keys and "
                        f"tokens that were revoked may work in {home}"
                    ),
                )
            )
    try:
        replay = _replay_destructions(
            home,
            decision_log,
            set_taken_at=set_taken_at,
            record_log=record_log,
            capsule_dir=capsule_dir,
            held_before=held_before,
        )
    except Exception as replay_exc:  # noqa: BLE001 - named as not run
        replay = [
            RestoreStepResult(
                name="crypto-shred-replay",
                ok=False,
                detail=f"did not run ({type(replay_exc).__name__}: {replay_exc})",
            )
        ]
    partly = (
        "the home is only partly restored, so this does not prove that no destroyed key is in it"
    )
    return steps + [
        step.model_copy(update={"ok": False, "detail": f"{step.detail}; {partly}"})
        for step in replay
    ]


def _replay_did_not_run(home: Path) -> RestoreStepResult:
    """The step of a restore that stops with the files of the set in *home*."""
    return RestoreStepResult(
        name="crypto-shred-replay",
        ok=False,
        detail=(
            f"did not run, because pg-restore failed before it. The files of the set are "
            f"already in {home}, which may hold a key that was destroyed after the set was "
            "taken — do not use it. Fix what pg-restore says and restore into this home "
            f"again (with --force). {_KEEP_THE_HOME}"
        ),
    )


def _run_pg_restore(
    set_path: Path, dsn: str, manifest: BackupManifest, *, replace_existing: bool = False
) -> RestoreStepResult:
    """``pg_restore --clean --if-exists --single-transaction`` (ADR-0217 D3).

    ``--single-transaction`` makes failure atomic (target unchanged);
    ``--no-owner --no-privileges`` tolerates role skew — RLS is re-verified
    programmatically afterwards rather than trusted from the dump.

    *replace_existing* (``--force`` over a database that has tables) takes the
    path of :func:`_replace_schemas_and_restore` instead: ``--clean`` cannot drop
    the inherited constraints of a partitioned table, so it fails on a migrated
    database.
    """
    import tempfile

    name = "pg-restore"
    pg_restore = _require_pg_restore()

    skew = ""
    proc = subprocess.run(  # noqa: S603
        [pg_restore, "--version"], capture_output=True, text=True
    )
    local_version = proc.stdout.strip()
    if manifest.pg_client_version:
        dump_major = _pg_major(manifest.pg_client_version)
        if local_version and dump_major != _pg_major(local_version):
            skew = (
                f" [WARNING: version skew — dump made with "
                f"{manifest.pg_client_version!r}, restoring with "
                f"{local_version!r}]"
            )

    with tempfile.TemporaryDirectory(prefix="nova-restore-pg-") as tmp:
        dump_path = Path(tmp) / _PG_DUMP_MEMBER
        with open_set(set_path) as tar:
            fh = tar.extractfile(_PG_DUMP_MEMBER)
            if fh is None:
                return RestoreStepResult(
                    name=name, ok=False, detail=f"{_PG_DUMP_MEMBER} vanished from set"
                )
            with fh, open(dump_path, "wb") as out:
                shutil.copyfileobj(fh, out)
        try:
            dbname, pg_env = libpq_args(dsn)  # the password never reaches argv
        except ValueError as exc:
            return RestoreStepResult(name=name, ok=False, detail=f"unparseable DSN: {exc}")
        if replace_existing:
            return _replace_schemas_and_restore(
                pg_restore, dump_path, dsn, dbname, pg_env, skew, local_version, manifest
            )
        proc = subprocess.run(  # noqa: S603 — fixed binary, no shell
            [
                pg_restore,
                "--clean",
                "--if-exists",
                "--single-transaction",
                "--no-owner",
                "--no-privileges",
                "--dbname",
                dbname,
                str(dump_path),
            ],
            capture_output=True,
            text=True,
            env={**os.environ, **pg_env},
        )
        if proc.returncode != 0 and _TRANSACTION_TIMEOUT_UNKNOWN in (proc.stderr or ""):
            retried = _restore_without_transaction_timeout(pg_restore, dump_path, dbname, pg_env)
            if isinstance(retried, str):
                skew += f" [not retried without that setting: {retried}]"
            else:
                proc = retried
                skew += _TRANSACTION_TIMEOUT_LEFT_OUT
    if proc.returncode != 0:
        detail = _without_dsn(proc.stderr or "no stderr", dsn).strip()
        return RestoreStepResult(
            name=name,
            ok=False,
            detail=(
                f"pg_restore exited {proc.returncode} (single transaction rolled "
                f"back — target unchanged): {detail[:500]}{skew}"
                f"{_version_skew_hint(local_version, manifest.pg_client_version, dsn)}"
            ),
        )
    return RestoreStepResult(
        name=name,
        ok=True,
        detail=f"dump restored into {_redact_dsn(dsn)} (single transaction){skew}",
    )


# pg_restore 17 and later start every restore with this statement, also for a server
# before 17, which does not know the setting and ends the transaction (#207). It turns
# off a limit such a server does not have, so nothing is lost without it.
_SET_TRANSACTION_TIMEOUT = "SET transaction_timeout = 0;"
_TRANSACTION_TIMEOUT_UNKNOWN = 'unrecognized configuration parameter "transaction_timeout"'
_TRANSACTION_TIMEOUT_LEFT_OUT = (
    " [the server does not know pg_restore's transaction_timeout setting; restored without it]"
)


def _without_transaction_timeout(script: str) -> str:
    """*script* without that statement, looked for only among its opening ``SET`` lines."""
    lines = script.splitlines(keepends=True)
    for index, line in enumerate(lines):
        text = line.strip()
        if text == _SET_TRANSACTION_TIMEOUT:
            return "".join(lines[:index] + lines[index + 1 :])
        if text and not text.startswith(("--", "SET ", "\\restrict ")):
            break
    return script


def _run_psql_script(
    psql: str, script_path: Path, dbname: str, pg_env: dict[str, str]
) -> "subprocess.CompletedProcess[str]":
    return subprocess.run(  # noqa: S603 — fixed binary, no shell
        [
            psql,
            "--no-psqlrc",
            "--quiet",
            "--single-transaction",
            "--set",
            "ON_ERROR_STOP=1",
            "--dbname",
            dbname,
            "--file",
            str(script_path),
        ],
        capture_output=True,
        text=True,
        env={**os.environ, **pg_env},
    )


def _restore_without_transaction_timeout(
    pg_restore: str, dump_path: Path, dbname: str, pg_env: dict[str, str]
) -> "subprocess.CompletedProcess[str] | str":
    """What ``pg_restore`` did, as a checked script through psql; or why that cannot be done."""
    psql = shutil.which("psql")
    if psql is None:
        return "psql not found on PATH"
    script_path = dump_path.with_name("restore-empty.sql")
    converted = subprocess.run(  # noqa: S603 — fixed binary, no shell
        [
            pg_restore,
            "--clean",
            "--if-exists",
            "--no-owner",
            "--no-privileges",
            "--file",
            str(script_path),
            str(dump_path),
        ],
        capture_output=True,
        text=True,
    )
    if converted.returncode != 0:
        return f"pg_restore exited {converted.returncode} when it wrote the script"
    script = script_path.read_text(encoding="utf-8")
    try:
        _check_dump_script(script)
    except RestoreError as exc:
        return str(exc)
    script_path.write_text(_without_transaction_timeout(script), encoding="utf-8")
    return _run_psql_script(psql, script_path, dbname, pg_env)


# `pg_restore --list` lines: "<id>; <catalog oid> <oid> <TYPE> <namespace> <name> <owner>".
# TYPE is one or more upper-case words; a schema's own entry has namespace "-".
_TOC_SCHEMA_RE = re.compile(r"^\d+; \d+ \d+ SCHEMA - (.+) \S+$")
_TOC_IN_PUBLIC_RE = re.compile(r"^\d+; \d+ \d+ (?:[A-Z]+ )+public ")
# psql meta-commands pg_restore writes around its script output (PostgreSQL
# 17.6, 16.10, 15.14, 14.19, 13.22 and later): while restricted, psql refuses
# every other backslash command, so a crafted dump cannot run one.
_RESTRICT_RE = re.compile(r"^\\restrict ([A-Za-z0-9]+)$")
_UNRESTRICT_RE = re.compile(r"^\\unrestrict ([A-Za-z0-9]+)$")
_COPY_FROM_STDIN_RE = re.compile(r"^COPY .+ FROM stdin;$")
_RESTRICT_CLIENTS = "17.6, 16.10, 15.14, 14.19, 13.22"


@dataclass(frozen=True)
class _SchemaState:
    """An existing schema's owner, explicit grants and comment."""

    owner: str
    grants: Optional[tuple[tuple[str, str, bool], ...]]  # None = default ACL
    comment: Optional[str]


@dataclass(frozen=True)
class _ReplacePlan:
    """What a ``--force`` restore over tables will drop and replay."""

    schemas: list[str]
    state: dict[str, _SchemaState]
    script: str


def _dump_schemas(toc: str) -> list[str]:
    """Schemas a dump's objects live in: its SCHEMA entries, plus ``public``.

    ``pg_dump`` writes no CREATE for ``public``, so ``public`` counts when any
    entry is in it. System schemas never count.
    """
    lines = toc.splitlines()
    schemas: list[str] = []
    for line in lines:
        match = _TOC_SCHEMA_RE.match(line)
        if match and match.group(1) not in schemas:
            schemas.append(match.group(1))
    if "public" not in schemas and any(_TOC_IN_PUBLIC_RE.match(line) for line in lines):
        schemas.append("public")
    return [s for s in schemas if not s.startswith("pg_") and s != "information_schema"]


def _check_dump_script(script: str) -> None:
    r"""Refuse a script psql could run a meta-command from (``\!``, ``\i``, ...).

    The script must open with ``\restrict KEY`` before any statement and close
    with the matching ``\unrestrict KEY`` as its LAST non-comment line; psql
    refuses every other backslash command in between, and is unrestricted after
    the ``\unrestrict``, so nothing but comments may follow it. As a second
    check, no other line outside a ``COPY ... FROM stdin`` data block may start
    with a backslash.
    """
    key: Optional[str] = None
    in_copy = False
    closed = False
    for number, line in enumerate(script.splitlines(), start=1):
        if in_copy:
            in_copy = line != "\\."
            continue
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        if closed:
            raise RestoreError(
                f"the dump's SQL script has content at line {number} after its "
                "\\unrestrict, where psql no longer refuses backslash commands; "
                "refusing to replay it"
            )
        restrict = _RESTRICT_RE.match(line)
        if key is None:
            if restrict is None:
                raise RestoreError(
                    "the dump's SQL script does not start with \\restrict, so psql would "
                    "run any backslash command in it; refusing. --force over a database "
                    "that has tables needs PostgreSQL client tools that write it "
                    f"({_RESTRICT_CLIENTS} or later)"
                )
            key = restrict.group(1)
            continue
        unrestrict = _UNRESTRICT_RE.match(line)
        if unrestrict is not None and unrestrict.group(1) == key:
            closed = True
            continue
        if line.startswith("\\"):
            raise RestoreError(
                f"the dump's SQL script has a psql backslash command at line {number} "
                f"({line[:40]!r}); refusing to replay it"
            )
        if _COPY_FROM_STDIN_RE.match(line):
            in_copy = True
    if key is None or not closed:
        raise RestoreError(
            "the dump's SQL script does not end with the \\unrestrict that matches its "
            "\\restrict; refusing to replay it"
        )


def _schema_state(
    dsn: str, schemas: list[str]
) -> tuple[list[tuple[str, str]], dict[str, _SchemaState]]:
    """Extensions in *schemas*, and each existing schema's owner, grants and comment.

    Returns ``(extensions, state)`` with ``extensions`` as ``[(extension, schema)]``.
    A database error is a :class:`RestoreError` without the DSN.
    """
    import psycopg

    try:
        with psycopg.connect(dsn) as conn:
            extensions = [
                (str(ext), str(nsp))
                for ext, nsp in conn.execute(
                    "SELECT e.extname, n.nspname FROM pg_extension e"
                    " JOIN pg_namespace n ON n.oid = e.extnamespace"
                    " WHERE n.nspname = ANY(%s) ORDER BY 2, 1",
                    (schemas,),
                ).fetchall()
            ]
            rows = conn.execute(
                "SELECT n.nspname, pg_get_userbyid(n.nspowner), n.nspacl IS NULL,"
                " obj_description(n.oid, 'pg_namespace'),"
                " CASE a.grantee WHEN 0 THEN 'PUBLIC' ELSE pg_get_userbyid(a.grantee) END,"
                " a.privilege_type, a.is_grantable"
                " FROM pg_namespace n LEFT JOIN LATERAL aclexplode(n.nspacl) a ON true"
                " WHERE n.nspname = ANY(%s) ORDER BY 1, 5, 6",
                (schemas,),
            ).fetchall()
    except psycopg.Error as exc:
        raise RestoreError(
            f"cannot read the target database's schemas ({_redact_dsn(dsn)}): "
            f"{_database_error_text(exc, dsn)}"
        ) from None
    grants: dict[str, list[tuple[str, str, bool]]] = {}
    heads: dict[str, tuple[str, bool, Optional[str]]] = {}
    for nspname, owner, default_acl, comment, grantee, privilege, grantable in rows:
        name = str(nspname)
        heads[name] = (str(owner), bool(default_acl), None if comment is None else str(comment))
        if grantee is not None and grantee != owner:
            grants.setdefault(name, []).append((str(grantee), str(privilege), bool(grantable)))
    state = {
        name: _SchemaState(
            owner=owner,
            grants=None if default_acl else tuple(grants.get(name, [])),
            comment=comment,
        )
        for name, (owner, default_acl, comment) in heads.items()
    }
    return extensions, state


def _ident(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _literal(text: str) -> str:
    """An SQL string literal that reads the same under any ``standard_conforming_strings``.

    An ``E''`` string always treats a backslash as an escape, so both quotes and
    backslashes are doubled and the text cannot end the literal early: a schema
    comment is data from the target database, never psql input.
    """
    return "E'" + text.replace("\\", "\\\\").replace("'", "''") + "'"


def _inside_restrict(script: str, prelude: str) -> str:
    r"""*script* with *prelude* placed right after its opening ``\restrict KEY`` line.

    Everything psql runs then sits inside the restricted region, where it
    refuses every meta-command. :func:`_check_dump_script` has already shown the
    script opens with that line (before any statement), so it is found first.
    """
    lines = script.splitlines(keepends=True)
    for index, line in enumerate(lines):
        if _RESTRICT_RE.match(line.rstrip("\r\n")):
            return "".join(lines[: index + 1]) + prelude + "".join(lines[index + 1 :])
    raise RestoreError("the dump's SQL script has no \\restrict line; refusing to replay it")


def _schema_reset_sql(
    schemas: list[str], created_by_dump: set[str], state: dict[str, _SchemaState]
) -> str:
    """Drop the dump's schemas; recreate those the dump does not, as they were."""
    out = [f"DROP SCHEMA IF EXISTS {_ident(schema)} CASCADE;" for schema in schemas]
    for schema in schemas:
        if schema in created_by_dump:
            continue
        out.append(f"CREATE SCHEMA {_ident(schema)};")
        if schema not in state:
            continue
        current = state[schema]
        out.append(f"ALTER SCHEMA {_ident(schema)} OWNER TO {_ident(current.owner)};")
        for grantee, privilege, grantable in current.grants or ():
            role = "PUBLIC" if grantee == "PUBLIC" else _ident(grantee)
            option = " WITH GRANT OPTION" if grantable else ""
            out.append(f"GRANT {privilege} ON SCHEMA {_ident(schema)} TO {role}{option};")
        if current.comment is not None:
            out.append(f"COMMENT ON SCHEMA {_ident(schema)} IS {_literal(current.comment)};")
    return "\n".join(out) + "\n"


def _creates_schema(script: str, schema: str) -> bool:
    return any(
        re.search(rf"^CREATE SCHEMA {re.escape(form)};$", script, re.MULTILINE)
        for form in (schema, _ident(schema))
    )


def _require_psql() -> str:
    psql = shutil.which("psql")
    if psql is None:
        raise PsqlNotFoundError(
            "psql not found on PATH — `nova restore --force` over a database that "
            "has tables needs psql (Debian/Ubuntu: `apt install postgresql-client`; "
            "macOS: `brew install libpq`)"
        )
    return psql


def _prepare_replace(pg_restore: str, dump_path: Path, dsn: str) -> _ReplacePlan:
    """Read the dump and the target, and check both, changing nothing.

    Raises :class:`RestoreError` when the dump cannot be read, a schema to drop
    holds an extension (dropping the schema would drop it, and the dump may not
    recreate it), or the dump's SQL script could run a psql meta-command.
    """

    def tool_error(what: str, proc: "subprocess.CompletedProcess[str]") -> RestoreError:
        text = _without_dsn(proc.stderr or "no stderr", dsn).strip()
        return RestoreError(f"{what} exited {proc.returncode}: {text[:500]}")

    listing = subprocess.run(  # noqa: S603 — fixed binary, no shell
        [pg_restore, "--list", str(dump_path)], capture_output=True, text=True
    )
    if listing.returncode != 0:
        raise tool_error("pg_restore --list", listing)
    schemas = _dump_schemas(listing.stdout)
    extensions, state = _schema_state(dsn, schemas)
    if extensions:
        held = ", ".join(f"{ext} (schema {nsp})" for ext, nsp in extensions)
        raise RestoreError(
            f"refusing --force: the restore drops the schemas in the dump "
            f"({', '.join(schemas)}), and they hold the extension(s) {held}, which would "
            f"be dropped with them. Restore into a new, empty database instead."
        )
    script_path = dump_path.with_name(dump_path.name + ".sql")
    converted = subprocess.run(  # noqa: S603 — fixed binary, no shell
        [pg_restore, "--no-owner", "--no-privileges", "--file", str(script_path), str(dump_path)],
        capture_output=True,
        text=True,
    )
    if converted.returncode != 0:
        raise tool_error("pg_restore", converted)
    script = script_path.read_text(encoding="utf-8")
    _check_dump_script(script)
    return _ReplacePlan(schemas=schemas, state=state, script=script)


def _preflight_replace(set_path: Path, dsn: str) -> list[str]:
    """Pre-flight for ``--force`` over tables: everything that can refuse, first.

    Runs before the home is prepared, the safety dump is taken or anything is
    extracted, so a refusal changes nothing. Returns the schemas to replace.
    """
    import tempfile

    _require_psql()
    pg_restore = shutil.which("pg_restore")
    if pg_restore is None:
        raise PgRestoreNotFoundError(
            "pg_restore not found on PATH — restoring a pg-dump set needs the "
            "Postgres client tools (Debian/Ubuntu: `apt install "
            "postgresql-client`; macOS: `brew install libpq`)"
        )
    with tempfile.TemporaryDirectory(prefix="nova-restore-pg-") as tmp:
        dump_path = Path(tmp) / _PG_DUMP_MEMBER
        with open_set(set_path) as tar:
            fh = tar.extractfile(_PG_DUMP_MEMBER)
            if fh is None:
                raise RestoreError(f"pg-dump set has no {_PG_DUMP_MEMBER} member")
            with fh, open(dump_path, "wb") as out:
                shutil.copyfileobj(fh, out)
        return _prepare_replace(pg_restore, dump_path, dsn).schemas


def _replace_schemas_and_restore(
    pg_restore: str,
    dump_path: Path,
    dsn: str,
    dbname: str,
    pg_env: dict[str, str],
    skew: str,
    local_version: str,
    manifest: BackupManifest,
) -> RestoreStepResult:
    """Replace the dump's schemas and restore the dump, in one transaction.

    ``pg_restore --clean`` drops a partitioned table's constraints one at a
    time and fails on the first inherited one, so ``--force`` over a migrated
    database never worked. Instead one ``psql --single-transaction`` script
    drops only the schemas the dump's objects live in, recreates the ones the
    dump does not create (``public``) with their owner, grants and comment as
    they were, and replays the dump. Any error rolls all of it back. Everything
    that can refuse ran in :func:`_preflight_replace` already; it is checked
    again here on the exact script that runs.
    """

    name = "pg-restore"
    psql = _require_psql()

    def failed(text: str) -> RestoreStepResult:
        detail = _without_dsn(text, dsn).strip()
        return RestoreStepResult(
            name=name,
            ok=False,
            detail=(
                f"{detail[:500]}{skew}"
                f"{_version_skew_hint(local_version, manifest.pg_client_version, dsn)}"
            ),
        )

    try:
        plan = _prepare_replace(pg_restore, dump_path, dsn)
    except RestoreError as exc:
        return failed(f"{exc} (nothing was changed — target unchanged)")
    created = {schema for schema in plan.schemas if _creates_schema(plan.script, schema)}
    full_path = dump_path.with_name("restore-replace.sql")
    # DROP SCHEMA ... CASCADE writes one NOTICE per dropped object; keep stderr
    # to warnings and errors (for this transaction only) so the error that
    # stopped psql shows.
    # Placed after the script's \restrict, so psql refuses a meta-command in it.
    prelude = "SET LOCAL client_min_messages = warning;\n" + _schema_reset_sql(
        plan.schemas, created, plan.state
    )
    try:
        full_script = _inside_restrict(plan.script, prelude)
    except RestoreError as exc:
        return failed(f"{exc} (nothing was changed — target unchanged)")
    full_path.write_text(full_script, encoding="utf-8")
    proc = _run_psql_script(psql, full_path, dbname, pg_env)
    if proc.returncode != 0 and _TRANSACTION_TIMEOUT_UNKNOWN in (proc.stderr or ""):
        # The reset SQL stands before the dump's own SET lines, so take it out of those first.
        full_path.write_text(
            _inside_restrict(_without_transaction_timeout(plan.script), prelude), encoding="utf-8"
        )
        proc = _run_psql_script(psql, full_path, dbname, pg_env)
        skew += _TRANSACTION_TIMEOUT_LEFT_OUT
    if proc.returncode != 0:
        stderr = proc.stderr or ""
        errors = [line for line in stderr.splitlines() if "ERROR:" in line or "FATAL:" in line]
        return failed(
            f"psql exited {proc.returncode} (single transaction rolled back — target "
            f"unchanged): {chr(10).join(errors) if errors else stderr[-400:] or 'no stderr'}"
        )
    return RestoreStepResult(
        name=name,
        ok=True,
        detail=(
            f"schemas {', '.join(plan.schemas)} replaced and dump restored into "
            f"{_redact_dsn(dsn)} (single transaction){skew}"
        ),
    )


_PG_VERSION_RE = re.compile(r"\(PostgreSQL\)\s+(\d+)")


def _pg_major(version_text: Optional[str]) -> Optional[int]:
    """Major version from ``pg_dump --version`` / ``pg_restore --version`` output.

    ``"pg_restore (PostgreSQL) 17.12 (Debian 17.12-1.pgdg13+1)"`` → ``17``.
    """
    if not version_text:
        return None
    match = _PG_VERSION_RE.search(version_text)
    return int(match.group(1)) if match else None


def _pg_server_major(dsn: str) -> Optional[int]:
    """The target server's major version, or None when it cannot be read."""
    try:
        import psycopg

        with psycopg.connect(dsn) as conn:
            return int(conn.info.server_version) // 10000
    except Exception:  # noqa: BLE001 — diagnostics only; never mask the real failure
        return None


def _version_skew_hint(
    restore_client: Optional[str], dump_client: Optional[str], dsn: str
) -> str:
    """Name both versions when a failed restore is explained by a version mismatch.

    Measured against a postgres:16 server (#207): pg_restore 17+ sends
    ``SET transaction_timeout``, which 16 rejects — whatever pg_dump wrote the
    set — and pg_restore cannot read an archive written by a newer pg_dump.
    """
    client_major = _pg_major(restore_client)
    if client_major is None:
        return ""
    hints = []
    dump_major = _pg_major(dump_client)
    if dump_major is not None and dump_major > client_major:
        hints.append(
            f"the set was dumped by pg_dump {dump_major} and pg_restore {client_major} "
            f"cannot read a newer archive — restore with pg_restore {dump_major} or newer"
        )
    server_major = _pg_server_major(dsn)
    if server_major is not None and client_major > server_major:
        hints.append(
            f"pg_restore {client_major} is newer than the target server "
            f"(PostgreSQL {server_major}) and can send settings it rejects — restore "
            f"with pg_restore {server_major} (e.g. postgresql-client-{server_major}, or "
            f"pg_restore inside the server's container), or upgrade the server"
        )
    return "".join(f" [version mismatch: {h}]" for h in hints)


def _run_pg_migrations(dsn: str) -> RestoreStepResult:
    """``alembic upgrade head`` on BOTH Postgres tracks (ADR-0211 D4).

    A restored database holds the MetadataStore tables and the registry tables,
    and each set has its own Alembic track and version table. Upgrading only
    the MetadataStore track left an older dump's registry tables behind head
    while the step still said "upgrade head complete". Both tracks run, each
    one is named in the detail, and the step fails when either one fails.
    """
    from novafabric.metadata_store.cli import run_alembic_upgrade

    meta_ok, meta_detail = run_alembic_upgrade("postgres", dsn=dsn)
    reg_ok, reg_detail = _run_pg_registry_track(dsn)
    return RestoreStepResult(
        name="pg-migrations",
        ok=meta_ok and reg_ok,
        detail=f"metadata track: {meta_detail}; registry track: {reg_detail}",
    )


def _run_pg_registry_track(dsn: str) -> tuple[bool, str]:
    """Upgrade the registry track (``alembic/postgres``) of the restored DB to head.

    A dump of a database whose registry tables were created without an Alembic
    stamp (``nova migrate-to-postgres``, the Postgres lineage store) is
    upgraded cleanly only because p0001/p0002 create every table and index
    ``IF NOT EXISTS`` (``task/registry-pg-idempotent``); without that change
    such a restore fails this step with ``DuplicateTable`` and reports it.

    The DSN is never echoed: database errors are reported by exception type
    only, as ``nova db upgrade --track registry`` does.
    """
    try:
        from novafabric.migrations.registry_track import (  # noqa: PLC0415
            RegistryMigrationsUnavailableError,
            upgrade_registry_to_head,
        )
    except ImportError as exc:
        return False, f"registry migrations unavailable ({type(exc).__name__})"
    try:
        head = upgrade_registry_to_head("postgres", dsn)
    except RegistryMigrationsUnavailableError as exc:
        # Raised before any connection is made; the message names no URL.
        return False, f"registry migrations unavailable: {exc}"
    except Exception as exc:  # noqa: BLE001 — alembic/db failure; never echo the DSN
        return False, (
            f"alembic upgrade head failed ({type(exc).__name__}) — run "
            "`nova db upgrade --track registry --backend postgres` against the "
            "restored database"
        )
    return True, f"alembic upgrade head complete (head={head or 'unknown'})"


def _verify_pg_counts(dsn: str, manifest: BackupManifest) -> RestoreStepResult:
    """Live per-table counts vs dump-time counts recorded in the manifest.

    Honest slice (ADR-0217 D5): sets that predate manifest 0.2.0 (or were
    dumped without psycopg) carry no counts — the step passes with an explicit
    "skipped" detail rather than pretending to have verified anything.
    """
    import psycopg

    name = "verify-db-counts"
    if not manifest.pg_table_counts:
        return RestoreStepResult(
            name=name,
            ok=True,
            detail="set predates recorded row counts — count verification skipped",
        )
    mismatches: list[str] = []
    checked = 0
    try:
        with psycopg.connect(dsn) as conn:
            for table, expected in manifest.pg_table_counts.items():
                row = conn.execute(f"SELECT count(*) FROM {table}").fetchone()  # noqa: S608
                actual = int(row[0]) if row else 0
                checked += 1
                if actual != expected:
                    mismatches.append(f"{table}: expected {expected}, got {actual}")
    except psycopg.Error as exc:
        return RestoreStepResult(
            name=name,
            ok=False,
            detail=f"count verification failed: {_database_error_text(exc, dsn)}",
        )
    if mismatches:
        return RestoreStepResult(name=name, ok=False, detail="; ".join(mismatches))
    return RestoreStepResult(
        name=name, ok=True, detail=f"{checked} table count(s) match the manifest"
    )


def _verify_pg_rls(dsn: str) -> RestoreStepResult:
    """Verify, re-apply and re-verify the RLS posture (ADR-0217 D5.3).

    ``--no-privileges`` restores may lose role-linked state. The posture is read first, so
    drift in the restored database is reported (not masked by the repair), then the idempotent
    schema-ensure re-applies ENABLE/FORCE RLS + the tenant_isolation policy, then the rls
    helpers assert the result — proven, not assumed.

    All three verifiers ADR-0229 names are run, and the role split is not
    optional among them. ``BYPASSRLS`` on a role makes Postgres skip row-level
    security outright, whatever the table's forced-RLS flag says and whatever
    the policy text is, so a restore into a cluster where ``novafabric_app``
    carries it would satisfy both table-level checks while tenant isolation is
    entirely defeated. Checking only those two is not a weaker proof of the same
    thing — it is a proof that goes vacuous under exactly the condition the
    third check exists to detect. And ``--no-privileges`` losing *role-linked*
    state, this function's own stated reason for re-verifying, is precisely how
    that attribute drifts.
    """
    import psycopg

    from novafabric.metadata_store.postgres import _TENANT_TABLES, PostgresMetadataStore
    from novafabric.metadata_store.rls import (
        verify_force_rls,
        verify_policy_text,
        verify_role_split,
    )

    name = "verify-rls"
    try:
        # Read the posture BEFORE re-applying it. bootstrap() writes ENABLE + FORCE and
        # recreates the policy, so a check made afterwards can only confirm what it just
        # wrote: drift in the restored database was invisible (review storage-backup-19).
        with psycopg.connect(dsn) as conn:
            before_forced = verify_force_rls(conn, _TENANT_TABLES)
            before_policies = verify_policy_text(conn, _TENANT_TABLES)
        drifted = [
            t for t in _TENANT_TABLES
            if not before_forced.get(t) or not before_policies.get(t)
        ]
        store = PostgresMetadataStore(dsn)
        store.bootstrap()
        with psycopg.connect(dsn) as conn:
            forced = verify_force_rls(conn, _TENANT_TABLES)
            policies = verify_policy_text(conn, _TENANT_TABLES)
            roles = verify_role_split(conn)
    except Exception as exc:  # noqa: BLE001 — any failure is a failed restore
        return RestoreStepResult(
            name=name,
            ok=False,
            detail=f"RLS verification failed: {_database_error_text(exc, dsn)}",
        )
    bad = [t for t in _TENANT_TABLES if not forced.get(t) or not policies.get(t)]
    if bad:
        return RestoreStepResult(
            name=name,
            ok=False,
            detail=f"RLS not enforced on: {', '.join(bad)}",
        )
    # A missing key is a failure, not a pass: verify_role_split() omits any role
    # it did not find, so treating absence as "no BYPASSRLS" would report success
    # precisely when the app role does not exist to be checked.
    if roles.get("novafabric_app_bypassrls") is not False:
        return RestoreStepResult(
            name=name,
            ok=False,
            detail=(
                "novafabric_app has BYPASSRLS or is missing — RLS is bypassed "
                "regardless of FORCE RLS and policy text; tenant isolation is not enforced"
            ),
        )
    drift_note = (
        f"; DRIFT found in the restored database on {', '.join(drifted)} and re-applied"
        if drifted else ""
    )
    return RestoreStepResult(
        name=name,
        ok=True,
        detail=(
            f"ENABLE + FORCE RLS + tenant_isolation (USING and WITH CHECK) verified on "
            f"{len(_TENANT_TABLES)} table(s); novafabric_app confirmed without BYPASSRLS"
            f"{drift_note}"
        ),
    )


def _ratchet_advance(home: Path, audit_log: Path) -> RestoreStepResult:
    """Burn regressed ratchet epochs after restore (ADR-0216 D5).

    A restored ratchet state whose epoch is behind the restored epoch
    registry's maximum could re-derive already-rotated epoch keys — a
    forward-security violation. Rotate each such node past the registry max.
    Undetectable when the registry itself was lost (residual risk, documented:
    operators SHOULD rotate once after any restore). Each rotation is recorded in
    *audit_log*, the log this restore writes to.
    """
    name = "ratchet-advance"
    state_dir = home / "seal" / "ratchet"
    registry = state_dir / "epoch-registry.jsonl"
    if not state_dir.is_dir() or not registry.is_file():
        return RestoreStepResult(
            name=name, ok=True, detail="no ratchet state in restored home — skipped"
        )

    max_epoch: dict[str, int] = {}
    with registry.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                record = json.loads(line)
            except json.JSONDecodeError:
                continue
            node = record.get("node_id")
            epoch = record.get("epoch")
            if isinstance(node, str) and isinstance(epoch, int):
                max_epoch[node] = max(max_epoch.get(node, -1), epoch)

    from novafabric.trust.novaseal.ratchet import RatchetError, load_state, rotate

    advanced: list[str] = []
    current: list[str] = []
    for state_file in sorted(state_dir.glob("*.json")):
        node_id = state_file.stem
        try:
            state = load_state(node_id, state_dir)
        except RatchetError as exc:
            return RestoreStepResult(
                name=name, ok=False, detail=f"corrupt ratchet state for {node_id!r}: {exc}"
            )
        registered = max_epoch.get(node_id, state.epoch)
        if state.epoch >= registered:
            current.append(f"{node_id}@{state.epoch}")
            continue
        start = state.epoch
        try:
            while state.epoch <= registered:
                state = rotate(
                    node_id, state_dir, actor="nova restore", audit_log=audit_log
                )
        except RatchetError as exc:
            return RestoreStepResult(
                name=name,
                ok=False,
                detail=f"failed to advance {node_id!r} past regressed epochs: {exc}",
            )
        advanced.append(
            f"{node_id} advanced {start}→{state.epoch} (epoch regression on restore)"
        )

    detail_parts = []
    if advanced:
        detail_parts.append("; ".join(advanced))
    if current:
        detail_parts.append(f"{len(current)} node(s) already current")
    return RestoreStepResult(
        name=name, ok=True, detail="; ".join(detail_parts) or "no ratchet nodes"
    )


def _verify_state_dbs(home: Path, members: list[BackupMember]) -> RestoreStepResult:
    """Every restored store must be provably openable (ADR-0216 D5).

    SQLite members pass ``PRAGMA integrity_check``; DuckDB opens read-only.
    Restore is not complete until every store opens clean.
    """
    name = "verify-state-dbs"
    failures: list[str] = []
    checked = 0
    for member in members:
        # Only NovaFabric's own stores: a capsule may hold any file, whatever its
        # name, and opening one as a database could also write beside it.
        if member.kind not in ("registry", "state_db"):
            continue
        if member.origin != "home" or not member.path.endswith((".db", ".duckdb")):
            continue
        db_path = home / member.path
        if not db_path.is_file():
            failures.append(f"{member.path}: missing after extraction")
            continue
        if member.path.endswith(".duckdb"):
            checked += 1
            try:
                import duckdb

                duckdb.connect(str(db_path), read_only=True).close()
            except ImportError:
                checked -= 1  # honestly not checked rather than silently passed
                failures.append(
                    f"{member.path}: duckdb module unavailable — cannot verify"
                )
            except Exception as exc:  # noqa: BLE001 — any failure fails the restore
                failures.append(f"{member.path}: {exc}")
            continue
        checked += 1
        try:
            conn = sqlite3.connect(db_path)
            try:
                row = conn.execute("PRAGMA integrity_check").fetchone()
            finally:
                conn.close()
            if row is None or row[0] != "ok":
                failures.append(f"{member.path}: integrity_check={row[0] if row else None}")
        except sqlite3.Error as exc:
            failures.append(f"{member.path}: {exc}")
    if failures:
        return RestoreStepResult(
            name=name, ok=False, detail="; ".join(failures)
        )
    return RestoreStepResult(
        name=name, ok=True, detail=f"{checked} state store(s) open clean"
    )


def _verify_storage(home: Path, *, is_pg: bool = False) -> RestoreStepResult:
    """Doctor storage check (programmatic): backend reachable, schema present.

    A restored home without ``registry.db`` passes only for a ``pg-dump`` set,
    whose metadata lives in Postgres and was verified by the pg steps. A
    ``local-full`` set always carries ``registry.db`` (create refuses without
    one), so its absence after a restore means the set is incomplete — it used
    to pass with a "delegated to pg steps" detail no pg step ever backed.
    """
    from novafabric.storage import get_backend

    registry_db = home / "registry.db"
    if not registry_db.exists():
        if not is_pg:
            return RestoreStepResult(
                name="verify-storage",
                ok=False,
                detail=(
                    f"no registry.db at {registry_db} after restoring a "
                    "local-full set — the set does not carry the registry "
                    "(create always includes it), restore incomplete"
                ),
            )
        return RestoreStepResult(
            name="verify-storage",
            ok=True,
            detail="no registry.db in set — storage check delegated to pg steps",
        )
    try:
        info = get_backend(backend="sqlite", db_path=registry_db).info()
    except Exception as exc:  # noqa: BLE001 — any failure is a failed restore
        return RestoreStepResult(
            name="verify-storage", ok=False, detail=f"storage check failed: {exc}"
        )
    if info.schema_version is None:
        return RestoreStepResult(
            name="verify-storage",
            ok=False,
            detail=f"restored registry at {registry_db} has no schema_version",
        )
    return RestoreStepResult(
        name="verify-storage",
        ok=True,
        detail=(
            f"backend={info.backend} schema_version={info.schema_version} "
            f"tables={len(info.row_counts)}"
        ),
    )


def _holds_only_promotion_policy(db_path: Path) -> bool:
    """Whether *db_path* has the promotion policy's table and no other.

    ``PolicyStore`` keeps its table in the seal log's file and creates that file, so
    a server that never sealed a capsule has one with no log in it. Any other
    content without the log's tables is a damaged log and must fail.
    """
    from novafabric._sqlite_snapshot import read_without_writing

    names = read_without_writing(
        db_path,
        lambda conn: {
            str(row[0])
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        },
    )
    return names - {"sqlite_sequence"} == {"promote_policy"}


def _verify_seal_log(home: Path) -> RestoreStepResult:
    """`nova seal log verify` equivalent, when a Merkle log exists under home."""
    merkle_db = home / "novaseal-merkle.db"
    if not merkle_db.exists():
        return RestoreStepResult(
            name="verify-seal-log",
            ok=True,
            detail="no Merkle log under home — seal log verify skipped",
        )
    from novafabric.trust.novaseal.merkle import MerkleLog

    try:
        if _holds_only_promotion_policy(merkle_db):
            return RestoreStepResult(
                name="verify-seal-log",
                ok=True,
                detail=(
                    f"{merkle_db.name} holds only the promotion policy, no Merkle log "
                    "— seal log verify skipped"
                ),
            )
        log = MerkleLog(merkle_db, read_only=True)
        try:
            result = log.verify_consistency()
        finally:
            log.close()
    except Exception as exc:  # noqa: BLE001 — any failure is a failed restore
        return RestoreStepResult(
            name="verify-seal-log", ok=False, detail=f"seal log verify failed: {exc}"
        )
    if not result.consistent:
        return RestoreStepResult(
            name="verify-seal-log",
            ok=False,
            detail=(
                f"Merkle log INCONSISTENT ({len(result.errors)} error(s)): "
                + "; ".join(result.errors[:3])
            ),
        )
    return RestoreStepResult(
        name="verify-seal-log",
        ok=True,
        detail=f"Merkle log consistent ({result.leaf_count} leaves)",
    )


# ---------------------------------------------------------------------------
# Crypto-shred internals
# ---------------------------------------------------------------------------

def _read_shred_records(decision_log_path: Path) -> Optional[list[dict[str, object]]]:
    """Applied CRYPTO_SHRED RetentionActionRecords from the decision log.

    Returns None when no log exists; otherwise the (possibly empty) list.
    """
    if not file_is_there(decision_log_path):
        return None
    records: list[dict[str, object]] = []
    for entry in _iter_log_entries(decision_log_path):
        if entry is None or entry.get("event_type") != _RETENTION_EVENT:
            continue  # an unparsed line is a chain error (_audit_chain_errors)
        details = entry.get("details")
        if (
            isinstance(details, dict)
            and details.get("action") == "crypto-shred"
            and details.get("outcome") == "applied"
        ):
            records.append(details)
    return records


@dataclass(frozen=True)
class _ShredNote:
    """A shred that a key store holds as not yet on record."""

    row: tuple[str, bytes, bytes]
    receipt: dict[str, object]
    #: Of the home being restored: its store, or one that a restore moved aside.
    own: bool


def _read_shred_notes(
    home: Path,
) -> tuple[dict[str, _ShredNote], dict[str, list[Path]], list[Path]]:
    """The notes of shreds that are not on record, by record id.

    A sweep commits one with the deletion of the key, and drops it when the receipt and
    the audit entry are written (:meth:`DEKStore.unrecorded_erasures`), so it proves which
    key is gone. Read from the restored store, from those that restores moved aside, and
    from the deployment's present home. Also returned: the stores of each note that
    cannot be read, by record id, and the stores that cannot be read at all.
    """
    from novafabric._paths import nova_home  # noqa: PLC0415

    stores: dict[str, tuple[Path, bool]] = {}
    unread: list[Path] = []
    for root, own in ((home, True), (nova_home(), False)):
        # The directories, not the files in them: a file that cannot be seen is to be named.
        try:
            asides = _aside_dirs(root)
        except OSError:
            asides = []
            unread.append(root)  # a moved-aside store in it would be passed over
        for db in (root / DEK_DB, *(aside / DEK_DB for aside in asides)):
            stores.setdefault(os.path.realpath(db), (db, own))  # no error on a link loop
    notes: dict[str, _ShredNote] = {}
    damaged: dict[str, list[Path]] = {}
    for db, own in stores.values():
        try:
            rows = read_unrecorded_erasures(db)
        except (sqlite3.Error, OSError):
            unread.append(db)
            continue
        for row in rows:
            record_id, receipt_json, record_json = row
            erasure = read_erasure_note(record_json)
            try:
                record = erasure or RetentionActionRecord.model_validate_json(record_json)
                receipt = ErasureReceipt.model_validate_json(receipt_json)
            except ValueError:  # its text is not shown: it can name the subject
                damaged.setdefault(record_id, []).append(db)
                continue
            # An erasure of copies without a readable key names none, and is no damage.
            if record.record_id != record_id or (
                erasure is None and receipt.dek_fingerprint is None
            ):
                damaged.setdefault(record_id, []).append(db)
                continue
            notes.setdefault(record_id, _ShredNote(row, receipt.model_dump(mode="json"), own))
    return notes, damaged, list(dict.fromkeys(unread))


def _keep_shred_notes(
    dek_db: Path, notes: dict[str, _ShredNote], record_ids: set[str]
) -> Optional[str]:
    """Put into the restored store the notes that are of it, or say why that failed.

    The set's store is older than the shreds. Without the note no sweep would record them,
    and a later restore would not know of them. A note of the present home is taken only
    for a record or a key of the restored data: that home may be another deployment's.
    """
    if not notes:
        return None
    try:
        held = {_fingerprint_of(dek_hex) for _, dek_hex, _ in _dek_rows(dek_db)}
        keep_unrecorded_erasures(
            dek_db,
            [
                note.row
                for record_id, note in notes.items()
                if note.own
                or record_id in record_ids
                or held.intersection(named_fingerprints(note.receipt))
            ],
        )
    except (sqlite3.Error, OSError, SealedCapsuleError) as exc:
        return f"the note of a shred is not kept in {dek_db} ({type(exc).__name__})"
    return None


def _has_keys(dek_db: Path) -> bool:
    """Whether the store holds a key; one that cannot be read may. Makes no database."""
    try:
        return file_is_there(dek_db) and bool(_dek_rows(dek_db))
    except (sqlite3.Error, OSError):
        return True


def _aside_dirs(root: Path) -> list[Path]:
    """The ``.pre-restore-…/`` directories in *root*; none when it is not there.

    Not ``Path.glob``, which answers with nothing for a directory that it cannot list.

    Raises:
        OSError: *root* cannot be listed.
    """
    try:
        names = os.listdir(root)
    except (FileNotFoundError, NotADirectoryError):
        if leads_through_broken_link(root):
            raise
        return []
    return [root / name for name in sorted(names) if name.startswith(_PRE_RESTORE_PREFIX)]


def _decision_logs(home: Path, decision_log: Path) -> list[Path]:
    """The logs of what was destroyed: *decision_log*, and those that restores moved aside.

    Into *home*, and into the deployment's present home: an older set restored there moved
    aside the only log of what happened since.
    """
    from novafabric._paths import nova_home  # noqa: PLC0415

    logs = [decision_log, *_aside_audit_logs(home), *_aside_audit_logs(nova_home())]
    return list({os.path.realpath(log): log for log in logs}.values())


def _decision_logs_or_refuse(home: Path, decision_log: Path) -> list[Path]:
    """:func:`_decision_logs`, asked before anything is changed."""
    try:
        return _decision_logs(home, decision_log)
    except OSError as exc:
        raise RestoreError(
            f"cannot list {exc.filename} ({exc.strerror}). Earlier restores move audit logs "
            "there, and a purge or a shred on record only in them would be missed. Nothing "
            "was changed. Give access to it (permissions, storage that is not mounted) and "
            f"restore again. {_KEEP_THE_HOME}"
        ) from exc


def _aside_audit_logs(home: Path) -> list[Path]:
    """Where each ``--force`` restore into *home* left an audit log (replay is a union).

    Not only those that are there: whether one is, is for its reader to find out, and an
    error if that cannot be told.
    """
    return [aside / "external" / "audit" / "audit.jsonl" for aside in _aside_dirs(home)]


def _iter_log_entries(log_path: Path) -> Iterator[Optional[dict[str, object]]]:
    """Every non-blank line of an audit log: its JSON object, or None when unparsed.

    Decoded per line, as :meth:`AuditLog.verify` does: a line that is not UTF-8,
    not JSON or not a JSON object yields None instead of raising (a text-mode
    read raised UnicodeDecodeError mid-restore, and ``entry.get`` on a list
    raised AttributeError).
    """
    with log_path.open("rb") as fh:
        for raw in fh:
            raw = raw.strip()
            if not raw:
                continue
            try:
                entry = json.loads(raw.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
                yield None
                continue
            yield entry if isinstance(entry, dict) else None


def _read_erasure_fingerprints(log_path: Path) -> tuple[set[str], set[str]]:
    """Key fingerprints of COMPLETED ``erasure.request`` entries, and the entries without one.

    Returns ``(fingerprints, unfingerprinted)``; the second set holds one identity per
    completed entry whose ``dek_fingerprint`` is absent or malformed, so the same
    entry seen in two logs (restored + moved-aside) is counted once. Only COMPLETED
    entries count: DEFERRED, HELD and FAILED erasures destroyed nothing.
    """
    fingerprints: set[str] = set()
    unfingerprinted: set[str] = set()
    for entry in _iter_log_entries(log_path):
        if entry is None or entry.get("event_type") != _ERASURE_EVENT:
            continue  # an unparsed line is a chain error (_audit_chain_errors)
        details = entry.get("details")
        if not isinstance(details, dict) or details.get("state") != "COMPLETED":
            continue
        named = [f for f in named_fingerprints(details) if _FINGERPRINT_RE.match(f)]
        fingerprints.update(named)
        if not named:
            unfingerprinted.add(
                json.dumps([entry.get("timestamp"), details], sort_keys=True, default=str)
            )
    return fingerprints, unfingerprinted


def _subjects_with_fingerprints(
    rows: list[tuple[object, object, object]], fingerprints: set[str]
) -> list[tuple[Union[str, bytes], str, str]]:
    """``(subject_id, dek_hex, fingerprint)`` of every row whose key's fingerprint is logged."""
    from novafabric.pii.dek.store import dek_fingerprint  # noqa: PLC0415

    matched: list[tuple[Union[str, bytes], str, str]] = []
    for subject_id, dek_hex, _ in rows:
        if not isinstance(dek_hex, str):
            continue  # counted by the caller
        try:
            fingerprint = dek_fingerprint(dek_hex)
        except UnicodeEncodeError:
            continue  # not a hex key; it cannot be one that was fingerprinted
        if fingerprint in fingerprints:
            name = subject_id if isinstance(subject_id, bytes) else str(subject_id)
            matched.append((name, dek_hex, fingerprint))
    return matched


#: Where an operator reads what a decision-log chain break means and what can be
#: done about it (A98). Named in the refusal so the failure says how to recover.
CHAIN_BREAK_DOC = "docs/ops/backup-restore.md#decision-log-chain-breaks"
#: The same for a key that may be the shredded one or a newer one.
UNCLEAR_KEY_DOC = "docs/ops/backup-restore.md#a-key-that-cannot-be-told-from-a-newer-one"
#: How far apart the record and the receipt of one shred can be.
_SAME_SHRED = timedelta(minutes=5)
#: And for a shred whose receipt the restore cannot read.
MISSING_RECEIPT_DOC = "docs/ops/backup-restore.md#a-shred-whose-receipt-is-not-found"

_CHAIN_ERROR_LINE_RE = re.compile(r"^line (\d+): (.*)$", re.DOTALL)


def _describe_chain_break(log_path: Path, chain_errors: list[str]) -> str:
    """``<log>: first broken line N: <reason> (K chain error(s))`` for a refusal.

    The reason is the verifier's text up to its parenthesised detail (the stored
    and expected hashes), which says nothing an operator acts on. An error that
    names no line (the log could not be read) is given whole.
    """
    count = f"{len(chain_errors)} chain error(s)"
    match = _CHAIN_ERROR_LINE_RE.match(chain_errors[0])
    if match is None:
        return f"{log_path}: {chain_errors[0]} ({count})"
    reason = match.group(2).split(" (", 1)[0].strip()
    return f"{log_path}: first broken line {match.group(1)}: {reason} ({count})"


def _audit_chain_errors(log_path: Path) -> list[str]:
    """Hash-chain errors of an audit-log file (empty = the chain verifies)."""
    from novafabric.audit import AuditLog  # noqa: PLC0415

    try:
        return AuditLog(log_path).verify()
    except (OSError, ValueError) as exc:
        return [f"unreadable: {exc}"]


def _holds_binding_replay(
    home: Path,
    capsule_dir: Optional[Path],
    held_before: Sequence[str],
    dek_db: Path,
    subject_id: object,
) -> list[str]:
    """Holds in force before the restore moved anything, plus those in force now.

    With them the holds that retention bindings place on the capsules of *subject_id*.
    """
    return list(
        dict.fromkeys(
            [
                *held_before,
                *_active_hold_ids(home, capsule_dir),
                *_binding_hold_ids(home, capsule_dir, dek_db, subject_id),
            ]
        )
    )


def _binding_hold_ids(
    home: Path, capsule_dir: Optional[Path], dek_db: Path, subject_id: object
) -> list[str]:
    from novafabric._paths import capsule_dir_for_home  # noqa: PLC0415
    from novafabric.retention.binding_holds import (  # noqa: PLC0415
        all_binding_holds,
        holds_on_subject,
    )

    roots = [home / REGISTRIES_DIR]
    stores = capsule_stores(home, capsule_dir)
    for store in stores:
        roots.extend(capsule_base_holds_roots(store))
    # The restored store must be there; the other trees of a home need not.
    required = [capsule_dir_for_home(home)]
    if capsule_dir is not None:
        required.append(capsule_dir)
    try:
        if not isinstance(subject_id, str):  # a damaged name: it may be any subject
            return list(all_binding_holds(extra_roots=roots))
        known = [name for name, _, _ in _dek_rows(dek_db) if isinstance(name, str)]
        return list(
            holds_on_subject(
                subject_id,
                extra_roots=roots,
                known_subjects=known,
                stores=required,
                other_stores=stores,
            )
        )
    except (OSError, sqlite3.Error) as exc:
        return [f"__unreadable__:{exc.__class__.__name__}"]


def _hold_search_roots(home: Path, capsule_dir: Optional[Path]) -> list[Path]:
    """The restored home's ``registries/`` and the old hold locations beside its stores."""
    roots = [home / REGISTRIES_DIR]
    for store in capsule_stores(home, capsule_dir):
        roots.extend(capsule_base_holds_roots(store))
    return roots


@contextlib.contextmanager
def _placements_kept_out(home: Path, capsule_dir: Optional[Path]) -> Iterator[Optional[str]]:
    """Keep hold placement out while one key is checked against the holds and destroyed.

    Yields why the holds cannot be locked, or None. With a reason, keep the key.
    """
    from novafabric._paths import capsule_dir_for_home  # noqa: PLC0415

    with contextlib.ExitStack() as held:
        problem: Optional[str] = None
        try:
            held.enter_context(
                deletion_guard(
                    _hold_search_roots(home, capsule_dir),
                    store=capsule_dir or capsule_dir_for_home(home),
                )
            )
        except OSError as exc:
            problem = str(exc)
        yield problem


def _active_hold_ids(home: Path, capsule_dir: Optional[Path] = None) -> list[str]:
    """Active legal holds that bind this deployment or the restored home.

    The unified hold store (canonical ``$NOVAFABRIC_HOME/registries``, the legacy
    working-directory root), the restored home's own ``registries/`` and the old
    locations beside every capsule store (:func:`capsule_stores`). Holds are
    registry-global today, as for every other deletion path. Fails closed: a
    ledger that cannot be read counts as a hold.
    """
    from novafabric.retention.holds import active_hold_ids  # noqa: PLC0415

    try:
        return active_hold_ids(extra_roots=_hold_search_roots(home, capsule_dir))
    except OSError as exc:
        return [f"__unreadable__:{exc.__class__.__name__}"]


def _own_receipt_ref(record: dict[str, object]) -> Optional[str]:
    """The record's receipt path when it is named after the record or its item, else None."""
    ref, names = record.get("erasure_receipt_ref"), _own_receipt_names(record)
    return ref if isinstance(ref, str) and Path(ref).name in names else None


def _own_receipt_names(record: dict[str, object]) -> list[str]:
    """The two names the receipt of *record* can have: the item's, and the record's own.

    The sweep uses the second when the first is not to be had, or not safe to use.
    """
    item_id, record_id = record.get("item_id"), record.get("record_id")
    if not isinstance(item_id, str) or not item_id:
        return []
    names = [f"{item_id}.receipt.json"]
    if isinstance(record_id, str) and record_id.isalnum():
        names.append(shred_receipt_name(record_id))
    return names


def _shreds_repeated_by(
    record: dict[str, object], owners: dict[str, list[dict[str, object]]], home: Path
) -> list[str]:
    """Record ids of the shreds in *owners* whose receipt *record* names; each is replayed itself.

    By the same path: a sweep that shreds a subject over several capsules logs one path for
    all of them. Another path, as a sweep logs it after the home was moved, counts only when
    both receipts say the same, and for a receipt that is named after the owner's record
    (:func:`shred_receipt_name`), as a late receipt is, or that lists the capsule of
    *record* too and was written with the owner's shred (:func:`_written_with`). A capsule's
    name can be in two deployments, so the receipt of that name at another path can be of
    another shred.
    """
    ref = record.get("erasure_receipt_ref")
    if not isinstance(ref, str):
        return []
    repeated: list[str] = []
    for owner in owners.get(Path(ref).name, []):
        record_id = str(owner.get("record_id"))
        if owner.get("erasure_receipt_ref") != ref:
            found = _read_receipt(Path(ref), home) or _read_present_receipt(Path(ref), home)
            theirs = _shred_receipt(owner, home) or _receipt_of_a_moved_home(owner, home, owners)
            if found is None or theirs is None or found["subject_id"] != theirs["subject_id"]:
                continue
            capsules = found.get("capsule_ids_affected")
            if not (isinstance(capsules, list) and owner.get("item_id") in capsules):
                continue
            if Path(ref).name != shred_receipt_name(record_id) and not (
                record.get("item_id") in capsules and _written_with(found, owner)
            ):
                continue
        repeated.append(record_id)
    return repeated


def _named_receipt_may_be_old(record: dict[str, object], home: Path) -> bool:
    """Whether the receipt that *record* names may be of an earlier shred than it saw.

    A later shred of a capsule replaces its receipt, and a set holds the one of its own time.
    So when nothing is at the logged path, or only what this restore itself puts into *home*,
    a key that the receipt calls newer may be one that a shred missing from the log destroyed.
    A receipt at its logged path outside *home* is the deployment's present one: there, an
    ``already_shredded`` record does not date a shred (up to v0.122.0 a sweep wrote one for
    any receipt of that name, also while the subject had a key).
    """
    logged = Path(str(record.get("erasure_receipt_ref")))
    # realpath: a link loop is no error, as ``Path.resolve`` makes it on Python 3.12.
    return not os.path.lexists(logged) or Path(os.path.realpath(logged)).is_relative_to(
        os.path.realpath(home)
    )


def _shred_receipt(record: dict[str, object], home: Path) -> Optional[dict[str, object]]:
    """The erasure receipt of a shred record; its ``subject_id`` is a non-empty string.

    The receipt path comes from the log, so the receipt must belong to the record:
    a regular file (a symbolic link is refused) named ``<item_id>.receipt.json``,
    the name both receipt writers give it (``retention.actions`` and
    ``pii.erasure_queue``), or after the record itself
    (:func:`_own_receipt_names`). The log records an absolute path; when nothing is
    there (another machine, another home) the same name is read from the restored
    home's ``evidence/erasure/``; :func:`_receipt_of_a_moved_home` looks further.
    """
    receipt_ref = _own_receipt_ref(record)
    return None if receipt_ref is None else _read_receipt(Path(receipt_ref), home)


def _sibling_receipt(record: dict[str, object], home: Path) -> Optional[dict[str, object]]:
    """The receipt that an ``already_shredded`` record names under another capsule's name.

    One key covers every capsule of its subject, so the receipt of its shred lists each, and
    a later sweep of any of them names it. When the log lacks the record of the shred, this
    is what shows it. Taken only when it lists the record's capsule, and has the name of a
    capsule that it lists: a receipt that is named after a record needs that record. A
    receipt of v0.122.0 or earlier lists the first capsule only, and shows nothing for the
    others. Being listed does not show whose shred it was: a capsule name can be in two
    deployments. The caller also asks that the receipt name the key.
    """
    ref = record.get("erasure_receipt_ref")
    if record.get("reason") != _ALREADY_SHREDDED or not isinstance(ref, str):
        return None
    receipt = _read_receipt(Path(ref), home)
    capsules = None if receipt is None else receipt.get("capsule_ids_affected")
    if not isinstance(capsules, list) or record.get("item_id") not in capsules:
        return None
    named = Path(ref).name in {f"{capsule}.receipt.json" for capsule in capsules}
    return receipt if named else None


def _read_receipt(logged: Path, home: Path) -> Optional[dict[str, object]]:
    """The receipt at the path in the log, else the one of that name in *home*."""
    receipt_path = logged
    if not os.path.lexists(logged):
        receipt_path = home / "evidence" / "erasure" / logged.name
    # One that cannot be looked at or read proves nothing: its record stays unresolved.
    try:
        if receipt_path.is_symlink() or not receipt_path.is_file():
            return None
        receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):  # not UTF-8, not JSON, or nested too deeply
        return None
    if not isinstance(receipt, dict):
        return None
    subject = receipt.get("subject_id")
    return receipt if isinstance(subject, str) and subject else None


def _read_present_receipt(logged: Path, home: Path) -> Optional[dict[str, object]]:
    """The receipt of that name in the deployment's present home, after the home was moved.

    Only when neither the logged path nor the restored *home* has a file of that name: one
    that is there and was refused is not passed over.
    """
    from novafabric._paths import nova_home  # noqa: PLC0415

    if os.path.lexists(logged) or os.path.lexists(home / "evidence" / "erasure" / logged.name):
        return None
    return _read_receipt(logged, nova_home())


def _written_with(receipt: dict[str, object], shred: dict[str, object]) -> bool:
    """Whether the times allow *receipt* to be the one of the shred recorded in *shred*.

    One shred writes both within moments, on one clock.
    """
    try:
        apart = datetime.fromisoformat(str(receipt.get("erased_at"))) - (
            datetime.fromisoformat(str(shred.get("swept_at")))
        )
    except (ValueError, TypeError):  # unreadable, or one of them has no offset
        return False
    return abs(apart) <= _SAME_SHRED


def _receipt_of_a_moved_home(
    record: dict[str, object], home: Path, owners: dict[str, list[dict[str, object]]]
) -> Optional[dict[str, object]]:
    """The receipt of *record* in the deployment's present home, after the home was moved.

    For a restore into another directory of a set that has no copy. A record names no
    subject, and a capsule name can be used again for another one, so this is read only
    when neither the logged path nor the restored home has a file of that name, at most one
    shred in the logs owns the name, and the receipt lists the record's capsule and was
    written when that shred's record was (:func:`_written_with`). A record that found the
    key already gone shows nothing of a shred itself: the logs must hold the record of the
    shred, with a receipt of the same file name. Its path can differ: a sweep that runs after
    a move logs the receipt where it is then. The caller also asks that the receipt name the key.
    """
    ref = _own_receipt_ref(record)
    if ref is None:
        return None
    logged = Path(ref)
    # Counted by record: a log that was moved aside repeats the records of the restored one.
    shreds = {owner.get("record_id"): owner for owner in owners.get(logged.name, [])}
    if len(shreds) > 1:
        return None
    shred = next(iter(shreds.values()), None)
    if shred is None:
        return None
    receipt = _read_present_receipt(logged, home)
    if receipt is None:
        return None
    capsules = receipt.get("capsule_ids_affected")
    listed = isinstance(capsules, list) and record.get("item_id") in capsules
    return receipt if listed and _written_with(receipt, shred) else None


def _dek_row(dek_db: Path, subject_id: str) -> Optional[tuple[object, object]]:
    """``(dek_hex, created_at)`` of the subject's key, or None when it has none."""
    return next((row[1:] for row in _dek_rows(dek_db, subject_id)), None)


def _fingerprint_of(dek_hex: object) -> Optional[str]:
    """``dek_fingerprint`` of the stored key, or None when it is not a hex key."""
    from novafabric.pii.dek.store import dek_fingerprint  # noqa: PLC0415

    with contextlib.suppress(UnicodeEncodeError):
        return dek_fingerprint(dek_hex) if isinstance(dek_hex, str) else None
    return None


def _carries_fingerprint(receipt: dict[str, object], dek_hex: object) -> bool:
    """Whether *receipt* is of the destruction of the key *dek_hex*, by its fingerprint."""
    fingerprint = _fingerprint_of(dek_hex)
    return fingerprint is not None and fingerprint in named_fingerprints(receipt)


def _was_shredded(
    key: tuple[object, object], record: dict[str, object], receipt: dict[str, object]
) -> Optional[bool]:
    """Whether the shred of *record*, or one before it, destroyed *key*; None: unknown.

    A subject has one key at a time, so every key made before the shred is gone by then.
    The fingerprint alone does not show the opposite: a second shred of the same item
    replaces the receipt of the first.

    The record of a real destruction has a time too. Up to v0.122.0 it was taken after the
    key was gone and the receipt written. A key made between the two times is either from
    a capture in that moment, or was destroyed by a second shred whose receipt is lost
    (the one here is then the first, from the set). Nothing tells which: unknown.
    """
    dek_hex, created_at = key
    if _carries_fingerprint(receipt, dek_hex):
        return True
    created, erased = str(created_at), str(receipt.get("erased_at"))
    if not _not_before(created, erased):
        return True
    times = [erased]
    if record.get("reason") != _ALREADY_SHREDDED and "swept_at" in record:
        times.append(str(record["swept_at"]))
    return None if any(_not_before(shredded, created) for shredded in times) else False


def _try_force_shred(
    dek_db: Path, subject_id: Union[str, bytes], dek_hex: object
) -> tuple[Optional[str], bool, int, int]:
    """Why :func:`_force_shred_dek` failed, or None; what it returned; how many files of
    ``dek-row-backups/`` may still hold the key, after deleting the copies of it; and how many
    hold another key of the subject. Only the key that the evidence names goes: a later one
    of the subject was not erased, and its copy can be the only one."""
    from novafabric.pii.dek.row_copies import find_row_copies  # noqa: PLC0415

    try:
        text_left = _force_shred_dek(dek_db, subject_id)
    except sqlite3.Error as exc:
        return f"could not destroy ({type(exc).__name__})", False, 0, 0
    except SealedCapsuleError as exc:
        return f"could not destroy: {exc}", False, 0, 0
    try:
        others = [key for name, key, _ in _dek_rows(dek_db) if isinstance(name, str)]
    except sqlite3.Error:
        others = []  # more copies are counted as not told apart
    copies = find_row_copies(
        dek_db.parent, subject_id, dek_hex, other_keys=others, only_key=True
    )
    return None, text_left, copies.delete(), copies.other_key


def _force_shred_dek(dek_db: Path, subject_id: Union[str, bytes]) -> bool:
    """Deterministically re-destroy a resurrected DEK (overwrite, then delete).

    This is the replay of an ALREADY-EVIDENCED shred (the decision log says it
    happened), so no retention-window deferral applies — the original erasure
    already cleared it. Mirrors ``DEKStore.erase_subject`` destruction
    semantics: drop older copies of the key (a backup copies free space too), overwrite the
    key bytes, delete the row, and truncate the WAL, which keeps the old bytes in the main
    file while another program has the store open. An id that is not UTF-8 text is given as
    its bytes.

    Returns:
        Whether the text of the key may still be in the file: another program began to read
        the store meanwhile. SQLite clears it when the last program closes the store.
    """
    from novafabric.pii.dek.store import drop_old_key_copies  # noqa: PLC0415

    refuse_database_in_sealed_capsule(dek_db)
    conn = sqlite3.connect(dek_db)
    try:
        drop_old_key_copies(conn)  # sets secure_delete
        with conn:
            conn.execute(
                "UPDATE data_subject_deks SET dek_hex = ? WHERE subject_id = CAST(? AS TEXT)",
                (os.urandom(32).hex(), subject_id),
            )
            conn.execute(
                "DELETE FROM data_subject_deks WHERE subject_id = CAST(? AS TEXT)",
                (subject_id,),
            )
        try:  # best effort, as in erase_subject: the key is deleted either way
            [busy, _, _] = conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        except sqlite3.Error:
            busy = 1
        if busy:
            logger.warning("%s is in use: the bytes of a destroyed key may stay in it", dek_db)
        return bool(busy)
    finally:
        conn.close()
