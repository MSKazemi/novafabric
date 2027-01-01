"""Declarative backup coverage table (ADR-0216 D1/D2).

Single source of truth for WHAT a ``local-full`` set contains beyond the
original four components, shared by create (collection), restore (origin
mapping), and the CLI (coverage display). Every component always yields a
:class:`~novafabric.backup.models.CoverageEntry` — ``included``, ``absent``,
``skipped`` (with the reason), or ``excluded`` — so what a backup does NOT
contain is part of the signed manifest, never silent.

Origin roots: ``home`` members map 1:1 under the NovaFabric home (0.1.x
behaviour, unchanged); ``audit`` / ``keyring`` / ``seal-config`` members are
archived under ``external/<origin>/`` and restored to their real roots via
:func:`resolve_origin_root`.
"""

from __future__ import annotations

import os
import shutil
import sqlite3
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Callable, Optional

from novafabric import _capsule_fs
from novafabric._bounded_read import read_regular_text
from novafabric._capsule_fs import CapsuleLinkError, open_capsule_file
from novafabric._paths import (
    capsule_dir_for_home,
    looks_like_url,
    nova_home,
    seal_data_dir,
    seal_fallback_data_dirs,
)
from novafabric._sqlite_util import refuse_database_in_sealed_capsule
from novafabric.audit import AuditLog, resolve_audit_log_path
from novafabric.backup.models import BackupMember, CoverageEntry, MemberOrigin
from novafabric.capsule._manifest_write import SealedCapsuleError
from novafabric.retention.holds import (
    DELETE_LOCK_FILENAMES,
    NO_WORKING_DIRECTORY_REASON,
    capsule_base_holds_roots,
    legacy_cli_holds_root,
    location_problem,
)


def default_audit_log_path() -> Path:
    """Deployment audit-log path — the one resolver every audit reader shares.

    ``NOVAFABRIC_AUDIT_LOG_PATH`` > ``$XDG_DATA_HOME/novafabric/audit.jsonl`` >
    ``~/.local/share/novafabric/audit.jsonl``
    (:func:`novafabric.audit.resolve_audit_log_path`), so backup/restore
    archives exactly the log every writer appends to.
    """
    return resolve_audit_log_path()

#: The capsule trees of a NovaFabric home. Backup, restore and every search for the
#: holds beside a store take them from here, so no tree is handled by only some.
HOME_CAPSULE_TREES: tuple[str, ...] = ("capsules", "runs")


def capsule_stores(home: Path, capsule_dir: Optional[Path] = None) -> list[Path]:
    """Every capsule store of a deployment rooted at *home*.

    The home's own trees, the store capture writes to, and *capsule_dir* when the
    caller was given one. As written: a store that is a link is not resolved.
    """
    stores = [home / name for name in HOME_CAPSULE_TREES]
    stores.append(capsule_dir_for_home(home))
    if capsule_dir is not None:
        stores.append(capsule_dir)
    return list(dict.fromkeys(stores))


#: Arc-path prefix for members that do not live under the home.
EXTERNAL_PREFIX = "external"

#: SQLite state stores under the home, snapshotted via the online-backup API.
#: name -> (filename, sensitive)
SQLITE_STATE_DBS: tuple[tuple[str, str, bool], ...] = (
    ("incidents", "incidents.db", False),
    ("metadata", "metadata.db", False),
    ("dek", "dek.db", True),
    ("tsa-nonces", "tsa_nonces.db", False),
    ("erasure-queue", "erasure.db", True),  # rows name data subjects
)

#: Plain-copy components under the home. name -> (relative path, is_dir)
COPY_COMPONENTS: tuple[tuple[str, str, bool], ...] = (
    ("dashboard-audit", "dashboard-audit.jsonl", False),
    ("spool", "spool", True),
    ("scores", "scores", True),  # scores of sealed capsules (eval.score_store)
    ("erasure-receipts", "evidence/erasure", True),  # shred replay reads these
    ("import-receipts", "import-receipts", True),
)

#: Legal holds, WORM locks and retention policies (``_paths.legal_holds_root``).
REGISTRIES_DIR = "registries"
#: Coverage row of the legal holds in pre-unification places, which no set takes along.
LEGACY_HOLDS = "legacy-holds"
#: Coverage row of the earlier seal logs (``previous_merkle_dbs``) a set leaves out.
PREVIOUS_LOGS = "seal-previous-logs"
_SQLITE_SIDECARS = (".db-wal", ".db-shm", ".db-journal")

#: Components whose plain-copy members name data subjects (restored 0600).
_SENSITIVE_COPIES = frozenset({"erasure-receipts"})

ERASURE_QUEUE_DB = "erasure.db"

#: Records of erasures and imports: a restore adds the missing ones and never
#: overwrites a live one, so it cannot roll one back.
RECORD_PATHS: tuple[str, ...] = ("evidence/erasure", "import-receipts", ERASURE_QUEUE_DB)

