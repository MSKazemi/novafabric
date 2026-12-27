"""Create an evidence-grade local backup set (ADR-0181 first slice).

``create_backup`` produces a ``.tar.gz`` backup set of a LOCAL (SQLite)
NovaFabric deployment:

- ``registry.db`` — snapshotted via the SQLite **online-backup API**, which is
  safe against a live writer (never a live-file copy, per ADR-0181 D5);
- the capsule directories (``capsules/`` and/or ``runs/`` under the home, plus
  the store named by ``NOVAFABRIC_CAPSULE_DIR`` when it lives elsewhere);
- a **secret-redacted** copy of ``config.yaml`` when present.

NORMATIVE exclusions (ADR-0181 D3 / spec "Contents and exclusions") are
enforced by a deny-filter, not convention: nothing under a ``keys/`` path, no
``*.pem`` / ``*.key`` files, no ``.serve-token`` / ``.server-token``, no env
files. Key material never travels in a backup set.

The manifest is DSSE-signed when a **local** NovaSeal signing profile is
configured; otherwise the set carries an honest ``signature: null`` +
``signing_status: "unsigned"`` (worm-conformance honesty pattern).

Second slice (ADR-0181): ``profile="pg"`` adds a ``pg_dump --format=custom``
member for a server (Postgres) deployment. The DSN is read from ``--dsn`` /
``NOVA_DSN`` / ``NOVAFABRIC_POSTGRES_DSN`` and is NEVER logged, never raised in
an error message, and never stored — the manifest records only the redacted
``host/dbname`` as ``db_target``. Restore of a pg-dump set is NOT implemented
in this slice: use the ``pg_restore`` runbook (``docs/ops/backup-restore.md``
§1.2).
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import shutil
import sqlite3
import subprocess
import tarfile
import tempfile
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Callable, Optional

from novafabric import __version__ as _nova_version
from novafabric._bounded_read import FileTooLargeError, NotRegularFileError, read_regular_text
from novafabric._capsule_dir_mismatch import first_capsule
from novafabric._capsule_fs import CapsuleLinkError
from novafabric._dsn import connect_bounds, libpq_args, redact_dsn
from novafabric._paths import capsule_dir_for_home, looks_like_url
from novafabric._safe_path import fsync_dir
from novafabric._sqlite_util import refuse_database_in_sealed_capsule
from novafabric.backup._archive import ManifestLimitError, check_readable
from novafabric.backup.coverage import (
    CAPSULE_DIR_ARC,
    CAPSULE_DIR_ORIGIN,
    HOME_CAPSULE_TREES,
    CoverageError,
    collect_extended_components,
    copy_tree_files,
    sqlite_snapshot,
)
from novafabric.backup.models import (
    PROFILE_LOCAL_FULL,
    PROFILE_MANIFEST_ONLY,
    PROFILE_PG_DUMP,
    BackupManifest,
    BackupMember,
    CoverageEntry,
    ManifestSignature,
)
from novafabric.capsule._manifest_write import SealedCapsuleError

if TYPE_CHECKING:  # pragma: no cover
    from novafabric.object_capsule_store.worm.base import WormAdapter
from novafabric._safe_path import in_store_tombstones
from novafabric.capture._ulid import new_ulid
from novafabric.capture.secrets import redact_structured_text
from novafabric.storage._postgres import dsn_secrets
from novafabric.trust.novaseal.config import SealConfigError, load_signing_profile
from novafabric.trust.novaseal.envelope import EnvelopeError, create_envelope

#: In-archive name of the manifest (not itself a member — it is the trust root).
MANIFEST_NAME = "manifest.json"

#: In-archive name of the DSSE envelope over the manifest body, when signed.
MANIFEST_DSSE_NAME = "manifest.dsse.json"

_DENY_SUFFIXES = (".pem", ".key")
_DENY_NAMES = frozenset({".serve-token", ".server-token", ".env"})
_DENY_DIR_COMPONENTS = frozenset({"keys"})

_UNSIGNED_DETAIL = (
    "No local NovaSeal signing profile is configured; this manifest carries "
    "per-member SHA-256 integrity digests but is NOT cryptographically signed."
)


#: In-archive name of the Postgres dump member (pg profile).
PG_DUMP_MEMBER = "db.pgdump"

#: Env vars consulted (in order) when ``--dsn`` is not given for the pg profile.
_DSN_ENV_VARS = ("NOVA_DSN", "NOVAFABRIC_POSTGRES_DSN")


class BackupCreateError(Exception):
    """Raised when a backup set cannot be created."""


class BackupLinkError(BackupCreateError, CapsuleLinkError):
    """A directory the backup copies holds a symbolic link; a backup never follows one.

    Following it would store the link's target (anything the backing-up user can
    read) in the set as NovaFabric data. Nothing is written.
    """



def _skip_denied(dirname: str, omitted: list[str]) -> Callable[[str], bool]:
    def skip(rel: str) -> bool:
        path = PurePosixPath(dirname) / rel
        # A capsule being erased must not come back from a backup.
        if in_store_tombstones(rel):
            return True
        if not is_denied(path):
            return False
        omitted.append(str(path))
        return True

    return skip


#: Names the coverage row lists before it only counts.
_NAMED_OMISSIONS = 10


def _omitted_row(omitted: list[str]) -> CoverageEntry:
    """Say which capsule files the deny-filter kept out: a restore will not have them."""
    names = ", ".join(sorted(omitted)[:_NAMED_OMISSIONS])
    more = len(omitted) - _NAMED_OMISSIONS
    return CoverageEntry(
        component="capsule-files-excluded",
        status="excluded",
        detail=(
            f"{len(omitted)} file(s) in the capsule store are NOT in this set, because "
            "their names mark keys or secrets (*.pem, *.key, .env, server token files, "
            "anything under keys/); a restore will not bring them back, so keep your "
            f"own copy: {names}" + (f" and {more} more" if more > 0 else "")
        ),
    )


class PgDumpNotFoundError(BackupCreateError):
    """``pg_dump`` is not on PATH — the pg profile needs the Postgres client tools."""


@dataclass(frozen=True)
class BackupCreateResult:
    """Outcome of :func:`create_backup`."""

    archive_path: Path
    manifest: BackupManifest


def is_denied(rel_path: PurePosixPath | str, *, allow_keys: bool = False) -> bool:
    """True if *rel_path* must never enter a backup set (normative deny-filter).

    With ``allow_keys`` (ADR-0216 D4, ``--include-keys`` sets whose manifest
    says ``includes_keys: true``), ONLY paths under the reserved
    ``external/keyring/`` and ``external/seal-config/`` prefixes are permitted
    to carry key material; every other denial (``.env``, tokens,
    capsule-embedded ``keys/`` dirs) stays unconditional.
    """
    rel = PurePosixPath(rel_path)
    if allow_keys:
        parts = rel.parts
        if len(parts) >= 3 and parts[0] == "external" and parts[1] in (
            "keyring",
            "seal-config",
        ):
            return rel.name in _DENY_NAMES
    if any(part in _DENY_DIR_COMPONENTS for part in rel.parts):
        return True
    name = rel.name
    if name in _DENY_NAMES:
        return True
    return any(name.endswith(suffix) for suffix in _DENY_SUFFIXES)


def _copy_capsules(
    src_dir: Path, dest_dir: Path, arc_dir: str, omitted: list[str]
) -> list[str]:
    """Copy one capsule store into the stage; one that cannot be read fails the backup."""
    try:
        return copy_tree_files(
            src_dir, dest_dir, skip=_skip_denied(arc_dir, omitted), error=BackupLinkError
        )
    except OSError as exc:
        raise BackupCreateError(f"Cannot read the capsule store {src_dir}: {exc}") from exc


def create_backup(
    output_path: Path,
    *,
    home: Path,
    profile: str = "local",
    dsn: Optional[str] = None,
    include_keys: bool = False,
    audit_log_path: Optional[Path] = None,
    keyring_dir: Optional[Path] = None,
    seal_config_path: Optional[Path] = None,
    adapter: Optional["WormAdapter"] = None,
    backend: Optional[str] = None,
    tenants: Optional[list[str]] = None,
    allow_pending_wal: bool = False,
    deep: bool = False,
    wal_db_path: Optional[Path] = None,
    capsule_dir: Optional[Path] = None,
) -> BackupCreateResult:
    """Build a backup set of the deployment under *home*.

    Args:
        output_path: Target ``.tar.gz`` file, or an existing directory in which
            ``nova-backup-<set_id>.tar.gz`` is created.
        home: NovaFabric home directory (``~/.novafabric`` layout).
        profile: ``"local"`` (default, ``local-full`` set) or ``"pg"`` /
            ``"postgres"`` (adds a ``pg_dump --format=custom`` member).
        dsn: Postgres connection string for the pg profile (falls back to
            ``NOVA_DSN`` / ``NOVAFABRIC_POSTGRES_DSN``). Never logged and never
            stored — the manifest carries only the redacted ``host/dbname``.
        include_keys: ADR-0216 D4 — also pack the signing keyring and
            ``novaseal.yaml`` + its key/cert PEMs under ``external/…``. Default
            OFF: key material never travels in a set unless explicitly opted
            in on BOTH create (`--include-keys`) and restore (`--restore-keys`).
        audit_log_path: Hash-chained audit log to include (defaults to the
            deployment's audit log path; injectable for hermetic tests).
        keyring_dir: Signing-keyring directory override (tests).
        seal_config_path: ``novaseal.yaml`` path override (tests); default is
            ``<home>/novaseal.yaml``.
        capsule_dir: The capsule store capture writes to. Default: the capture
            rule, ``NOVAFABRIC_CAPSULE_DIR`` else ``<home>/capsules``
            (:func:`novafabric._paths.capsule_dir_for_home`). A store outside
            ``<home>/capsules`` and ``<home>/runs`` is archived under
            ``external/capsule-dir/`` with origin ``capsule-dir``.

    Raises:
        BackupCreateError: when there is nothing to back up, a store that exists
            cannot be snapshotted or read, the archive cannot be written, or
            (pg profile) the dump fails / no DSN is available.
        PgDumpNotFoundError: pg profile with no ``pg_dump`` binary on PATH.
    """
    if profile in ("pg", "postgres", PROFILE_PG_DUMP):
        manifest_profile = PROFILE_PG_DUMP
    elif profile in ("local", PROFILE_LOCAL_FULL):
        manifest_profile = PROFILE_LOCAL_FULL
    elif profile in ("manifest", PROFILE_MANIFEST_ONLY):
        manifest_profile = PROFILE_MANIFEST_ONLY
    else:
        raise BackupCreateError(
            f"Unknown backup profile {profile!r} — expected 'local', 'pg', "
            "or 'manifest'"
        )

    if looks_like_url(home):
        raise BackupCreateError(
            "home must be a local path, not a URL (not shown: it may hold a password)"
        )
    home = home.expanduser()
    registry_db = home / "registry.db"
    if manifest_profile == PROFILE_LOCAL_FULL and not registry_db.exists():
        raise BackupCreateError(f"No registry.db found under {home} — nothing to back up")

    set_id = new_ulid()
    created_at = datetime.now(timezone.utc).isoformat()

    if output_path.is_dir():
        archive_path = output_path / f"nova-backup-{set_id}.tar.gz"
    else:
        archive_path = output_path

    with tempfile.TemporaryDirectory(prefix="nova-backup-") as tmp:
        stage = Path(tmp)

        members: list[BackupMember] = []
        coverage: list[CoverageEntry] = []
        db_dump_ref: Optional[str] = None
        db_target: Optional[str] = None
        schema_revision: Optional[str] = None

        # --- pg profile: pg_dump custom-format member (DSN never logged) ---
        pg_schema_revision: Optional[str] = None
        pg_table_counts: Optional[dict[str, int]] = None
        pg_client_version: Optional[str] = None
        resolved_dsn: Optional[str] = None
        if manifest_profile == PROFILE_PG_DUMP:
            resolved_dsn = dsn or _dsn_from_env()
            if resolved_dsn is None:
                raise BackupCreateError(
                    "pg profile requires a DSN — pass --dsn or set NOVA_DSN "
                    "(or NOVAFABRIC_POSTGRES_DSN)"
                )
            dump_path = stage / PG_DUMP_MEMBER
            # ADR-0217 D5/D6: dump-time verification anchors, taken in the dump's
            # own snapshot. Best-effort — psycopg may be absent (dump needs only
            # the client tools); restore then reports count verification as
            # honestly skipped.
            pg_schema_revision, pg_table_counts = _dump_with_consistent_counts(
                resolved_dsn, dump_path
            )
            db_target = _redact_dsn(resolved_dsn)
            db_dump_ref = PG_DUMP_MEMBER
            members.append(_member(dump_path, PG_DUMP_MEMBER, kind="db_dump"))
            pg_client_version = _pg_client_version()

        metadata_row = _postgres_metadata_row(resolved_dsn)
        if metadata_row is not None:
            coverage.append(metadata_row)

        # --- registry.db via the SQLite online-backup API (live-writer safe) ---
        # Required for the local profile; included in the pg profile when present.
        if registry_db.exists():
            snapshot = stage / "registry.db"
            _sqlite_snapshot(registry_db, snapshot)
            schema_revision = _read_schema_revision(snapshot)
            members.append(_member(snapshot, "registry.db", kind="registry", role="registry"))
            coverage.append(CoverageEntry(component="registry", status="included"))
            if db_dump_ref is None:
                db_dump_ref = "registry.db"
        else:
            coverage.append(
                CoverageEntry(component="registry", status="absent", detail="no registry.db")
            )

        # --- capsule directories ---
        # Manifest-only sets carry NO capsule blobs (ADR-0181 D2): the WORM
        # bucket is the durability layer, the listing below is the proof.
        capsule_members = 0
        omitted_files: list[str] = []
        capsule_dirs = HOME_CAPSULE_TREES if manifest_profile != PROFILE_MANIFEST_ONLY else ()
        for dirname in capsule_dirs:
            src_dir = home / dirname
            if not src_dir.is_dir():
                continue
            # Never follow a link: rglob + copyfile put the target of a planted
            # capsules/<id>/inputs/x -> ~/.ssh/id_rsa into the set (ADR-0011 Am. 2).
            for rel_in_dir in _copy_capsules(src_dir, stage / dirname, dirname, omitted_files):
                rel = PurePosixPath(dirname) / rel_in_dir
                members.append(_member(stage / rel, str(rel), kind="blob", role="capsules"))
                capsule_members += 1
        capsule_detail: Optional[str] = None
        external_capsules = (
            _external_capsule_dir(home, capsule_dir)
            if manifest_profile != PROFILE_MANIFEST_ONLY
            else None
        )
        if external_capsules is not None:
            # M12: the store capture writes to (NOVAFABRIC_CAPSULE_DIR) lives outside
            # the home — the Docker layout. Archived under external/capsule-dir/ and
            # restored by the same rule on the target (resolve_origin_root).
            for rel_in_dir in _copy_capsules(
                external_capsules, stage / CAPSULE_DIR_ARC, CAPSULE_DIR_ARC, omitted_files
            ):
                rel = PurePosixPath(CAPSULE_DIR_ARC) / rel_in_dir
                members.append(
                    _member(
                        stage / rel, str(rel), kind="blob", role="capsules",
                        origin=CAPSULE_DIR_ORIGIN,
                    )
                )
                capsule_members += 1
            capsule_detail = f"capsule store {external_capsules} (NOVAFABRIC_CAPSULE_DIR)"
        if manifest_profile == PROFILE_MANIFEST_ONLY:
            coverage.append(
                CoverageEntry(
                    component="capsules",
                    status="skipped",
                    detail=(
                        "manifest-only profile: capsule blobs stay in the WORM "
                        "bucket; the signed listing pins every chain head"
                    ),
                )
            )
        else:
            coverage.append(
                CoverageEntry(component="capsules", status="included", detail=capsule_detail)
                if capsule_members
                else CoverageEntry(
                    component="capsules",
                    status="absent",
                    detail=capsule_detail or "no capsule directories",
                )
            )
            if omitted_files:
                coverage.append(_omitted_row(omitted_files))
            missing = _missing_capsule_store(home, capsule_dir)
            if missing is not None:
                coverage.append(
                    CoverageEntry(
                        component="capsule-store-missing",
                        status="skipped",
                        detail=(
                            f"the configured capsule store {missing} is not a directory "
                            "here, so nothing from it is in this set; check that it is "
                            "mounted and create the set again"
                        ),
                    )
                )
            stores = [home / name for name in HOME_CAPSULE_TREES]
            if external_capsules is not None:
                stores.append(external_capsules)
            stranded = _only_copies_left_out(stores)
            if stranded is not None:
                coverage.append(stranded)
            omitted = _unarchived_sibling_store(home, external_capsules)
            if omitted is not None:
                coverage.append(
                    CoverageEntry(
                        component="capsules-beside-home",
                        status="skipped",
                        detail=(
                            f"{omitted} holds capsules that are NOT in this set; set "
                            f"NOVAFABRIC_CAPSULE_DIR={omitted} and create the set again"
                        ),
                    )
                )

        # --- redacted config ---
        redacted_config: Optional[str] = None
        config_src = home / "config.yaml"
        if config_src.is_file():
            redacted_config = "config.redacted.yaml"
            redacted_path = stage / redacted_config
            try:
                config_text = read_regular_text(config_src)
            except (NotRegularFileError, FileTooLargeError) as exc:
                raise BackupCreateError(f"Cannot read a component to back up: {exc}") from exc
            redacted_path.write_text(
                redact_structured_text(config_src.name, config_text),
                encoding="utf-8",
            )
            members.append(
                _member(redacted_path, redacted_config, kind="config", role="config")
            )
            coverage.append(
                CoverageEntry(
                    component="config",
                    status="included",
                    detail=(
                        f"secret-redacted copy as {redacted_config}; "
                        "config.yaml itself is not restored"
                    ),
                )
            )
        else:
            coverage.append(
                CoverageEntry(component="config", status="absent", detail="no config.yaml")
            )

        # --- ADR-0216 D1: every remaining persistent local store --------------
        # The manifest-only profile targets the object store, not local
        # stores — recorded as one honest skip row, not silence.
        if manifest_profile == PROFILE_MANIFEST_ONLY:
            coverage.append(
                CoverageEntry(
                    component="local-stores",
                    status="skipped",
                    detail=(
                        "manifest-only profile covers the object store; use the "
                        "local profile for local state stores"
                    ),
                )
            )
        else:
            try:
                extended = collect_extended_components(
                    home,
                    stage,
                    _member,
                    audit_log_path=audit_log_path,
                    include_keys=include_keys,
                    keyring_dir=keyring_dir,
                    seal_config_path=seal_config_path,
                )
            except CapsuleLinkError as exc:  # spool/ or seal/ratchet/ holds a link
                raise BackupLinkError(str(exc), links=exc.links) from exc
            except CoverageError as exc:
                # A store that exists but cannot be snapshotted (corrupt or
                # locked SQLite) is a failed backup: report it as one, so the
                # CLI exits 1 and raises the backup-failed alert, not a traceback.
                raise BackupCreateError(str(exc)) from exc
            except OSError as exc:
                # An unreadable audit log, dashboard-audit log or key file.
                raise BackupCreateError(
                    f"Cannot read a component to back up: {exc}"
                ) from exc
            for collected in extended:
                members.extend(collected.members)
                coverage.append(collected.coverage)

        # --- ADR-0216 D6: manifest-only object-store listing -------------------
        object_store_manifest_ref: Optional[str] = None
        object_store_backend: Optional[str] = None
        object_store_fingerprint: Optional[str] = None
        if manifest_profile == PROFILE_MANIFEST_ONLY:
            listing_member, listing_coverage, listing_meta = _collect_object_store(
                stage,
                adapter=adapter,
                backend=backend,
                tenants=tenants,
                allow_pending_wal=allow_pending_wal,
                deep=deep,
                wal_db_path=wal_db_path,
            )
            members.append(listing_member)
            coverage.append(listing_coverage)
            if include_keys:
                coverage.append(
                    CoverageEntry(
                        component="keys",
                        status="excluded",
                        detail=(
                            "--include-keys has no effect with the manifest profile: no "
                            "key material is in this set; take a local set for keys"
                        ),
                    )
                )
            object_store_manifest_ref, object_store_backend, object_store_fingerprint = (
                listing_meta
            )

        if not members:
            raise BackupCreateError(f"Nothing to back up under {home}")

        manifest = BackupManifest(
            set_id=set_id,
            created_at=created_at,
            profile=manifest_profile,
            nova_version=_nova_version,
            schema_revision=schema_revision,
            members=members,
            db_dump=db_dump_ref,
            object_store_manifest=object_store_manifest_ref,
            object_store_backend=object_store_backend,
            object_store_fingerprint=object_store_fingerprint,
            redacted_config=redacted_config,
            db_target=db_target,
            coverage=coverage,
            includes_keys=include_keys and any(m.kind == "key_material" for m in members),
            pg_schema_revision=pg_schema_revision,
            pg_table_counts=pg_table_counts,
            pg_client_version=pg_client_version,
        )
        manifest, dsse_bytes = _sign_manifest(manifest)

        manifest_path = stage / MANIFEST_NAME
        manifest_path.write_text(
            json.dumps(manifest.model_dump(mode="json"), indent=2, sort_keys=True),
            encoding="utf-8",
        )
        dsse_path: Optional[Path] = None
        if dsse_bytes is not None:
            dsse_path = stage / MANIFEST_DSSE_NAME
            dsse_path.write_bytes(dsse_bytes)

        _write_archive(
            archive_path,
            manifest_path,
            dsse_path,
            members,
            stage,
            allow_keys=manifest.includes_keys,
        )

    return BackupCreateResult(archive_path=archive_path, manifest=manifest)


# ---------------------------------------------------------------------------
# Internals
# ---------------------------------------------------------------------------

def _postgres_metadata_row(dumped_dsn: Optional[str]) -> Optional[CoverageEntry]:
    """Name the metadata store's Postgres database unless this set is a dump of it.

    The dump takes ``--dsn``, ``NOVA_DSN`` or ``NOVAFABRIC_POSTGRES_DSN``; the server keeps
    its runs index where ``NOVAFABRIC_METADATA_DSN`` says. Two different spellings may
    still be one database, so the row says when it is in the set rather than guess.
    """
    dsn = os.environ.get("NOVAFABRIC_METADATA_DSN", "")
    if os.environ.get("NOVAFABRIC_METADATA_BACKEND", "").lower() != "postgres" or not dsn:
        return None
    if dsn == dumped_dsn:
        return None
    where = f"the metadata store is in Postgres ({_redact_dsn(dsn)})"
    if dumped_dsn is None:
        detail = f"{where}: NOT in this set, so back that database up yourself"
    else:
        detail = (
            f"{where} and this set dumps {_redact_dsn(dumped_dsn)}: unless they are the "
            "same database, the metadata store is NOT in this set, so back it up yourself"
        )
    return CoverageEntry(component="metadata-postgres", status="skipped", detail=detail)


def _only_copies_left_out(stores: list[Path]) -> Optional[CoverageEntry]:
    """A coverage row naming the failed deletes whose capsule this set does not carry.

    A delete whose rollback also failed leaves ``*.inconsistent`` in the store's
    tombstone area, which is never archived: an erasure must not come back from a
    backup. It may be the only copy, so the set says that it is missing.
    """
    from novafabric.server.capsule_delete import inconsistent_store_tombstones

    found = [str(path) for store in stores for path in inconsistent_store_tombstones(store)]
    if not found:
        return None
    return CoverageEntry(
        component="capsules-failed-delete",
        status="skipped",
        detail=(
            f"NOT in this set: {len(found)} capsule(s) left by a failed delete, each "
            f"possibly the only copy: {', '.join(found[:5])}. Restore or remove them, "
            "then create the set again"
        ),
    )


def _unarchived_sibling_store(home: Path, external: Optional[Path]) -> Optional[Path]:
    """``<home>/../capsules`` when it holds capsules that this set does not carry.

    The single-host unit and the container images keep the store beside the home. A
    shell without their ``NOVAFABRIC_CAPSULE_DIR`` resolves ``<home>/capsules``, and the
    set would otherwise leave the evidence out without saying so. Report only: what is
    archived never changes on a guess. The default ``~/.novafabric`` is not checked, so
    a laptop backup never looks at ``~/capsules``.
    """
    # user-global: the comparison is with the default home itself, not the resolved one.
    if home.resolve() == (Path.home() / ".novafabric").resolve():
        return None
    sibling = home.parent / "capsules"
    archived = [home / name for name in HOME_CAPSULE_TREES] + ([external] if external else [])
    if sibling.resolve() in {path.resolve() for path in archived}:
        return None
    return sibling if first_capsule(sibling) is not None else None


def _external_capsule_dir(home: Path, capsule_dir: Optional[Path]) -> Optional[Path]:
    """The capsule store to archive as ``capsule-dir``, or None when the home covers it.

    ``None`` when the resolved store is ``<home>/capsules`` or ``<home>/runs`` (already
    archived as home members, the 0.1.x layout) or does not exist.
    """
    resolved = (capsule_dir or capsule_dir_for_home(home)).expanduser()
    if not resolved.is_dir():
        return None
    target = resolved.resolve()
    if any(target == (home / name).resolve() for name in HOME_CAPSULE_TREES):
        return None
    return resolved


def _missing_capsule_store(home: Path, capsule_dir: Optional[Path]) -> Optional[Path]:
    """A capsule store somebody configured that is not there (an unmounted volume).

    The home's own ``capsules/`` or ``runs/`` not existing yet is an empty
    deployment, not a missing store.
    """
    resolved = (capsule_dir or capsule_dir_for_home(home)).expanduser()
    if resolved.is_dir():
        return None
    if resolved.resolve() in {(home / name).resolve() for name in HOME_CAPSULE_TREES}:
        return None
    return resolved


def _sqlite_snapshot(src_db: Path, dst_db: Path) -> None:
    """Consistent SQLite snapshot via the online-backup API (ADR-0181 D5)."""
    try:
        sqlite_snapshot(src_db, dst_db)
    except CoverageError as exc:
        raise BackupCreateError(str(exc)) from exc


def _dsn_from_env() -> Optional[str]:
    for var in _DSN_ENV_VARS:
        value = os.environ.get(var)
        if value:
            return value
    return None


#: Kept under its old name for the restore module.
_redact_dsn = redact_dsn


def _without_dsn(text: str, dsn: str) -> str:
    """*text* of a client tool or server without *dsn* or any spelling of its password."""
    hidden = dsn_secrets(dsn)
    if hidden is None:
        return (
            "details not shown: the DSN is malformed and they can quote it; percent-encode "
            "special characters in its password, and separate key=value pairs with spaces"
        )
    text = text.replace(dsn, "<dsn redacted>")
    for secret in hidden:
        text = text.replace(secret, "***")
    return text


def _database_error_text(exc: BaseException, dsn: str) -> str:
    """The text of a database error that may be shown.

    A DSN libpq cannot parse is a ``ProgrammingError`` without an SQLSTATE, and its text
    quotes the part of the DSN it stopped at, which can be the password.
    """
    if type(exc).__name__ == "ProgrammingError" and getattr(exc, "sqlstate", None) is None:
        return (
            "the DSN could not be parsed; the error is not shown because it quotes the "
            "DSN, which may contain the password"
        )
    return _without_dsn(str(exc), dsn)


def _run_pg_dump(dsn: str, dump_path: Path, *, snapshot: Optional[str] = None) -> None:
    """Run ``pg_dump --format=custom`` into *dump_path*. The DSN is never logged.

    With *snapshot* (an exported snapshot id) the dump reads exactly that
    snapshot; the exporting transaction must stay open while it runs.

    Raises:
        PgDumpNotFoundError: no ``pg_dump`` binary on PATH.
        BackupCreateError: non-zero exit (stderr is scrubbed of the DSN).
    """
    pg_dump = shutil.which("pg_dump")
    if pg_dump is None:
        raise PgDumpNotFoundError(
            "pg_dump not found on PATH — the pg backup profile needs the Postgres "
            "client tools (Debian/Ubuntu: `apt install postgresql-client`; "
            "macOS: `brew install libpq`)"
        )
    # The password goes in the child's environment, never its argv, which any
    # local user can read for the whole dump (review storage-backup-09).
    try:
        dbname, pg_env = libpq_args(dsn)
    except ValueError as exc:
        raise BackupCreateError(f"the database DSN cannot be parsed: {exc}") from None
    if bounds := connect_bounds(dsn):
        pg_env = {**pg_env, "PGCONNECT_TIMEOUT": str(bounds["connect_timeout"])}
    proc = subprocess.run(  # noqa: S603 — fixed binary, no shell
        [
            pg_dump, "--format=custom", "--file", str(dump_path), "--dbname", dbname,
            *([f"--snapshot={snapshot}"] if snapshot else []),
        ],
        capture_output=True,
        text=True,
        env={**os.environ, **pg_env},
    )
    if proc.returncode != 0:
        # Scrub the DSN from anything we surface: it may carry credentials.
        detail = _without_dsn(proc.stderr or "no stderr", dsn).strip()
        raise BackupCreateError(
            f"pg_dump failed with exit code {proc.returncode}: {detail}"
        )
    if not dump_path.is_file() or dump_path.stat().st_size == 0:
        raise BackupCreateError("pg_dump reported success but produced no dump file")


#: Core metadata-store tables whose dump-time row counts anchor restore
#: verification (ADR-0217 D5). Matches metadata_store.postgres._TENANT_TABLES.
PG_COUNT_TABLES = ("runs", "capsules", "signatures", "retention_policies")

#: Where the dump-time MetadataStore revision is read, first accepted value
#: wins: the track's own version table, then ``alembic_version``. In the second
#: table only a MetadataStore revision (``v001``…) counts: a database no build with
#: the per-track version table has migrated keeps its MetadataStore stamp there,
#: but in a database shared with the registry track that table holds the registry
#: stamp (``p0003``), which must never be recorded as the MetadataStore revision.
_PG_REVISION_SQL = (
    "SELECT version_num FROM alembic_version_metadata",
    "SELECT version_num FROM alembic_version",
)
_LEGACY_METADATA_REVISION = re.compile(r"v\d+")


def _accepted_revision(source_index: int, value: object) -> Optional[str]:
    """The revision read from ``_PG_REVISION_SQL[source_index]``, or None to keep looking."""
    if not value:
        return None
    revision = str(value)
    if source_index > 0 and not _LEGACY_METADATA_REVISION.fullmatch(revision):
        return None
    return revision


def _collect_object_store(
    stage: Path,
    *,
    adapter: Optional["WormAdapter"],
    backend: Optional[str],
    tenants: Optional[list[str]],
    allow_pending_wal: bool,
    deep: bool,
    wal_db_path: Optional[Path],
) -> tuple[BackupMember, CoverageEntry, tuple[str, str, str]]:
    """Build the manifest-only listing member (ADR-0216 D6).

    Returns (member, coverage row, (arc name, backend tag, fingerprint hash)).
    Refuses while the local WAL has pending un-chained uploads — those
    capsules are invisible to the chain and would be silently lost.
    """
    from novafabric.backup.object_store_manifest import (
        OBJECT_STORE_MANIFEST_NAME,
        BackendFingerprint,
        ObjectStoreListingError,
        WalState,
        collect_object_store_listing,
    )

    resolved_backend = backend or os.environ.get("NOVA_OCS_BACKEND")
    resolved_adapter = adapter
    if resolved_adapter is None:
        if not resolved_backend:
            raise BackupCreateError(
                "manifest profile requires an object-store backend — pass "
                "--backend (or set NOVA_OCS_BACKEND)"
            )
        from novafabric.object_capsule_store._failure import store_failure_text
        from novafabric.object_capsule_store.backend_router import make_adapter

        try:
            resolved_adapter = make_adapter(backend=resolved_backend)
        except Exception as exc:  # noqa: BLE001 — surface a legible create error
            raise BackupCreateError(
                f"Cannot initialise object-store backend {resolved_backend!r}: "
                f"{store_failure_text(exc)}"
            ) from exc
    backend_tag = resolved_backend or (
        type(resolved_adapter).__name__.replace("WormAdapter", "").lower() or "unknown"
    )
    if backend_tag == "inmemory":
        backend_tag = "local"

    wal_state = WalState()
    if wal_db_path is not None:
        if not Path(wal_db_path).is_file():
            # A named WAL that is not there is a typo, not "no pending uploads".
            raise BackupCreateError(f"there is no local WAL at {wal_db_path} (--wal-db)")
        from novafabric.object_capsule_store.local_wal import LocalWal

        try:
            # LocalWal would fall back to an empty in-memory queue: "nothing pending".
            refuse_database_in_sealed_capsule(wal_db_path)
        except SealedCapsuleError as exc:
            raise BackupCreateError(str(exc)) from exc
        wal = LocalWal(wal_db_path)
        pending, poisoned = wal.pending_count(), wal.poisoned_count()
        wal_state = WalState(present=True, pending=pending, poisoned=poisoned)
        if pending and not allow_pending_wal:
            raise BackupCreateError(
                f"Local WAL at {wal_db_path} has {pending} pending un-chained "
                "upload(s) — a manifest-only set taken now would silently omit "
                "them. Drain the WAL first, or pass --allow-pending-wal to "
                "record the gap as evidence and proceed."
            )
        if poisoned and not allow_pending_wal:
            # Review storage-backup-07: dead-lettered rows will never be chained,
            # so their capsules are in no manifest-only set at all.
            raise BackupCreateError(
                f"Local WAL at {wal_db_path} has {poisoned} dead-lettered upload(s) "
                "that will never be chained — a manifest-only set cannot cover them. "
                "No nova command requeues them: repair the cause, then call "
                "requeue_dead_lettered() and drain_wal() on your ObjectCapsuleStore "
                "in Python, or pass --allow-pending-wal to record the gap and proceed."
            )

    fingerprint = BackendFingerprint(
        backend_tag=backend_tag,
        encryption_enabled=os.environ.get("NOVA_OBJECT_STORE_ENCRYPTION") == "1",
    )
    try:
        listing = collect_object_store_listing(
            resolved_adapter,
            fingerprint,
            tenants=tenants,
            deep=deep,
            wal_state=wal_state,
        )
    except ObjectStoreListingError as exc:
        raise BackupCreateError(f"Cannot list the object store: {exc}") from exc
    listing_path = stage / OBJECT_STORE_MANIFEST_NAME
    listing_path.write_text(
        json.dumps(listing.model_dump(mode="json"), indent=2, sort_keys=True),
        encoding="utf-8",
    )
    member = _member(
        listing_path,
        OBJECT_STORE_MANIFEST_NAME,
        kind="object_manifest",
        role="object-store",
    )
    detail = (
        f"{listing.totals['runs']} run chain(s) across "
        f"{listing.totals['tenants']} tenant(s) pinned "
        f"({listing.totals['commits']} commit(s))"
    )
    if tenants:
        listed = {entry.tenant for entry in listing.tenants if entry.runs}
        unmatched = sorted(set(tenants) - listed)
        if unmatched:
            detail += f"; WARNING: no run chain found for tenant(s) {', '.join(unmatched)}"
    if wal_state.pending:
        detail += f"; WARNING: {wal_state.pending} WAL upload(s) not yet chained"
    if wal_state.poisoned:
        detail += f"; WARNING: {wal_state.poisoned} dead-lettered WAL upload(s) never chained"
    coverage_row = CoverageEntry(component="object-store", status="included", detail=detail)
    return member, coverage_row, (
        OBJECT_STORE_MANIFEST_NAME,
        backend_tag,
        listing.backend_fingerprint.fingerprint_sha256,
    )


def _dump_with_consistent_counts(
    dsn: str, dump_path: Path
) -> tuple[Optional[str], Optional[dict[str, int]]]:
    """``pg_dump`` *dsn* into *dump_path*; return the revision and counts it holds.

    The counts used to be taken on a new connection after the dump, so on a busy
    server they described a later database than the dump and restoring a correct
    dump reported a mismatch (review storage-backup-08). Now one ``REPEATABLE
    READ`` transaction exports its snapshot, counts inside it (each query under
    a savepoint, so a missing table cannot end the transaction), and stays open
    while ``pg_dump --snapshot`` reads the same snapshot.

    Without psycopg, or when the snapshot cannot be exported, it falls back to
    dump-then-count (the earlier behaviour). Dump failures raise as
    :func:`_run_pg_dump` does; count failures never fail the backup.
    """
    try:
        import psycopg
    except ImportError:
        _run_pg_dump(dsn, dump_path)
        return None, None
    try:
        conn = psycopg.connect(dsn, **connect_bounds(dsn))
    except psycopg.Error:
        _run_pg_dump(dsn, dump_path)
        return None, None
    with conn:
        try:
            conn.isolation_level = psycopg.IsolationLevel.REPEATABLE_READ
            row = conn.execute("SELECT pg_export_snapshot()").fetchone()
            snapshot = str(row[0]) if row else None
        except psycopg.Error:
            snapshot = None
        if snapshot is None:
            conn.rollback()
            _run_pg_dump(dsn, dump_path)
            return _pg_verification_fields(dsn)
        revision: Optional[str] = None
        for index, revision_sql in enumerate(_PG_REVISION_SQL):
            try:
                with conn.transaction():
                    row = conn.execute(revision_sql).fetchone()
            except psycopg.Error:
                continue  # table may not exist on older deployments
            revision = _accepted_revision(index, row[0] if row else None)
            if revision is not None:
                break
        counts: dict[str, int] = {}
        for table in PG_COUNT_TABLES:
            try:
                with conn.transaction():
                    row = conn.execute(f"SELECT count(*) FROM {table}").fetchone()  # noqa: S608
                    counts[table] = int(row[0]) if row else 0
            except psycopg.Error:
                continue
        _run_pg_dump(dsn, dump_path, snapshot=snapshot)
        conn.commit()
    return revision, counts or None


def _pg_verification_fields(
    dsn: str,
) -> tuple[Optional[str], Optional[dict[str, int]]]:
    """Dump-time alembic revision + per-table counts, or (None, None).

    Best-effort by design: psycopg is an optional extra and the dump itself
    needs only the client tools. Failures never fail the backup — restore
    reports the skipped verification honestly instead.
    """
    try:
        import psycopg
    except ImportError:
        return None, None
    try:
        with psycopg.connect(dsn) as conn:
            revision: Optional[str] = None
            for index, revision_sql in enumerate(_PG_REVISION_SQL):
                try:
                    row = conn.execute(revision_sql).fetchone()
                except psycopg.Error:
                    conn.rollback()  # table may not exist on older deployments
                    continue
                revision = _accepted_revision(index, row[0] if row else None)
                if revision is not None:
                    break
            counts: dict[str, int] = {}
            for table in PG_COUNT_TABLES:
                try:
                    row = conn.execute(f"SELECT count(*) FROM {table}").fetchone()  # noqa: S608
                    counts[table] = int(row[0]) if row else 0
                except psycopg.Error:
                    conn.rollback()
            return revision, counts or None
    except psycopg.Error:
        return None, None


def _pg_client_version() -> Optional[str]:
    """``pg_dump --version`` output for version-skew diagnostics (ADR-0217 D6)."""
    pg_dump = shutil.which("pg_dump")
    if pg_dump is None:
        return None
    proc = subprocess.run(  # noqa: S603 — fixed binary, no shell
        [pg_dump, "--version"], capture_output=True, text=True
    )
    return proc.stdout.strip() or None if proc.returncode == 0 else None


def _read_schema_revision(snapshot_db: Path) -> Optional[str]:
    """Registry schema revision from the snapshot, or None when uninitialised."""
    conn = sqlite3.connect(snapshot_db)
    try:
        row = conn.execute("SELECT MAX(version) FROM schema_version").fetchone()
        return str(row[0]) if row and row[0] is not None else None
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def _member(
    file_path: Path,
    arc_path: str,
    *,
    kind: str,
    role: Optional[str] = None,
    origin: str = "home",
    sensitive: bool = False,
) -> BackupMember:
    digest = hashlib.sha256()
    with open(file_path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            digest.update(chunk)
    return BackupMember(
        path=arc_path,
        sha256=digest.hexdigest(),
        size_bytes=file_path.stat().st_size,
        kind=kind,  # type: ignore[arg-type]
        role=role,
        origin=origin,  # type: ignore[arg-type]
        sensitive=sensitive,
    )


def _sign_manifest(manifest: BackupManifest) -> tuple[BackupManifest, Optional[bytes]]:
    """Sign the manifest body if a local NovaSeal profile is configured.

    Two truthful outcomes (worm-conformance honesty pattern): a genuine DSSE
    envelope + ``signing_status: "signed"``, or ``signature: null`` +
    ``signing_status: "unsigned"`` with the reason in ``signing_detail``.
    Never a bare hash presented as a signature.
    """
    try:
        profile = load_signing_profile()
    except SealConfigError as exc:
        return _unsigned(manifest, f"NovaSeal config error: {exc}"), None

    if profile is None:
        return _unsigned(manifest, _UNSIGNED_DETAIL), None
    if profile.profile != "local" or profile.key_path is None or profile.cert_path is None:
        return _unsigned(
            manifest,
            f"NovaSeal profile {profile.profile!r} is configured, but backup-set "
            "signing supports the local profile only in this slice.",
        ), None

    payload = manifest.signable_bytes()
    try:
        dsse_bytes = create_envelope(payload, profile.key_path, profile.cert_path)
    except EnvelopeError as exc:
        return _unsigned(manifest, f"NovaSeal signing failed: {exc}"), None

    envelope = json.loads(dsse_bytes)
    sig_entry = envelope["signatures"][0]
    signed = manifest.model_copy(
        update={
            "signing_status": "signed",
            "signing_detail": None,
            "signature": ManifestSignature(
                key_id=sig_entry["keyid"],
                algorithm="ecdsa-p256-sha256",
                sig=sig_entry["sig"],
            ),
        }
    )
    return signed, dsse_bytes


def _unsigned(manifest: BackupManifest, detail: str) -> BackupManifest:
    return manifest.model_copy(
        update={"signing_status": "unsigned", "signing_detail": detail, "signature": None}
    )


def _refuse_unreadable_set(
    written: Path, manifest_path: Path, members: list[BackupMember], stage: Path
) -> None:
    """Never put a set in place that ``verify`` and ``restore`` would refuse."""
    manifests = [(MANIFEST_NAME, manifest_path)] + [
        (m.path, stage / m.path) for m in members if m.kind == "object_manifest"
    ]
    try:
        for name, path in manifests:
            check_readable(path.read_bytes(), written.stat().st_size, name)
    except ManifestLimitError as exc:
        # The names are the only part of a manifest that a user can change.
        longest = max((m.path for m in members), key=lambda p: len(json.dumps(p)), default="")
        raise BackupCreateError(
            f"No set was written: {exc}. This happens with very many files with long "
            "names and little content. Shorten or move such files and create the set "
            f"again; the longest name begins {longest[:120]!r}."
        ) from None


def _write_archive(
    archive_path: Path,
    manifest_path: Path,
    dsse_path: Optional[Path],
    members: list[BackupMember],
    stage: Path,
    *,
    allow_keys: bool = False,
) -> None:
    """Write the set to *archive_path* atomically: whole, or not at all.

    The archive is built in a hidden ``.<name>.<random>.partial`` file beside the
    target, fsynced, then renamed over it. A failure part-way (a denied member, a
    full disk, a crash) used to leave a truncated ``nova-backup-*.tar.gz`` whose
    manifest, written first, still read as a complete set, and truncated any
    earlier set already at that path. Now the temporary file is removed, the
    target is never touched, and the inventory glob never matches the temporary
    name. Mode is ``0600`` whatever the umask: a set carries erasure receipts
    that name data subjects, and by default the PII key store.
    """
    from novafabric.capsule._manifest_write import check_export_target  # noqa: PLC0415

    check_export_target(archive_path)
    archive_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = archive_path.with_name(
        f".{archive_path.name}.{secrets.token_hex(8)}.partial"
    )
    created = False
    try:
        fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        created = True
        with os.fdopen(fd, "wb") as raw:
            with tarfile.open(fileobj=raw, mode="w:gz") as tar:
                tar.add(manifest_path, arcname=MANIFEST_NAME)
                if dsse_path is not None:
                    tar.add(dsse_path, arcname=MANIFEST_DSSE_NAME)
                for member in members:
                    # Defense in depth: the deny-filter already ran at collection
                    # time; refuse to archive a denied path no matter how it got in.
                    # ``allow_keys`` tracks the manifest's includes_keys (ADR-0216
                    # D4): only opted-in external key members may pass.
                    if is_denied(member.path, allow_keys=allow_keys):
                        raise BackupCreateError(
                            f"Refusing to archive excluded path {member.path!r} "
                            "(key material / secrets must never enter a backup set)"
                        )
                    tar.add(stage / member.path, arcname=member.path)
            raw.flush()
            os.fsync(raw.fileno())
        _refuse_unreadable_set(tmp_path, manifest_path, members, stage)
        os.replace(tmp_path, archive_path)
        created = False
        fsync_dir(archive_path.parent)
    except OSError as exc:
        raise BackupCreateError(f"Cannot write backup archive {archive_path}: {exc}") from exc
    finally:
        if created:
            tmp_path.unlink(missing_ok=True)