#: Capture's override of ``<home>/novaseal.yaml``.
SEAL_CONFIG_ENV = "NOVAFABRIC_SEAL_CONFIG"

#: Never in a set, and every set says so. name -> what the operator does instead
NOT_INCLUDED: tuple[tuple[str, str], ...] = (
    (
        "tokens",
        "tokens.jsonl, .serve-token and .server-token are credentials and are not "
        "in the set; issue new ones after a restore",
    ),
    (
        "other-config",
        "url_registry.yaml, promote-signers.yaml and evidence-trusted-keys.pem are "
        "not in the set; keep your own copy",
    ),
)

#: Data stores under the home that no set carries. Caches and derived indexes are
#: not listed. Named only when they hold a file (``_report_unarchived_stores``).
UNARCHIVED_STORES: tuple[str, ...] = (
    "compliance",
    "dashboards",
    "evidence",
    "exports",
    "jobs.db",
    "legal_hold",
    "object_store",
    "otlp-logs",
    "otlp-requests",
    "policy",
    "promote",
    "replays",
    "sessions",
)

#: Variables that move a store out of the home, and where the set looks for it. Their
#: target is never archived, so it is named (``_report_moved_stores``).
MOVED_STORES: tuple[tuple[str, str], ...] = (
    ("NOVAFABRIC_DASHBOARD_AUDIT_FILE", "dashboard-audit.jsonl"),
    ("NOVAFABRIC_DB_PATH", "registry.db"),
    ("NOVAFABRIC_EVIDENCE_DIR", "evidence"),
    ("NOVAFABRIC_INCIDENTS_DB_PATH", "incidents.db"),
    ("NOVAFABRIC_JOBS_DB", "jobs.db"),
    ("NOVAFABRIC_METADATA_DB_PATH", "metadata.db"),
    ("NOVAFABRIC_RATCHET_DIR", "seal/ratchet"),
    ("NOVAFABRIC_SESSION_DIR", "sessions"),
    ("NOVAFABRIC_SPOOL_DIR", "spool"),
)

RATCHET_REL = PurePosixPath("seal/ratchet")
DASHBOARD_DUCKDB = "dashboard.duckdb"
MERKLE_DB = "novaseal-merkle.db"
AUDIT_ARC = f"{EXTERNAL_PREFIX}/audit/audit.jsonl"

#: Origin of a capsule store that lives outside the home (``NOVAFABRIC_CAPSULE_DIR``).
CAPSULE_DIR_ORIGIN: MemberOrigin = "capsule-dir"
CAPSULE_DIR_ARC = f"{EXTERNAL_PREFIX}/{CAPSULE_DIR_ORIGIN}"

#: Every component name a local-full coverage list reports on, in order.
ALL_COMPONENTS: tuple[str, ...] = (
    "registry",
    "capsules",
    "config",
    *(name for name, _, _ in SQLITE_STATE_DBS),
    "seal-merkle",
    "registries",
    "ratchet",
    "dashboard",
    *(name for name, _, _ in COPY_COMPONENTS),
    "audit-log",
    "keys",
    *(name for name, _ in NOT_INCLUDED),
    LEGACY_HOLDS,
)


class CoverageError(Exception):
    """Raised when a component that exists cannot be snapshotted safely."""


_COPY_OPERATION = "a backup"


def copy_tree_files(
    src_dir: Path,
    dest_dir: Path,
    *,
    skip: Callable[[str], bool] | None = None,
    error: type[CapsuleLinkError] = CapsuleLinkError,
) -> list[str]:
    """Copy every regular file under *src_dir* into *dest_dir*; return the copied paths.

    Goes through :mod:`novafabric._capsule_fs`, so it never follows a link: any
    symlink under *src_dir*, including one planted mid-copy, raises *error*.
    ``rglob`` + ``shutil.copyfile`` used to store a link's target in the set.
    *src_dir* itself may be reached through a link. Special files (FIFOs,
    sockets) are skipped, as ``is_file`` skipped them. *skip* drops paths, given
    relative to *src_dir*, before they are opened.
    """
    listing = _capsule_fs.list_capsule(src_dir, operation=_COPY_OPERATION, error=error)
    copied: list[str] = []
    for rel in listing.files:
        if skip is not None and skip(rel):
            continue
        dst = dest_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        with open_capsule_file(
            listing.root, rel, operation=_COPY_OPERATION, error=error
        ) as fsrc, open(dst, "xb") as fdst:
            shutil.copyfileobj(fsrc, fdst)
        copied.append(rel)
    return copied


@dataclass(frozen=True)
class CollectedComponent:
    """Result of collecting one component into the staging directory."""

    members: list[BackupMember]
    coverage: CoverageEntry


def resolve_origin_root(
    origin: MemberOrigin,
    home: Path,
    *,
    audit_log_path: Optional[Path] = None,
    keyring_dir: Optional[Path] = None,
    seal_config_dir: Optional[Path] = None,
    capsule_dir: Optional[Path] = None,
) -> Path:
    """Filesystem root a member origin maps to (create and restore share this)."""
    if origin == "home":
        return home
    if origin == CAPSULE_DIR_ORIGIN:
        # The capture rule, evaluated on the target: NOVAFABRIC_CAPSULE_DIR, else
        # <home>/capsules (M12) — a set taken in the Docker layout restores into
        # that layout's capsule store, and into the home on a plain local host.
        return capsule_dir if capsule_dir is not None else capsule_dir_for_home(home)
    if origin == "audit":
        return (audit_log_path or default_audit_log_path()).parent
    if origin == "keyring":
        if keyring_dir is not None:
            return keyring_dir
        from novafabric.trust.keyring import keyring_dir as _keyring_dir

        return _keyring_dir()
    if origin == "seal-config":
        # novaseal.yaml + its PEMs restore next to the home by default; the
        # operator may need to re-point key_path/cert_path if they lived
        # elsewhere (stated in the restore step detail, never silent).
        return seal_config_dir if seal_config_dir is not None else home
    raise CoverageError(f"Unknown member origin {origin!r}")


def _seal_config_source(home: Path) -> tuple[Path, Optional[str]]:
    """The ``novaseal.yaml`` of this deployment, and why it cannot be used, if so.

    Capture's rule (``load_signing_profile``): ``NOVAFABRIC_SEAL_CONFIG`` wins over
    ``<home>/novaseal.yaml``. Reading only the home's left the configuration, its
    keys and the log it names out of the set, reported as absent.
    """
    env = os.environ.get(SEAL_CONFIG_ENV, "").strip()
    if not env:
        return home / "novaseal.yaml", None
    path = Path(env)
    if path.is_file():
        return path, None
    return path, f"{SEAL_CONFIG_ENV} names {path}, which is not a file here"


def strip_external_prefix(arc_path: str) -> str:
    """``external/<origin>/rest`` -> ``rest`` (home paths pass through)."""
    parts = PurePosixPath(arc_path).parts
    if len(parts) >= 3 and parts[0] == EXTERNAL_PREFIX:
        return str(PurePosixPath(*parts[2:]))
    return arc_path


def sqlite_snapshot(src_db: Path, dst_db: Path) -> None:
    """Consistent SQLite snapshot via the online-backup API (ADR-0181 D5)."""
    try:
        refuse_database_in_sealed_capsule(src_db)
        refuse_database_in_sealed_capsule(dst_db)
    except SealedCapsuleError as exc:
        raise CoverageError(str(exc)) from exc
    src = sqlite3.connect(src_db)
    try:
        dst = sqlite3.connect(dst_db)
        try:
            src.backup(dst)
        finally:
            dst.close()
    except sqlite3.Error as exc:
        raise CoverageError(f"SQLite online backup of {src_db} failed: {exc}") from exc
    finally:
        src.close()


def duckdb_snapshot(src_db: Path, dst_db: Path) -> Optional[str]:
    """Consistent DuckDB snapshot via ``COPY FROM DATABASE`` (ADR-0216 D1).

    A DuckDB file is not SQLite and a raw copy of a live-writer file is torn,
    so the snapshot goes through DuckDB itself. Returns None on success, or
    the skip reason when the store is locked by a live writer / the duckdb
    module is unavailable (the store is a derived, rebuildable topology
    cache — skipping loses no evidence).
    """
    try:
        import duckdb
    except ImportError:
        return "duckdb module not installed — derived topology cache skipped"
    try:
        conn = duckdb.connect(":memory:")
        try:
            conn.execute(f"ATTACH '{src_db}' AS src (READ_ONLY)")
            conn.execute(f"ATTACH '{dst_db}' AS dst")
            conn.execute("COPY FROM DATABASE src TO dst")
        finally:
            conn.close()
    except Exception as exc:  # noqa: BLE001 — any failure means "skip, honestly"
        dst_db.unlink(missing_ok=True)
        return f"dashboard.duckdb not snapshottable ({exc}) — derived cache, rebuilt by nova serve"
    return None


def collect_extended_components(
    home: Path,
    stage: Path,
    member_fn: Callable[..., BackupMember],
    *,
    audit_log_path: Optional[Path] = None,
    include_keys: bool = False,
    keyring_dir: Optional[Path] = None,
    seal_config_path: Optional[Path] = None,
) -> list[CollectedComponent]:
    """Collect every ADR-0216 component into *stage*, with coverage rows.

    ``member_fn`` is ``create._member`` (hash + size), injected to avoid an
    import cycle. Returns one :class:`CollectedComponent` per component in
    table order; callers append the members and coverage rows to the manifest.
    """
    out: list[CollectedComponent] = []

    # --- SQLite state stores -------------------------------------------------
    for name, filename, sensitive in SQLITE_STATE_DBS:
        src = home / filename
        if not src.is_file():
            out.append(_absent(name))
            continue
        dst = stage / filename
        sqlite_snapshot(src, dst)
        out.append(
            CollectedComponent(
                members=[
                    member_fn(
                        dst, filename, kind="state_db", role=name, sensitive=sensitive
                    )
                ],
                coverage=CoverageEntry(component=name, status="included", detail=None),
            )
        )

    # --- NovaSeal Merkle transparency log ------------------------------------
    out.append(_collect_merkle(home, stage, member_fn))

    # --- Legal holds, WORM locks, retention policies --------------------------
    out.append(_collect_registries(home, stage, member_fn))

    # --- Ratchet state (forward-secure — sensitive) ---------------------------
    out.append(_collect_ratchet(home, stage, member_fn))

    # --- Dashboard DuckDB (derived cache; DuckDB-native snapshot) -------------
    out.append(_collect_dashboard(home, stage, member_fn))

    # --- Plain-copy components ------------------------------------------------
    for name, rel, is_dir in COPY_COMPONENTS:
        src = home / rel
        if is_dir:
            if not src.is_dir():
                out.append(_absent(name))
                continue
            members = []
            for copied in copy_tree_files(src, stage / rel):
                arc = PurePosixPath(rel) / copied
                members.append(
                    member_fn(
                        stage / arc, str(arc), kind="log", role=name,
                        sensitive=name in _SENSITIVE_COPIES,
                    )
                )
            if not members:
                out.append(_absent(name))
                continue
            out.append(
                CollectedComponent(
                    members=members,
                    coverage=CoverageEntry(component=name, status="included"),
                )
            )
        else:
            # is_file() follows a link; a link (dangling or not) is still opened
            # below, so it is refused rather than reported absent.
            if not src.is_file() and not src.is_symlink():
                out.append(_absent(name))
                continue
            dst = stage / rel
            dst.parent.mkdir(parents=True, exist_ok=True)
            # Through _capsule_fs, like the directory components: a link is
            # refused (CapsuleLinkError) and a FIFO or device is never opened.
            with open_capsule_file(
                home, rel, operation=_COPY_OPERATION
            ) as fsrc, open(dst, "xb") as fdst:
                shutil.copyfileobj(fsrc, fdst)
            out.append(
                CollectedComponent(
                    members=[member_fn(dst, rel, kind="log", role=name)],
                    coverage=CoverageEntry(component=name, status="included"),
                )
            )

    # --- Hash-chained audit log (outside the home) ----------------------------
    log_path = audit_log_path or default_audit_log_path()
    if log_path.is_file():
        dst = stage / AUDIT_ARC
        dst.parent.mkdir(parents=True, exist_ok=True)
        # Under the writers' lock: a half-written last line would not chain-verify.
        AuditLog(log_path).copy_to(dst)
        out.append(
            CollectedComponent(
                members=[
                    member_fn(dst, AUDIT_ARC, kind="log", role="audit-log", origin="audit")
                ],
                coverage=CoverageEntry(component="audit-log", status="included"),
            )
        )
    else:
        out.append(_absent("audit-log"))

    # --- Key material (ADR-0216 D4: dual opt-in, never by default) ------------
    out.append(
        _collect_keys(
            home,
            stage,
            member_fn,
            include_keys=include_keys,
            keyring_dir=keyring_dir,
            seal_config_path=seal_config_path,
        )
    )

    out.extend(
        CollectedComponent(
            members=[],
            coverage=CoverageEntry(component=name, status="excluded", detail=detail),
        )
        for name, detail in NOT_INCLUDED
    )
    out.append(_report_legacy_holds(home))
    out.extend(_report_previous_logs(home))
    out.extend(_report_unarchived_stores(home))
    out.extend(_report_dek_row_backups(home))
    out.extend(_report_moved_stores(home))

    return out


# ---------------------------------------------------------------------------
# Per-component internals
# ---------------------------------------------------------------------------

def _absent(name: str) -> CollectedComponent:
    return CollectedComponent(
        members=[],
        coverage=CoverageEntry(component=name, status="absent", detail="store not present"),
    )


def _collect_merkle(
    home: Path, stage: Path, member_fn: Callable[..., BackupMember]
) -> CollectedComponent:
    """Snapshot the seal transparency log when it is local SQLite.

    A Postgres-backed Merkle log (Scale-S4) is server-side state: it is in a set only
    as part of a pg dump of the same database, which cannot be told here. The row says
    so, and never records the DSN anywhere.
    """
    name = "seal-merkle"
    src = home / MERKLE_DB
    config, config_missing = _seal_config_source(home)
    detail: Optional[str] = None
    if src.is_file():
        detail = _other_log_note(src, config)
    else:
        # Deliberately NEVER fall back to resolve_merkle_db_uri()'s
        # Path.home() default: *home* is the layout root being backed up, and
        # reaching outside it would slurp an unrelated deployment's log.
        # Only an EXPLICIT location is honored: the env override or the
        # deployment's novaseal.yaml.
        config_uri, config_error = _merkle_uri_from_config(config)
        config_error = config_error or config_missing
        uri = os.environ.get("NOVAFABRIC_SEAL_DB_PATH") or config_uri
        if uri is None:
            if config_error is not None:
                # An unreadable config does not show the log is absent: it may
                # name a log outside the home. Say so in the signed coverage row.
                return CollectedComponent(
                    members=[],
                    coverage=CoverageEntry(
                        component=name,
                        status="skipped",
                        detail=(
                            f"{config_error}: the seal transparency log's location "
                            "is unknown, so it is not in this set"
                        ),
                    ),
                )
            return _absent(name)
        from novafabric.trust.novaseal.log_location import (  # noqa: PLC0415
            MerkleLocationError,
            is_plain_path,
            normalize_location,
        )

        # The value itself never goes into a detail: it may hold a password.
        unusable = CollectedComponent(
            members=[],
            coverage=CoverageEntry(
                component=name,
                status="skipped",
                detail=(
                    "the configured seal transparency log location is not a file "
                    "path here or a supported Postgres DSN, so it is NOT in this "
                    "set (the value is not shown: it may hold a password)"
                ),
            ),
        )
        try:
            location = normalize_location(uri)
        except MerkleLocationError:
            return unusable
        if isinstance(location, str):
            return CollectedComponent(
                members=[],
                coverage=CoverageEntry(
                    component=name,
                    status="skipped",
                    detail=(
                        "seal transparency log is in Postgres: it is NOT in this set "
                        "unless the pg profile dumped that same database, so back it "
                        "up yourself"
                    ),
                ),
            )
        src = location
        if not src.is_file():
            return _absent(name) if is_plain_path(str(src)) else unusable
    dst = stage / MERKLE_DB
    sqlite_snapshot(src, dst)
    return CollectedComponent(
        members=[member_fn(dst, MERKLE_DB, kind="state_db", role=name)],
        coverage=CoverageEntry(component=name, status="included", detail=detail),
    )


def _other_log_note(packed: Path, config: Path) -> Optional[str]:
    """Say so when capture is configured to seal into a log other than *packed*."""
    uri = os.environ.get("NOVAFABRIC_SEAL_DB_PATH") or _merkle_uri_from_config(config)[0]
    if uri is None:
        return None
    from novafabric.trust.novaseal.log_location import (  # noqa: PLC0415
        MerkleLocationError,
        is_plain_path,
        normalize_location,
    )

    unshown = "at a location not shown here (it may hold a password)"
    try:
        # Stripped and judged as capture does it.
        configured = normalize_location(uri)
    except MerkleLocationError:
        where = unshown
    else:
        if isinstance(configured, str):
            where = "a Postgres log"  # never record the DSN
        elif configured.resolve() == packed.resolve():
            return None
        else:
            where = str(configured) if is_plain_path(str(configured)) else unshown
    return (
        f"this is {packed}; the log capture is configured to write, {where}, "
        "is NOT in this set, so back it up yourself"
    )


def _report_previous_logs(home: Path) -> list[CollectedComponent]:
    """Name the earlier seal logs of ``previous_merkle_dbs``; none if there is none.

    Capsules sealed into them are checked against them, and no set takes them along.
    """
    config, _ = _seal_config_source(home)
    if not config.is_file():
        return []
    try:
        from novafabric import _bounded_yaml  # noqa: PLC0415

        raw = _bounded_yaml.safe_load(read_regular_text(config, encoding="utf-8"))
        listed = raw.get("previous_merkle_dbs") if isinstance(raw, dict) else None
        if listed is not None and not isinstance(listed, list):
            raise ValueError("not a list")
    except Exception as exc:  # noqa: BLE001 — malformed config never breaks a backup
        return [
            _skipped(
                PREVIOUS_LOGS,
                f"{config.name} cannot be read ({type(exc).__name__}): earlier seal logs it "
                "may list are not in this set, so back them up yourself",
            )
        ]
    from novafabric.trust.novaseal.log_location import (  # noqa: PLC0415
        MerkleLocationError,
        is_plain_path,
        normalize_location,
    )

    packed = home / MERKLE_DB
    unshown = "a log at a location not shown here (it may hold a password)"
    left: list[str] = []
    for value in listed or []:
        try:
            location = normalize_location(str(value))
        except MerkleLocationError:
            left.append(unshown)
            continue
        if isinstance(location, str):
            left.append("a Postgres log")  # never record the DSN
        elif not (packed.is_file() and location.resolve() == packed.resolve()):
            left.append(str(location) if is_plain_path(str(location)) else unshown)
    if not left:
        return []
    return [
        _skipped(
            PREVIOUS_LOGS,
            "NOT in this set: the earlier seal log(s) that previous_merkle_dbs lists "
            f"({', '.join(left)}). Capsules sealed into them cannot be checked against their "
            "log without them, so back them up yourself",
        )
    ]


def _skipped(name: str, detail: str) -> CollectedComponent:
    return CollectedComponent(
        members=[], coverage=CoverageEntry(component=name, status="skipped", detail=detail)
    )


def _collect_registries(
    home: Path, stage: Path, member_fn: Callable[..., BackupMember]
) -> CollectedComponent:
    """``<home>/registries``: ledgers copied, ``*.db`` snapshotted (WAL included)."""
    name = REGISTRIES_DIR
    src_dir = home / REGISTRIES_DIR
    if not src_dir.is_dir():
        return _absent(name)
    dest_dir = stage / REGISTRIES_DIR
    copied = copy_tree_files(
        src_dir,
        dest_dir,
        # The delete locks are empty and belong to the running processes.
        skip=lambda rel: rel.endswith((".db", *_SQLITE_SIDECARS)) or rel in DELETE_LOCK_FILENAMES,
    )
    listing = _capsule_fs.list_capsule(src_dir, operation=_COPY_OPERATION, error=CapsuleLinkError)
    databases = [rel for rel in listing.files if rel.endswith(".db")]
    for rel in databases:
        (dest_dir / rel).parent.mkdir(parents=True, exist_ok=True)
        sqlite_snapshot(src_dir / rel, dest_dir / rel)
    members = [
        member_fn(
            dest_dir / rel,
            f"{REGISTRIES_DIR}/{rel}",
            kind="state_db" if rel in databases else "log",
            role=name,
        )
        for rel in sorted([*copied, *databases])
    ]
    if not members:
        return _absent(name)
    return CollectedComponent(
        members=members,
        coverage=CoverageEntry(component=name, status="included"),
    )


def _holds_more_than_locks(root: Path) -> bool:
    """True when *root* is a directory with more than the lock files of deletes in it."""
    if not root.is_dir():
        return False
    try:
        return any(name not in DELETE_LOCK_FILENAMES for name in os.listdir(root))
    except OSError:  # it cannot be listed, so it cannot be called empty
        return True


def _report_legacy_holds(home: Path) -> CollectedComponent:
    """Name hold ledgers in pre-unification places: read as holds, never archived.

    One is relative to the working directory, so a restore has nowhere to put it.

    Raises:
        CoverageError: the working directory is gone, so nobody can say whether
            holds lie there. The hold readers refuse then too.
    """
    name = LEGACY_HOLDS
    canonical = (home / REGISTRIES_DIR).resolve()
    found: list[str] = []
    unreachable: list[str] = []
    for root in (
        legacy_cli_holds_root(),
        *(r for store in capsule_stores(home) for r in capsule_base_holds_roots(store)),
    ):
        problem = location_problem(root)
        if problem is not None:
            path, reason = problem
            if reason == NO_WORKING_DIRECTORY_REASON:
                raise CoverageError(f"legal holds at {path} {reason}")
            unreachable.append(f"{path} {reason}")
        elif _holds_more_than_locks(root) and root.resolve() != canonical:
            found.append(str(root))
    notes = []
    if found:
        notes.append(
            f"legacy hold ledgers under {', '.join(dict.fromkeys(found))} are NOT "
            f"in this set; move them to {home / REGISTRIES_DIR} and create the set again"
        )
    if unreachable:
        notes.append(
            "legal holds could not be looked for, so any there are NOT in this set: "
            + "; ".join(dict.fromkeys(unreachable))
        )
    if not notes:
        return _absent(name)
    return CollectedComponent(
        members=[],
        coverage=CoverageEntry(component=name, status="skipped", detail="; ".join(notes)),
    )


def _report_unarchived_stores(home: Path) -> list[CollectedComponent]:
    """One row naming the home data a restore will not bring back; none if there is none."""
    found = [name for name in UNARCHIVED_STORES if _holds_unarchived_file(home, name)]
    if not found:
        return []
    return [
        CollectedComponent(
            members=[],
            coverage=CoverageEntry(
                component="home-stores-not-backed-up",
                status="excluded",
                detail=(
                    f"NOT in this set, under {home}: {', '.join(found)}; a restore will "
                    "not bring them back, so back them up yourself"
                ),
            ),
        )
    ]


def _report_dek_row_backups(home: Path) -> list[CollectedComponent]:
    """Say that the copies of key rows are left out on purpose; none if there is none.

    They hold keys that were repaired or removed (ADR-0417), so a set must not carry them on.
    """
    if not _is_or_holds_file(home / "dek-row-backups"):
        return []
    detail = (
        f"NOT in this set, on purpose: {home / 'dek-row-backups'} holds keys of rows that were "
        "repaired or removed; delete those copies when you no longer need them"
    )
    return [
        CollectedComponent(
            members=[],
            coverage=CoverageEntry(component="dek-row-backups", status="excluded", detail=detail),
        )
    ]


def _report_moved_stores(home: Path) -> list[CollectedComponent]:
    """One row naming the stores this deployment keeps outside the home; none if none.

    A set reads each store at its place in the home. A variable that moves it left it out
    with a row that said ``absent``, or with no row at all (signed Evidence Bundles).
    """
    found: list[str] = []
    for variable, rel in MOVED_STORES:
        value = os.environ.get(variable, "").strip()
        if not value or looks_like_url(value):
            continue
        path = Path(value).expanduser()
        if path.resolve() != (home / rel).resolve() and _is_or_holds_file(path):
            found.append(f"{path} ({variable})")
    # The promote store is outside the default home unless NOVAFABRIC_HOME is set.
    if home.resolve() == nova_home().resolve():
        base = seal_data_dir()
        for root in (base, *seal_fallback_data_dirs(base)):
            path = root / "promote"
            if path.resolve() != (home / "promote").resolve() and _is_or_holds_file(path):
                found.append(f"{path} (signed promotion bundles)")
    if not found:
        return []
    return [
        CollectedComponent(
            members=[],
            coverage=CoverageEntry(
                component="stores-outside-home-not-backed-up",
                status="excluded",
                detail=(
                    f"NOT in this set: {', '.join(found)}; a restore will not bring them "
                    "back, so back them up yourself"
                ),
            ),
        )
    ]


def _holds_unarchived_file(home: Path, name: str) -> bool:
    """Whether ``<home>/<name>`` is or holds a file that no other component archives."""
    return _is_or_holds_file(home / name, archived=home / "evidence" / "erasure")


def _is_or_holds_file(path: Path, *, archived: Optional[Path] = None) -> bool:
    """Whether *path* is or holds a file outside *archived*."""
    if not path.is_dir():
        return path.exists()
    unreadable: list[OSError] = []
    for dirpath, dirnames, filenames in os.walk(path, onerror=unreadable.append):
        if archived is not None and Path(dirpath) == archived.parent:
            # receipts are the erasure-receipts component
            dirnames[:] = [name for name in dirnames if name != archived.name]
        if filenames:
            return True
    return bool(unreadable)  # cannot tell it is empty, so say it is there


def _collect_ratchet(
    home: Path, stage: Path, member_fn: Callable[..., BackupMember]
) -> CollectedComponent:
    name = "ratchet"
    src_dir = home / Path(*RATCHET_REL.parts)
    if not src_dir.is_dir():
        return _absent(name)
    members: list[BackupMember] = []
    for copied in copy_tree_files(src_dir, stage / Path(*RATCHET_REL.parts)):
        arc = RATCHET_REL / copied
        # Per-node state files hold the current chain key (secret); the
        # epoch-registry holds public keys only.
        sensitive = arc.name != "epoch-registry.jsonl"
        members.append(
            member_fn(stage / arc, str(arc), kind="state_db", role=name, sensitive=sensitive)
        )
    if not members:
        return _absent(name)
    return CollectedComponent(
        members=members,
        coverage=CoverageEntry(component=name, status="included"),
    )


def _collect_dashboard(
    home: Path, stage: Path, member_fn: Callable[..., BackupMember]
) -> CollectedComponent:
    name = "dashboard"
    src = home / DASHBOARD_DUCKDB
    if not src.is_file():
        return _absent(name)
    dst = stage / DASHBOARD_DUCKDB
    skip_reason = duckdb_snapshot(src, dst)
    if skip_reason is not None:
        return CollectedComponent(
            members=[],
            coverage=CoverageEntry(component=name, status="skipped", detail=skip_reason),
        )
    return CollectedComponent(
        members=[member_fn(dst, DASHBOARD_DUCKDB, kind="state_db", role=name)],
        coverage=CoverageEntry(component=name, status="included"),
    )


def _collect_keys(
    home: Path,
    stage: Path,
    member_fn: Callable[..., BackupMember],
    *,
    include_keys: bool,
    keyring_dir: Optional[Path],
    seal_config_path: Optional[Path],
) -> CollectedComponent:
    name = "keys"
    if not include_keys:
        return CollectedComponent(
            members=[],
            coverage=CoverageEntry(
                component=name,
                status="excluded",
                detail=(
                    "key material excluded by default (ADR-0181 D3 / ADR-0216 D4); "
                    "pass --include-keys for a full-DR set"
                ),
            ),
        )

    members: list[BackupMember] = []

    resolved_keyring = resolve_origin_root("keyring", home, keyring_dir=keyring_dir)
    if resolved_keyring.is_dir():
        # The .identity record beside a key says which name the key was made for.
        wanted = [*resolved_keyring.glob("*.pem"), *resolved_keyring.glob("*.identity")]
        for f in sorted(wanted):
            arc = f"{EXTERNAL_PREFIX}/keyring/{f.name}"
            dst = stage / arc
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(f, dst)
            members.append(
                member_fn(
                    dst, arc, kind="key_material", role=name,
                    origin="keyring", sensitive=True,
                )
            )

    config_missing: Optional[str] = None
    if seal_config_path is not None:
        config_src = seal_config_path
    else:
        config_src, config_missing = _seal_config_source(home)
    problems = [config_missing] if config_missing else []
    renamed: list[str] = []
    packed: set[Path] = set()
    if config_src.is_file():
        files, unreadable = _seal_config_files(config_src)
        problems.extend(unreadable)
        for stored_name, src_file in files.items():
            packed.add(src_file.resolve())
            if stored_name != src_file.name:
                renamed.append(f"{src_file} is stored as {stored_name}")
            arc = f"{EXTERNAL_PREFIX}/seal-config/{stored_name}"
            dst = stage / arc
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src_file, dst)
            members.append(
                member_fn(
                    dst, arc, kind="key_material", role=name,
                    origin="seal-config", sensitive=True,
                )
            )

    notes = [f"NOT in this set: {problem}" for problem in problems]
    keys_left = sorted(
        path.name
        for path in (home / "keys").rglob("*")
        if path.is_file() and path.resolve() not in packed
    )
    if keys_left:
        notes.append(
            f"NOT in this set: {len(keys_left)} file(s) under {home / 'keys'} that "
            f"novaseal.yaml does not name ({', '.join(keys_left[:5])}); keep your own copy"
        )
    if not members:
        found = "--include-keys given but no keyring or novaseal.yaml found"
        return CollectedComponent(
            members=[],
            coverage=CoverageEntry(
                component=name,
                status="skipped" if problems else "absent",
                detail="; ".join([found, *notes]),
            ),
        )
    found = f"{len(members)} key member(s) — set requires key-custody care"
    return CollectedComponent(
        members=members,
        coverage=CoverageEntry(
            component=name,
            # A named key that could not be packed must not read as a complete set.
            status="skipped" if problems else "included",
            detail="; ".join([found, *renamed, *notes]),
        ),
    )


def _merkle_uri_from_config(config_path: Path) -> tuple[Optional[str], Optional[str]]:
    """``(merkle_db, error)`` from the home's novaseal.yaml.

    ``(None, None)`` when there is no config or it names no ``merkle_db``;
    ``(None, reason)`` when the config exists but cannot be read or parsed. A
    malformed config never breaks a backup, but it is not evidence that there is
    no Merkle log either, so the caller reports it instead of "absent". The
    reason names the exception type only: a YAML error quotes the file's text.
    """
    if not config_path.is_file():
        return None, None
    try:

        from novafabric import _bounded_yaml  # noqa: PLC0415

        raw = _bounded_yaml.safe_load(read_regular_text(config_path, encoding="utf-8"))
    except Exception as exc:  # noqa: BLE001 — malformed config never breaks a backup
        return None, f"{config_path.name} cannot be read ({type(exc).__name__})"
    if raw is not None and not isinstance(raw, dict):
        return None, f"{config_path.name} is not a YAML mapping"
    if isinstance(raw, dict) and raw.get("merkle_db"):
        return str(raw["merkle_db"]), None
    return None, None


def _seal_config_files(config_path: Path) -> tuple[dict[str, Path], list[str]]:
    """novaseal.yaml plus the key/cert files it names, keyed by the name each is stored as.

    A key and a certificate often share a file name in two directories
    (``ssl/private/x.pem``, ``ssl/certs/x.pem``); stored under one name, the second
    replaced the first and the set failed its own verification. The second return
    value says which named files are not there to pack.
    """
    files = {config_path.name: config_path}
    problems: list[str] = []
    try:

        from novafabric import _bounded_yaml  # noqa: PLC0415

        raw = _bounded_yaml.safe_load(read_regular_text(config_path))
    except Exception:  # noqa: BLE001 — a malformed yaml still gets backed up itself
        return files, [
            f"{config_path.name} cannot be read, so the key and certificate it names are unknown"
        ]
    if isinstance(raw, dict):
        for field in ("key_path", "cert_path"):
            value = raw.get(field)
            if not value:
                continue
            candidate = Path(str(value)).expanduser()
            if not candidate.is_file():
                problems.append(f"{field} {candidate} is not a file here")
                continue
            if any(candidate.resolve() == path.resolve() for path in files.values()):
                continue
            stored = candidate.name
            attempt = 1
            while stored in files:
                stored = f"{field}-{candidate.name}" if attempt == 1 else (
                    f"{field}-{attempt}-{candidate.name}"
                )
                attempt += 1
            files[stored] = candidate
    return files, problems
