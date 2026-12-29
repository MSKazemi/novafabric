"""Governed capsule deletion core (ADR-0206 P1, experimental).

One shared helper for the ``/v0`` delete surface — single
``DELETE /v0/capsules/{run_id}`` and ``POST /v0/capsules/bulk-delete`` both
run this pipeline per item, so their semantics cannot drift (serve's
``DELETE /api/runs/{run_id}`` converges here in P2):

1. path-safety check on ``run_id`` (never a traversal component);
2. existence check against the capsule directory (source of truth);
3. **legal holds always win** — any unreleased hold in any registry's
   ``holds.jsonl`` refuses with ``legal_hold_active``; there is no force
   override (parity with serve and ``retention/sweep.py`` D4). Honest limit:
   holds are registry-global today, so one active hold blocks all deletion. A
   retention binding with ``legal_hold: true`` refuses the capsules it matches;
   (checks 3-6 and the retention window are :func:`check_deletable`);
4. WORM refusal — an unexpired ``LocalWormAdapter`` lock on the directory name or
   on the manifest's ``run_id`` refuses with ``worm_hold``, and so does any unexpired
   lock when the manifest does not say which run it has, or names a run other than
   the directory; a configured ``worm.db``
   that cannot be read refuses every item with ``worm_state_unavailable`` (fail
   closed, no override; :mod:`novafabric.retention.worm_state`);
5. retention-policy refusal — a ``retention-policy.yaml`` in any registry that
   sets ``deletion_mode: prohibited`` refuses with ``deletion_prohibited``; one
   that cannot be read or validated refuses with ``retention_policy_unavailable``
   (fail closed, no override). Registry-global, like holds. The retention
   *window* (``retention_days``) is checked after step 6, against the age from
   the manifest's ``created_at``: every delete applies the longest window of any
   registry (``retention_window_active``; an unreadable age counts as 0; ``nova
   capsule delete`` uses the smaller of that age and ``--age-days``).
   ``nova retention apply -r <r>`` takes its bindings from its own registry and,
   for a purge, applies every registry's window too;
6. sealed-capsule refusal — a NovaSeal-sealed capsule (any ``.seal`` entry:
   a directory, or — fail closed — a file, a symlink or an unstattable entry)
   refuses with ``sealed_capsule`` unless ``NOVAFABRIC_ALLOW_SEALED_DELETE=1``
   (the same default as ``metadata_store.run_delete``);
7. removal of ``capsule_dir/<run_id>`` plus **both** derived indexes: the
   registry runs-cache / content-search rows (ADR-0204) and, when a
   ``store`` + ``tenant_id`` are given, the MetadataStore rows via
   ``MetadataStore.delete_run`` (ADR-0206 P2). Ordering and recovery are
   defined on :func:`execute_delete`.

Audit entries are appended by the route layer (deletion is evidence,
ADR-0134) — this module only decides and executes.
"""

from __future__ import annotations

import asyncio
import contextvars
import errno
import json
import logging
import os
import secrets
import shutil
import sqlite3
import time
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import TYPE_CHECKING, Any, TypeVar
from uuid import UUID

from novafabric._capsule_fs import (
    CapsuleRootChangedError,
    capsule_roots_held,
    check_capsule_root_pins,
)
from novafabric._safe_path import (
    STORE_STATE_DIRNAME,
    STORE_TOMBSTONE_PARTS,
    fsync_dir,
    is_safe_path_segment,
)
from novafabric.capsule._manifest_write import UNSEALED_SEAL_PREFIX
from novafabric.eval.score_store import keys_removed_with, remove_stored_scores
from novafabric.server import capsule_index

try:
    import fcntl
except ImportError:  # Windows: a running delete cannot be told apart, so nothing is restored
    fcntl = None  # type: ignore[assignment]

if TYPE_CHECKING:
    from novafabric.audit import AuditLog
    from novafabric.metadata_store.interface import MetadataStore
    from novafabric.retention.derived import RunIdDirs
    from novafabric.retention.holds import HoldLocations
    from novafabric.retention.worm_state import WormHold
    from novafabric.storage._retention import RetentionPolicy

logger = logging.getLogger(__name__)

_T = TypeVar("_T")

#: Subdirectory a NovaSeal seal lives in (``capsule/_manifest_write.SEAL_DIR_NAME``).
SEAL_DIR_NAME = ".seal"

#: What a look at a path says when nothing usable is there.
_NOT_THERE = frozenset({errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.ENAMETOOLONG})

#: Explicit policy opt-out: ``1`` lets a sealed capsule be deleted (default: refuse).
ALLOW_SEALED_ENV = "NOVAFABRIC_ALLOW_SEALED_DELETE"

#: Sibling of the capsule dir (``<capsule_dir>/../.deleting``) holding capsules
#: that are mid-delete. Outside ``capsule_dir`` so no scanner mistakes a
#: tombstone for a live capsule. A capsule dir that is its own mount cannot use
#: the sibling (a rename does not cross mounts, and the parent may be read-only):
#: its capsules then go to ``<capsule_dir>/.novafabric/deleting``, under the
#: reserved name, two levels too deep for a ``*/capsule.yaml`` scan, and removed
#: again once empty.
TOMBSTONE_DIRNAME = ".deleting"

#: What says "not from here": try the tombstone directory inside the store.
_OTHER_PLACE_ERRNOS = (errno.EXDEV, errno.EROFS, errno.EACCES, errno.EPERM)

#: A tombstone older than this is residue of a crashed delete, safe to reap.
TOMBSTONE_REAP_AFTER_S = 3600.0

#: Suffix of a tombstone whose delete failed AND whose rollback failed. Such a
#: tombstone holds the capsule's only copy: the reaper never touches it (its
#: name no longer parses as ``<run_id>.<epoch>.<hex>``) and only an operator
#: removes or restores it.
INCONSISTENT_SUFFIX = ".inconsistent"

#: File ``<tombstone><suffix>``: there from before the capsule is moved aside until
#: its index rows are gone, and ``flock``-ed while that delete runs. It is the proof
#: that a delete did not finish: residue of a finished one has none.
UNFINISHED_SUFFIX = ".unfinished"


class DeleteBlockedError(Exception):
    """Deletion refused by a hold, WORM lock, retention policy, unreadable state or seal (→ 409)."""

    def __init__(self, message: str, code: str, details: dict[str, object]) -> None:
        super().__init__(message)
        self.code = code
        self.details = details


class DeleteFailedError(Exception):
    """A delete failed midway (→ 500). ``code`` says what state was left.

    ``delete_failed`` — nothing observable changed (rolled back);
    ``delete_inconsistent`` — rollback itself failed; ``details`` names the
    tombstone (``*.inconsistent``, never reaped) holding the capsule bytes so
    an operator can restore it; ``delete_inconsistent_pending`` — a retry was
    refused because such a tombstone already exists for the run id;
    ``invalid_run_id`` — the run id is not one safe path segment, so nothing
    was touched.
    """

    def __init__(self, message: str, code: str, details: dict[str, object]) -> None:
        super().__init__(message)
        self.code = code
        self.details = details


@dataclass(frozen=True)
class DeleteOutcome:
    """What :func:`execute_delete` did."""

    metadata_rows_removed: int = 0
    #: Set when the index is clean and the capsule is hidden but its bytes could
    #: not be removed yet; reaped on a later delete after the grace period.
    residue: str | None = None


def sealed_capsule(capsule_dir: Path, run_id: str) -> bool:
    """True when anything named ``.seal`` exists in the capsule (fail closed).

    Checked with ``lstat``, never ``is_dir()``: a ``.seal`` that is a regular file,
    a symlink (dangling or not) or cannot be statted still counts as sealed, so a
    broken or substituted seal cannot make a sealed capsule deletable. This matches
    ``capsule_seal_verdict``, which reports such a ``.seal`` as invalid, not absent.
    Shared by both delete gates (this module and ``metadata_store.run_delete``).

    A capsule unsealed on purpose still holds its old seal
    (``.seal.unsealed-*``) and stays protected: deleting it would delete that.

    A *run_id* that is not one safe path segment counts as sealed too: nothing
    outside *capsule_dir* is looked at, and nothing is called deletable for it.
    """
    try:
        return _holds_seal(capsule_dir, run_id)
    except OSError:
        return True


def _holds_seal(capsule_dir: Path, run_id: str) -> bool:
    """:func:`sealed_capsule`, raising the ``OSError`` of a look that is denied or fails."""
    if not is_valid_run_id(run_id):
        return True
    base = os.path.realpath(capsule_dir)
    run_path = os.path.normpath(os.path.join(base, run_id))
    if not run_path.startswith(os.path.join(base, "")):
        return True
    try:
        os.lstat(os.path.join(run_path, SEAL_DIR_NAME))
        return True
    except (FileNotFoundError, NotADirectoryError):
        pass
    try:
        with os.scandir(run_path) as entries:
            return any(e.name.startswith(UNSEALED_SEAL_PREFIX) for e in entries)
    except (FileNotFoundError, NotADirectoryError):
        return False


def sealed_delete_allowed() -> bool:
    """Policy opt-out for sealed capsules (``NOVAFABRIC_ALLOW_SEALED_DELETE=1``)."""
    return os.environ.get(ALLOW_SEALED_ENV, "").strip() == "1"


def chained_audit_log() -> AuditLog:
    """The hash-chained audit log, at :func:`novafabric.audit.resolve_audit_log_path`."""
    from novafabric.audit import AuditLog, resolve_audit_log_path

    return AuditLog(resolve_audit_log_path())


def audit_index_event(
    refused: bool,
    actor: str,
    resource_id: str,
    details: dict[str, Any],
    audit_log: AuditLog | None = None,
) -> None:
    """Append ``run.index_delete`` / ``run.index_delete_refused``. Never raises.

    The route layer also writes the serve audit entry; a failure of this
    second, chained record is logged loudly but must not undo a delete.
    """
    from novafabric.audit import AuditEventType

    try:
        (audit_log or chained_audit_log()).append(
            event_type=(
                AuditEventType.RUN_INDEX_DELETE_REFUSED
                if refused
                else AuditEventType.RUN_INDEX_DELETE
            ),
            actor=actor,
            resource_id=resource_id,
            details=details,
        )
    except Exception:  # noqa: BLE001 — see docstring
        logger.error("chained audit write failed for %s", resource_id, exc_info=True)


#: One thread, so deletes run one at a time, as they did on the event loop.
_DELETE_THREAD = ThreadPoolExecutor(max_workers=1, thread_name_prefix="nova-delete")


async def in_delete_thread(work: Callable[[], _T]) -> _T:
    """Run a delete route's blocking *work* (checks, delete, audit) off the event loop.

    A delete with a knowledge graph takes seconds. A started one runs to its end
    even when the request is cancelled.
    """
    context = contextvars.copy_context()
    return await asyncio.get_running_loop().run_in_executor(_DELETE_THREAD, context.run, work)


def is_valid_run_id(run_id: str) -> bool:
    """True when *run_id* is one safe path segment, so it can never traverse the store.

    The store's state directory is not a run: deleting it would erase every
    tombstone in it, whatever the case the file system accepts.
    """
    return is_safe_path_segment(run_id) and run_id.rstrip(" .").casefold() != STORE_STATE_DIRNAME


def _is_one_name(name: str) -> bool:
    """True when *name* is one entry of a directory: safe to look up, run id or not.

    Narrower than :func:`is_valid_run_id` on purpose: a folder somebody named
    ``lit..run`` is still a capsule, and what holds it must be found.
    """
    return name not in ("", ".", "..") and Path(name).name == name


def capsule_exists(capsule_dir: Path, run_id: str) -> bool:
    """True when the capsule directory (source of truth) holds this run.

    Raises:
        OSError: the filesystem denies or fails the look; that is not absence.
    """
    # Not Path.exists(): it hides a denied look or raises it, by Python version.
    try:
        (capsule_dir / run_id / "capsule.yaml").stat()
    except OSError as exc:
        if exc.errno in _NOT_THERE:
            return False
        raise
    return True


def _hold_roots(capsule_dir: Path, locations: HoldLocations | None) -> Iterable[Path]:
    """Where to look beside the stores: *locations* plus *capsule_dir*, else that alone."""
    from novafabric.retention.holds import capsule_base_holds_roots

    if locations is None:
        return capsule_base_holds_roots(capsule_dir)
    locations.add_store(capsule_dir)
    return locations


def active_hold_ids(
    capsule_dir: Path, *, locations: HoldLocations | None = None
) -> list[str]:
    """Unreleased hold ids across every registry, from the one legal-hold store.

    Reads :mod:`novafabric.retention.holds` — the store ``nova hold`` and
    ``/api/holds`` both write (``$NOVAFABRIC_HOME/registries/*/holds.jsonl``) —
    plus the pre-unification locations, including this capsule base's
    ``<capsule_dir>/../registries``. Holds are registry-global here (spec
    §Legal-hold). An unreadable ledger line is reported as an active
    ``__corrupt__:<registry>`` hold, so a damaged ledger refuses deletion.

    *locations*, here and in the other checks, is for a caller that works on more
    than one spelling of the store or keeps running (``nova serve``, a sweep, a
    batch): see :class:`~novafabric.retention.holds.HoldLocations`.
    """
    from novafabric.retention.holds import active_hold_ids as _store_active_hold_ids

    return _store_active_hold_ids(extra_roots=_hold_roots(capsule_dir, locations))


def binding_holds(
    capsule_dir: Path, run_id: str, *, locations: HoldLocations | None = None
) -> list[str]:
    """Holds that ``legal_hold`` retention bindings place on the capsule *run_id*.

    Of every registry (:func:`novafabric.retention.binding_holds.holds_on_capsule`).

    Raises:
        DeleteBlockedError: ``retention_policy_unavailable`` (fail closed).
    """
    from novafabric.retention.binding_holds import holds_on_capsule  # noqa: PLC0415

    if not _is_one_name(run_id):
        return []
    return holds_on_capsule(
        capsule_dir / run_id, extra_roots=_hold_roots(capsule_dir, locations)
    )


def worm_locked_until(
    capsule_dir: Path, run_id: str, *, locations: HoldLocations | None = None
) -> datetime | None:
    """When the lock that :func:`active_worm_hold` finds ends, or None."""
    hold = active_worm_hold(capsule_dir, run_id, locations=locations)
    return hold.locked_until if hold is not None else None


def active_worm_hold(
    capsule_dir: Path, run_id: str, *, locations: HoldLocations | None = None
) -> WormHold | None:
    """The unexpired WORM lock that holds the capsule in directory *run_id*, or None.

    The lock may name the directory or the run in its manifest; a manifest that does
    not say which run it has, or names another than the directory, is held by any lock
    (:func:`novafabric.retention.worm_state.worm_hold`).

    Reads every configured ``worm.db`` in every registry, in the locations
    ``nova retention`` uses (:func:`novafabric.retention.worm_state.worm_db_paths`):
    ``$NOVAFABRIC_HOME/registries``, the legacy ``./.novafabric/registries`` and
    ``<capsule_dir>/../registries``. No ``worm.db`` anywhere means no local WORM.

    Raises:
        DeleteBlockedError: ``worm_state_unavailable`` — a configured WORM database
            cannot be read, so unknown retention state never reads as "unlocked".
    """
    from novafabric.retention.worm_state import (
        WormStateUnavailableError,
        read_worm_locks,
        worm_db_paths,
        worm_hold,
    )

    try:
        locks = read_worm_locks(
            worm_db_paths(None, extra_roots=_hold_roots(capsule_dir, locations))
        )
    except WormStateUnavailableError as exc:
        raise DeleteBlockedError(
            str(exc),
            code=exc.code,
            details={"worm_db": str(exc.path), "reason": exc.reason},
        ) from exc
    # An id that is not one path segment is never looked up on disk.
    path = capsule_dir / run_id if _is_one_name(run_id) else None
    # WormEntry.locked_until is tz-aware by model contract.
    return worm_hold(locks, run_id, path, now=datetime.now(timezone.utc))


def computed_age_days(run_dir: Path) -> int | None:
    """Whole days since the manifest's ``created_at``, or ``None`` when not measurable.

    Read the way the seal binds it (the signed payload when sealed), never
    following a link and bounded. An absent, unreadable or undated manifest, or a
    ``created_at`` in the future, gives ``None``: unknown, never a guess.
    """
    from novafabric._capsule_fs import CapsuleEntryError
    from novafabric._capsule_manifest import CapsuleManifestError, read_capsule_manifest

    try:
        manifest = read_capsule_manifest(run_dir, operation="capsule delete")
    except (CapsuleManifestError, CapsuleEntryError, OSError, RecursionError) as exc:
        logger.warning("capsule delete: cannot read the manifest of %s: %s", run_dir, exc)
        return None
    if manifest is None:
        return None
    raw = manifest.data.get("created_at")
    try:
        if isinstance(raw, datetime):
            created = raw
        elif isinstance(raw, str):
            created = datetime.fromisoformat(raw.replace("Z", "+00:00"))
        else:
            return None
    except ValueError:
        return None
    if created.tzinfo is None:
        created = created.replace(tzinfo=timezone.utc)
    elapsed = datetime.now(tz=timezone.utc) - created
    return elapsed.days if elapsed.total_seconds() >= 0 else None


def prohibiting_policies(capsule_dir: Path) -> list[str]:
    """Every ``retention-policy.yaml``, in any registry, that sets ``deletion_mode: prohibited``.

    Returned sorted, as strings. See :func:`registry_policies` for what is read.
    """
    return sorted(
        str(path)
        for path, policy in registry_policies(capsule_dir)
        if policy.deletion_mode == "prohibited"
    )


def policy_entries(extra_roots: Iterable[Path]) -> Iterator[tuple[str, Path, str | None]]:
    """``(registry, path, problem)`` of every ``retention-policy.yaml`` of every registry.

    *problem* is None for a policy entry that is there to be read. Else it says why *path*
    cannot be looked into, and *registry* is ``*`` when that may hide any registry. Read
    from every registry directory in the locations holds and ``worm.db`` are read from
    (:func:`novafabric.retention.holds.hold_roots` plus *extra_roots*), so what refuses a
    deletion and what lists the holds look at the same files.
    """
    from novafabric.retention.holds import (
        RETENTION_POLICY_FILENAME,
        UNRESOLVED_LINK_REASON,
        RegistryStateUnreadableError,
        entry_present,
        hold_roots,
        link_does_not_resolve,
        location_problem,
        refuse_lost_location,
    )

    for root in hold_roots(extra_roots):
        # A location behind a link to unmounted storage is unreadable, not absent.
        problem = location_problem(root)
        if problem is not None:
            yield "*", *problem
            continue
        try:
            names = sorted(os.listdir(root))
        except (FileNotFoundError, NotADirectoryError):
            continue
        except OSError as exc:
            yield "*", root, f"cannot be listed: {exc.strerror or exc}"
            continue
        for name in names:
            if link_does_not_resolve(root / name):
                yield name, root / name, UNRESOLVED_LINK_REASON
                continue
            path = root / name / RETENTION_POLICY_FILENAME
            try:
                # A non-directory registry entry yields NotADirectoryError, i.e. "absent".
                if not entry_present(path):
                    continue
            except RegistryStateUnreadableError as exc:
                yield name, path, exc.reason
                continue
            yield name, path, None
    try:
        refuse_lost_location(extra_roots)
    except RegistryStateUnreadableError as exc:
        yield "*", exc.path, exc.reason


def registry_policies(
    capsule_dir: Path, *, locations: HoldLocations | None = None
) -> list[tuple[Path, RetentionPolicy]]:
    """Every ``retention-policy.yaml`` of every registry, read and validated.

    Read from every registry directory in the locations holds and ``worm.db`` are
    read from (:func:`novafabric.retention.holds.hold_roots` plus this capsule
    base's ``<capsule_dir>/../registries``). Registry-global, like holds: the
    delete routes have no registry for a capsule, so a policy in any registry
    applies to it.

    Raises:
        DeleteBlockedError: ``retention_policy_unavailable`` — a root or registry
            directory cannot be listed, a location or registry directory is a link
            that does not resolve or was there earlier and is gone (*locations*), or
            a policy entry cannot be read or is invalid (a
            dangling link, a directory, malformed YAML), so an unknown policy never
            reads as "deletion allowed".
    """
    import yaml
    from pydantic import ValidationError

    from novafabric.storage._retention import RetentionPolicy

    def _unavailable(path: Path, reason: str) -> DeleteBlockedError:
        return DeleteBlockedError(
            f"retention_policy_unavailable: {path} {reason} (fail closed; repair the file)",
            code="retention_policy_unavailable",
            details={"policy": str(path), "reason": reason},
        )

    found: list[tuple[Path, RetentionPolicy]] = []
    for _, path, problem in policy_entries(_hold_roots(capsule_dir, locations)):
        if problem is not None:
            raise _unavailable(path, problem)
        try:
            policy = RetentionPolicy.from_yaml(path)
        # RecursionError: a deeply nested YAML document; it must refuse (409), not 500.
        except (OSError, ValueError, ValidationError, yaml.YAMLError, RecursionError) as exc:
            raise _unavailable(path, f"is unreadable or invalid: {type(exc).__name__}") from exc
        found.append((path, policy))
    return found


def _worm_refusal(run_id: str, lock: WormHold, what: str = "Deletion") -> DeleteBlockedError:
    """The ``worm_hold`` refusal of *what* for the capsule in directory *run_id*."""
    from novafabric.retention.worm_state import WORM_HOLD, run_unclear

    details: dict[str, object] = {"locked_until": lock.locked_until.isoformat()}
    if lock.run_id is None:
        message = f"{what} blocked: {run_unclear(run_id, lock.manifest_run_id)}."
        details["run_id_known"] = False
    elif lock.run_id != run_id:
        message = (
            f"{what} blocked by an unexpired WORM lock on '{lock.run_id}', "
            f"the run in the manifest of '{run_id}'."
        )
        details["locked_run_id"] = lock.run_id
    else:
        message = f"{what} blocked by an unexpired WORM lock on '{run_id}'."
    return DeleteBlockedError(message, code=WORM_HOLD, details=details)


def refuse_held(
    capsule_dir: Path, run_id: str, *, locations: HoldLocations | None = None
) -> None:
    """Raise :class:`DeleteBlockedError` if a legal hold keeps the capsule *run_id*.

    The holds of every registry and those of ``legal_hold`` retention bindings. The first
    check of :func:`check_deletable`, and the one :func:`execute_delete` repeats.
    """
    holds = active_hold_ids(capsule_dir, locations=locations)
    if holds:
        raise DeleteBlockedError(
            f"Deletion blocked by {len(holds)} active legal hold(s).",
            code="legal_hold_active",
            details={"hold_ids": holds[:3]},
        )
    if bound := binding_holds(capsule_dir, run_id, locations=locations):
        raise DeleteBlockedError(
            f"Deletion blocked by the legal hold of retention binding(s): "
            f"{', '.join(bound[:3])}.",
            code="legal_hold_active",
            details={"hold_ids": bound[:3]},
        )


def check_deletable(
    capsule_dir: Path,
    run_id: str,
    *,
    allow_sealed: bool | None = None,
    retention_policies: bool = True,
    retention_window: bool = True,
    locations: HoldLocations | None = None,
) -> None:
    """Raise :class:`DeleteBlockedError` if a hold, WORM lock, retention policy or seal refuses.

    Holds always win — no flag bypasses this check (ADR-0206 D2). *allow_sealed*
    defaults to :func:`sealed_delete_allowed`; it never overrides a hold, WORM or
    a prohibiting policy. *retention_policies* ``False`` skips every registry
    policy check; every shipped caller leaves it on.

    *retention_window* applies every registry's ``retention_days`` to the age
    measured from the manifest's ``created_at``; an age that cannot be measured
    counts as 0 (fail closed). ``False`` is for ``nova capsule delete``, which
    calls :func:`check_retention_window` itself (with ``--age-days``), and for the
    dashboard's ``force``.

    *locations* is required when *capsule_dir* is not the store as the operator
    configured it: what lies beside the configured one is searched through it.
    """
    refuse_held(capsule_dir, run_id, locations=locations)
    lock = active_worm_hold(capsule_dir, run_id, locations=locations)
    if lock is not None:
        raise _worm_refusal(run_id, lock)
    policies = registry_policies(capsule_dir, locations=locations) if retention_policies else []
    if policies:
        prohibiting = sorted(str(p) for p, pol in policies if pol.deletion_mode == "prohibited")
        if prohibiting:
            raise DeleteBlockedError(
                f"Deletion blocked: {len(prohibiting)} retention policy file(s) set "
                "deletion_mode=prohibited.",
                code="deletion_prohibited",
                details={"policies": prohibiting[:3], "count": len(prohibiting)},
            )
    if allow_sealed is None:
        allow_sealed = sealed_delete_allowed()
    try:
        sealed = not allow_sealed and _holds_seal(capsule_dir, run_id)
    except OSError as exc:
        # Refused as a sealed one is, but not called one: the opt-out would not help.
        raise DeleteBlockedError(
            f"Deletion blocked: the folder of '{run_id}' cannot be looked into "
            f"({exc.strerror or type(exc).__name__}), so it counts as sealed.",
            code="sealed_capsule",
            details={"seal_dir": SEAL_DIR_NAME},
        ) from exc
    if sealed:
        raise DeleteBlockedError(
            f"Deletion blocked: '{run_id}' is NovaSeal-sealed.",
            code="sealed_capsule",
            details={"seal_dir": SEAL_DIR_NAME, "override_env": ALLOW_SEALED_ENV},
        )
    # Last, so that no other refusal is hidden behind the one a caller may skip.
    if retention_window:
        check_retention_window(capsule_dir, run_id, policies)


def check_rewritable(
    capsule: Path, *, locations: HoldLocations | None = None, unfinished: bool = False
) -> None:
    """Raise :class:`DeleteBlockedError` if a hold or WORM lock keeps *capsule* as it is.

    For a command that changes evidence files of a stored capsule in place. Holds and
    locks are read as :func:`check_deletable` reads them; one that cannot be read
    refuses. Retention windows do not apply: the capsule stays. Without *locations*
    the configured store is searched as well as the place *capsule* is in.

    *unfinished* is for a capture that ended before its manifest was written: with no
    manifest to name the run, every lock would hold the capsule. Capture names the
    directory after the run, so only a lock on that name counts.
    """
    if capsule.name in ("", ".."):  # ``.``: holds and locks are looked up by the name
        capsule = Path(os.path.realpath(capsule))
    if locations is None:
        from novafabric._paths import default_capsule_dir
        from novafabric.retention.holds import HoldLocations

        locations = HoldLocations(default_capsule_dir())
    holds = active_hold_ids(capsule.parent, locations=locations)
    if holds:
        raise DeleteBlockedError(
            f"Change blocked by {len(holds)} active legal hold(s): {', '.join(holds[:3])}.",
            code="legal_hold_active",
            details={"hold_ids": holds[:3]},
        )
    if bound := binding_holds(capsule.parent, capsule.name, locations=locations):
        raise DeleteBlockedError(
            f"Change blocked by the legal hold of retention binding(s): "
            f"{', '.join(bound[:3])}.",
            code="legal_hold_active",
            details={"hold_ids": bound[:3]},
        )
    try:
        lock = active_worm_hold(capsule.parent, capsule.name, locations=locations)
    except DeleteBlockedError as exc:
        raise DeleteBlockedError(
            f"Change blocked: the WORM database {exc.details['worm_db']} cannot be read "
            f"({exc.details['reason']}). Repair or restore it, then retry.",
            code=exc.code,
            details=exc.details,
        ) from exc
    if lock is not None and not (unfinished and lock.run_id is None):
        raise _worm_refusal(capsule.name, lock, "Change")


@contextmanager
def rewrite_guard(
    capsule: Path, *, locations: HoldLocations | None = None, unfinished: bool = False
) -> Iterator[None]:
    """:func:`check_rewritable`, and let no hold be placed until the block ends.

    Enter it before the first write and leave it after the last one, so that the
    earlier checks of the caller need not count. It takes the lock that deletes take
    (:func:`~novafabric.retention.holds.deletion_guard`), with the directory *capsule*
    is in as its store. Order: inside the room for the audit entry, outside
    :func:`~novafabric.capsule._relist.relist_lock`. *unfinished* is passed to
    :func:`check_rewritable`.

    Raises:
        DeleteBlockedError: a hold or WORM lock keeps the capsule, or the holds cannot
            be locked and read (``hold_lock_unavailable``). Nothing was changed.
    """
    from novafabric.capsule._manifest_write import ManifestWriteError  # noqa: PLC0415
    from novafabric.retention.holds import HoldLocations, deletion_guard  # noqa: PLC0415

    if capsule.name in ("", ".."):  # as :func:`check_rewritable` names it
        capsule = Path(os.path.realpath(capsule))
    if locations is None:
        from novafabric._paths import default_capsule_dir  # noqa: PLC0415

        locations = HoldLocations(default_capsule_dir())
    with ExitStack() as held:
        try:
            held.enter_context(
                deletion_guard(_hold_roots(capsule.parent, locations), store=capsule.parent)
            )
            check_rewritable(capsule, locations=locations, unfinished=unfinished)
        except (OSError, ManifestWriteError) as exc:
            raise DeleteBlockedError(
                f"Change blocked: the legal holds cannot be locked and read: {exc}.",
                code="hold_lock_unavailable",
                details={},
            ) from exc
        yield


def check_retention_window(
    capsule_dir: Path,
    run_id: str,
    policies: list[tuple[Path, RetentionPolicy]],
    *,
    age_days: int | None = None,
) -> None:
    """Refuse a capsule inside the longest ``retention_days`` of *policies*.

    *policies* come from :func:`registry_policies`, so every registry counts and
    naming another one cannot shorten the window. *age_days* defaults to the age
    measured from the manifest's ``created_at``; an age that cannot be measured
    counts as 0, which keeps the capsule.

    Raises:
        DeleteBlockedError: ``retention_window_active``, naming the registry
            whose window is longest.
    """
    if not policies:
        return
    holder, longest = max(policies, key=lambda item: item[1].retention_days)
    age = computed_age_days(capsule_dir / run_id) if age_days is None else age_days
    if (age or 0) >= longest.retention_days:
        return
    registry = holder.parent.name
    elapsed = "its age cannot be read" if age is None else f"{age} days elapsed"
    raise DeleteBlockedError(
        f"Deletion blocked: '{run_id}' is inside the retention window of registry "
        f"'{registry}' ({elapsed}, {longest.retention_days} days required).",
        code="retention_window_active",
        details={
            "registry": registry,
            "required_days": longest.retention_days,
            "policies": [str(holder)],
        },
    )


def _tombstone_dirs(capsule_dir: Path) -> tuple[Path, Path]:
    """The sibling tombstone directory, then the one inside the store."""
    # ``Path(".").parent`` is ``.`` and ``Path("x/..").parent`` is ``x``: either would
    # put the "sibling" inside the store. A named path keeps its own parent, so the
    # tombstones of a linked store stay where they are.
    named = capsule_dir.resolve() if capsule_dir.name in ("", "..") else capsule_dir
    return named.parent / TOMBSTONE_DIRNAME, capsule_dir.joinpath(*STORE_TOMBSTONE_PARTS)


def _linked_place(capsule_dir: Path, tomb_dir: Path) -> Path | None:
    """The symbolic link that *tomb_dir* would be reached through, if any.

    Nothing is listed, reaped or moved through one: it leads wherever whoever
    planted it wants. The capsule dir itself may be a link the operator made.
    """
    sibling, inside = _tombstone_dirs(capsule_dir)
    parts = (tomb_dir.parent, tomb_dir) if tomb_dir == inside else (tomb_dir,)
    return next((p for p in parts if os.path.islink(p)), None)


def _tombstones(capsule_dir: Path) -> list[Path]:
    """Every real entry of both tombstone directories; a linked or unlistable one has none."""
    found: list[Path] = []
    for base in _tombstone_dirs(capsule_dir):
        if _linked_place(capsule_dir, base) is not None:
            logger.warning("capsule delete: %s is reached through a link; not used", base)
            continue
        with suppress(OSError):
            found.extend(sorted(e for e in base.iterdir() if not e.is_symlink()))
    return found


def inconsistent_tombstones(capsule_dir: Path, run_id: str) -> list[Path]:
    """Never-reaped ``<run_id>.<epoch>.<hex>.inconsistent`` tombstones for *run_id*."""
    found: list[Path] = []
    for entry in _tombstones(capsule_dir):
        if not entry.name.endswith(INCONSISTENT_SUFFIX):
            continue
        parts = entry.name[: -len(INCONSISTENT_SUFFIX)].rsplit(".", 2)
        if len(parts) == 3 and parts[0] == run_id:
            found.append(entry)
    return found


def inconsistent_store_tombstones(capsule_dir: Path) -> list[Path]:
    """Every ``*.inconsistent`` tombstone inside the store: each may be an only copy."""
    inside = _tombstone_dirs(capsule_dir)[1]
    return [
        entry
        for entry in _tombstones(capsule_dir)
        if entry.parent == inside and entry.name.endswith(INCONSISTENT_SUFFIX)
    ]


def _unfinished_marker(tomb: Path) -> Path:
    return tomb.with_name(tomb.name.removesuffix(INCONSISTENT_SUFFIX) + UNFINISHED_SUFFIX)


def _lock_marker(marker: Path, flags: int = 0) -> tuple[int, bool]:
    """Open *marker*; return ``(fd, locked)``. ``locked`` is False if it cannot be told."""
    fd = os.open(marker, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | flags, 0o600)
    if fcntl is None:
        return fd, False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        # Removed between the open and the lock: that delete finished.
        return fd, os.path.samestat(os.fstat(fd), os.lstat(marker))
    except OSError:  # held by a running delete, gone, or a mount without flock
        return fd, False


def _claim_interrupted(capsule_dir: Path, run_id: str) -> tuple[Path, int] | None:
    """The one tombstone of *run_id* whose delete died, with its marker locked."""
    claimed: list[tuple[Path, int]] = []
    for entry in _tombstones(capsule_dir):
        name = entry.name.removesuffix(INCONSISTENT_SUFFIX)
        if name.rsplit(".", 2)[0] != run_id or not (entry / "capsule.yaml").is_file():
            continue
        try:
            fd, locked = _lock_marker(_unfinished_marker(entry))
        except OSError:  # no marker: that delete finished
            continue
        if locked:
            claimed.append((entry, fd))
        else:
            os.close(fd)
    if len(claimed) == 1:
        return claimed[0]
    for _, fd in claimed:
        os.close(fd)
    return None


def resumable_run_id(capsule_dir: Path, tomb: Path) -> str | None:
    """The id with which ``nova capsule delete`` would finish *tomb*, else ``None``.

    ``None`` for a leftover past its commit point (the command says "not found"),
    for an id that is stored again (it would delete that capsule instead), and
    wherever :func:`interrupted_delete_restored` cannot pick this tombstone.
    """
    run_id = tomb.name.removesuffix(INCONSISTENT_SUFFIX).rsplit(".", 2)[0]
    if not is_valid_run_id(run_id) or os.path.lexists(capsule_dir / run_id):
        return None
    claimed = _claim_interrupted(capsule_dir, run_id)
    if claimed is None:
        return None
    entry, fd = claimed
    os.close(fd)
    return run_id if entry == tomb else None


@contextmanager
def interrupted_delete_restored(
    capsule_dir: Path, run_id: str, *, keep: bool = True
) -> Iterator[bool]:
    """Put back a capsule that a killed delete left aside, for the block's checks.

    A process killed mid-delete cannot roll back. A retry runs every check again
    inside this block on the capsule in place; if the block raises (a refusal),
    the capsule is moved aside again, so a refused retry changes nothing. Only a
    tombstone with an unlocked unfinished-delete marker is moved: never the
    residue of a finished delete, and never that of a running one. With *keep*
    False (a dry run) it is moved aside again even when the block succeeds.
    Yields True when a capsule was moved back.

    Raises:
        OSError: the tombstone cannot be renamed.
    """
    src = capsule_dir / run_id
    claimed = (
        _claim_interrupted(capsule_dir, run_id)
        if is_valid_run_id(run_id) and not os.path.lexists(src)
        else None
    )
    if claimed is None:
        yield False
        return
    tomb, fd = claimed

    def _move_aside() -> None:
        # Only the folder that was put back: another may have its name by now.
        try:
            os.rename(src, tomb)
            moved = os.lstat(tomb)  # asked of the moved entry, as in _require_moved
            if (moved.st_dev, moved.st_ino) != (restored.st_dev, restored.st_ino):
                os.rename(tomb, src)
                _unfinished_marker(tomb).unlink(missing_ok=True)
                logger.error(
                    "capsule %s is not the folder that was put back; it stays at %s", run_id, src
                )
            fsync_dir(capsule_dir)
            fsync_dir(tomb.parent)
        except OSError:
            logger.error("capsule %s could not be moved back to %s", run_id, tomb)

    try:
        restored = os.lstat(tomb)  # the rename keeps its identity
        os.rename(tomb, src)
        fsync_dir(capsule_dir)
        fsync_dir(tomb.parent)
        try:
            yield True
        except BaseException:
            _move_aside()
            raise
        if not keep:
            _move_aside()
            return
        # The capsule is in place and a new delete writes its own marker.
        _unfinished_marker(tomb).unlink(missing_ok=True)
    finally:
        os.close(fd)


def _lock_for_purge(tomb: Path) -> int | None:
    """``flock`` the tombstone itself while it is erased: its marker is gone by then.

    ``None`` where a directory cannot be locked (Windows, some network file
    systems): a sweep then reports it, as it would a real leftover.
    """
    if fcntl is None:
        return None
    try:
        fd = os.open(tomb, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    except OSError:
        return None
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        return None
    return fd


def _purging_or_gone(tomb: Path) -> bool:
    """True while a running delete erases *tomb*, and once it has."""
    if fcntl is not None:
        try:
            fd = os.open(tomb, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        except FileNotFoundError:
            return True
        except OSError:
            return False
        try:
            # Shared: two sweeps must not hide a real leftover from each other.
            fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        except OSError:  # a mount without flock: report it
            pass
        finally:
            os.close(fd)
    return not os.path.lexists(tomb)  # erased while we looked


def leftover_tombstones(capsule_dir: Path) -> list[Path]:
    """Every capsule, or part of one, still in a tombstone directory.

    Its bytes are on disk whatever the index says: a killed delete, a failed
    purge, or a failed rollback. Only a delete that is running now is left out.
    """
    found: list[Path] = []
    for entry in _tombstones(capsule_dir):
        if not entry.is_dir():
            continue
        try:
            fd = os.open(_unfinished_marker(entry), os.O_RDWR | getattr(os, "O_NOFOLLOW", 0))
        except OSError:  # no marker: past its commit point
            if not _purging_or_gone(entry):
                found.append(entry)
            continue
        try:
            if fcntl is not None:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            continue  # running
        except OSError:  # a mount without flock: report it
            pass
        finally:
            os.close(fd)
        found.append(entry)
    return found


def unfinished_delete_run_ids(audit_path: Path | None = None) -> set[str] | None:
    """Run ids with a ``capsule_delete_failed`` audit entry and no later ``capsule_delete``.

    Reads the dashboard mutation audit log in order. A missing file means no
    failures were ever recorded (empty set). ``None`` means *cannot tell*
    (unreadable file or a malformed line) -- callers must then fail safe.
    """
    from novafabric._paths import dashboard_audit_path  # noqa: PLC0415

    path = audit_path if audit_path is not None else dashboard_audit_path()
    pending: set[str] = set()
    try:
        with path.open(encoding="utf-8") as fh:
            for raw in fh:
                if not raw.strip():
                    continue
                entry = json.loads(raw)
                action = entry.get("action")
                rid = (entry.get("args") or {}).get("run_id")
                if not isinstance(rid, str):
                    continue
                if action == "capsule_delete_failed":
                    pending.add(rid)
                elif action == "capsule_delete":
                    pending.discard(rid)
    except FileNotFoundError:
        return set()
    except (OSError, ValueError, AttributeError, TypeError):
        return None
    return pending


def _run_still_referenced(
    run_id: str,
    conn: sqlite3.Connection | None,
    store: MetadataStore | None,
    tenant_id: UUID | None,
) -> bool | None:
    """True/False when the run has (no) index row; ``None`` when it cannot be told."""
    try:
        if conn is not None:
            row = conn.execute(
                "SELECT 1 FROM runs_cache WHERE run_id = ? LIMIT 1", (run_id,)
            ).fetchone()
            if row is not None:
                return True
        if store is not None and tenant_id is not None:
            try:
                rid = UUID(run_id)
            except ValueError:
                return False  # not a UUID run: the store cannot hold it
            with store.begin_tenant_context(tenant_id) as ctx:
                if ctx.lookup_run(rid, tenant_id) is not None:
                    return True
    except Exception:  # noqa: BLE001 - unreadable index: fail safe
        return None
    return False


def reap_tombstones(
    capsule_dir: Path,
    *,
    now: float | None = None,
    conn: sqlite3.Connection | None = None,
    store: MetadataStore | None = None,
    tenant_id: UUID | None = None,
    audit_path: Path | None = None,
) -> int:
    """Remove residue of crashed deletes older than the grace period.

    Tombstones are named ``<run_id>.<epoch>.<hex>``; only the epoch in the name
    is trusted (a rename does not touch mtime), and a young one may belong to a
    live sibling worker that can still roll back, so it is left alone.
    ``*.inconsistent`` tombstones (see :data:`INCONSISTENT_SUFFIX`) hold the only
    copy of a capsule and are **never** reaped, whatever their age. Neither is a
    tombstone that still has its :data:`UNFINISHED_SUFFIX` marker.

    An old plain tombstone is also kept while its run is still referenced: a
    runs-cache row (*conn*), a MetadataStore row (*store* + *tenant_id*), or an
    unfinished-delete audit entry (:func:`unfinished_delete_run_ids`) means the
    delete never completed and the tombstone may be the only copy (the marking
    and rollback renames both failed). If either source cannot be read the
    bytes are kept. Only orphans whose index rows are gone are reaped.
    Fail-open on the directory scan; returns the number removed.
    """
    cutoff = (time.time() if now is None else now) - TOMBSTONE_REAP_AFTER_S
    removed = 0
    entries = _tombstones(capsule_dir)
    unfinished: set[str] | None = None
    unfinished_loaded = False
    for entry in entries:
        if entry.name.endswith(INCONSISTENT_SUFFIX):
            continue
        try:
            parts = entry.name.rsplit(".", 2)
            epoch = float(parts[1])
            run_id = parts[0]
        except (IndexError, ValueError):
            continue
        if not (epoch < cutoff and entry.is_dir()):
            continue
        if os.path.lexists(_unfinished_marker(entry)):
            continue  # that delete never finished (or a refused retry put it back)
        if not unfinished_loaded:
            unfinished, unfinished_loaded = unfinished_delete_run_ids(audit_path), True
        if unfinished is None or run_id in unfinished:
            continue  # unfinished delete (or audit unreadable): keep the bytes
        if _run_still_referenced(run_id, conn, store, tenant_id) is not False:
            continue  # indexed, or index unreadable: keep the bytes
        score_keys = keys_removed_with(entry, run_id)
        shutil.rmtree(entry, ignore_errors=True)
        if not entry.exists():
            remove_stored_scores(score_keys)
            removed += 1
    return removed


def _drop_empty_in_store(capsule_dir: Path, tomb_dir: Path) -> None:
    """Leave no ``.deleting`` in the store for its scanners; a used one stays."""
    if tomb_dir == _tombstone_dirs(capsule_dir)[1]:
        for empty in (tomb_dir, tomb_dir.parent):
            with suppress(OSError):
                empty.rmdir()


def _move_to_tombstone(capsule_dir: Path, run_id: str) -> tuple[Path, int]:
    """Step 1 of :func:`execute_delete`: ``(tombstone, locked marker fd)``."""
    src = capsule_dir / run_id
    sibling, inside = _tombstone_dirs(capsule_dir)
    # Twice inside: a delete finishing at the same moment may remove the empty one.
    places = (sibling, inside, inside)
    for attempt, tomb_dir in enumerate(places, start=1):
        tomb = tomb_dir / f"{run_id}.{int(time.time())}.{secrets.token_hex(4)}"
        marker = _unfinished_marker(tomb)
        lock_fd: int | None = None
        link = _linked_place(capsule_dir, tomb_dir)
        if link is not None:
            raise DeleteFailedError(
                f"could not remove capsule '{run_id}': {link} is a symbolic link",
                code="delete_failed",
                details={"stage": "tombstone"},
            )
        try:
            tomb_dir.mkdir(parents=True, exist_ok=True)
            # Without flock the delete still runs; a restore then refuses to guess.
            lock_fd, _ = _lock_marker(marker, os.O_CREAT | os.O_EXCL)
            os.rename(src, tomb)
        except OSError as exc:
            if lock_fd is not None:
                os.close(lock_fd)
                marker.unlink(missing_ok=True)
            _drop_empty_in_store(capsule_dir, tomb_dir)
            retry = (
                exc.errno in _OTHER_PLACE_ERRNOS
                if tomb_dir == sibling
                else exc.errno == errno.ENOENT and os.path.lexists(src)
            )
            if retry and attempt < len(places):
                continue
            raise DeleteFailedError(
                f"could not remove capsule '{run_id}': {exc}",
                code="delete_failed",
                details={"stage": "tombstone"},
            ) from exc
        # Step 2 syncs both again and rolls back if it cannot; a failure here must
        # not leave the tombstone without its marker.
        with suppress(OSError):
            fsync_dir(capsule_dir)
            fsync_dir(tomb_dir)
        return tomb, lock_fd
    raise AssertionError("unreachable")  # pragma: no cover


@contextmanager
def held_for_delete(run_dir: Path) -> Iterator[tuple[int, int]]:
    """Hold *run_dir* while a delete checks it; yield the identity the delete must move.

    Every check runs inside the block and :func:`execute_delete` after it, with the
    identity: a deleted capsule is gone by design. What is refused here stays here, so
    that a bulk delete reports it for this run alone.

    Raises:
        CapsuleRootChangedError: *run_dir* is not, or did not stay, one real directory.
    """
    with capsule_roots_held(run_dir, tell_outer=False):
        try:
            found = os.lstat(run_dir)
        except FileNotFoundError as exc:
            raise CapsuleRootChangedError(f"capsule directory {run_dir} was removed") from exc
        yield found.st_dev, found.st_ino
        check_capsule_root_pins(operation="capsule delete")


def _require_moved(
    capsule_dir: Path, run_id: str, tomb: Path, lock_fd: int, identity: tuple[int, int]
) -> None:
    """Undo step 1 unless what it moved is the directory with *identity*.

    Asked of the moved entry, so nothing can take its place between the look and the move.

    Raises:
        DeleteFailedError: ``run_changed``, or ``delete_inconsistent`` when the move
            cannot be undone. *lock_fd* is closed.
    """
    found = os.lstat(tomb)
    if (found.st_dev, found.st_ino) == identity:
        return
    src = capsule_dir / run_id
    try:
        try:
            os.rename(tomb, src)
        except OSError as exc:
            with suppress(OSError):
                os.rename(tomb, tomb.with_name(tomb.name + INCONSISTENT_SUFFIX))
            raise DeleteFailedError(
                f"'{run_id}' changed while it was deleted and could not be put back "
                f"from {tomb} ({exc}); restore it by renaming it back to '{src}'",
                code="delete_inconsistent",
                details={"stage": "rollback", "tombstone": str(tomb)},
            ) from exc
        with suppress(OSError):
            _unfinished_marker(tomb).unlink(missing_ok=True)
            fsync_dir(capsule_dir)
            fsync_dir(tomb.parent)
    finally:
        os.close(lock_fd)
        _drop_empty_in_store(capsule_dir, tomb.parent)
    raise DeleteFailedError(
        f"capsule '{run_id}' was not deleted: its directory changed after it was checked",
        code="run_changed",
        details={"stage": "tombstone"},
    )


def execute_delete(
    capsule_dir: Path,
    run_id: str,
    conn: sqlite3.Connection | None,
    *,
    store: MetadataStore | None = None,
    tenant_id: UUID | None = None,
    actor: str = "system",
    audit_log: AuditLog | None = None,
    drop_rows: Callable[[], None] | None = None,
    reap: bool = True,
    known: RunIdDirs | None = None,
    audit_path: Path | None = None,
    identity: tuple[int, int] | None = None,
    locations: HoldLocations | None = None,
) -> DeleteOutcome:
    """Remove the capsule and both derived indexes, in a recoverable order.

    *conn* is the registry-DB connection (None skips runs-cache cleanup — the
    lazy ``sync_index`` prune repairs it). With *drop_rows*, which must then remove
    the run's rows from that database itself, *conn* only serves the reaper and the
    re-sync after a failure. *store* + *tenant_id* (a UUID
    *run_id* only) additionally drop the MetadataStore rows, unless another
    capsule in the store has that run id. *known* is a batch's
    :class:`~novafabric.retention.derived.RunIdDirs`, to read the manifests once.

    Ordering (the capsule directory is the source of truth, so it is never
    destroyed while an index step can still fail):

    1. **tombstone** — atomically rename ``capsule_dir/<run_id>`` into
       ``<capsule_dir>/../.deleting/`` (under the store's state directory when
       that is another mount, see :data:`TOMBSTONE_DIRNAME`). The capsule is now invisible to every
       reader. A failure here changes nothing (``delete_failed``).
    2. **index rows** — runs-cache (unless *drop_rows* is given), then
       MetadataStore, then *drop_rows* (the derived rows the caller owns, the
       runs-cache ones included, run here so that a refused or failed delete
       keeps them). On any failure the
       tombstone is renamed back and the runs-cache re-synced, so capsule and
       index agree again (``delete_failed``); if the rename-back itself fails
       the error is ``delete_inconsistent`` and names the tombstone. To stay
       correct if the process dies mid-failure, the tombstone is renamed to
       ``<tombstone>.inconsistent`` (invisible to the reaper) **before** the
       rename-back is attempted, so there is no window in which the only copy
       is a reapable name. A crash after that leaves a safe, operator-visible
       ``.inconsistent`` tombstone. If that marking rename itself fails *and*
       the rename-back fails, the plain tombstone is reported, and
       :func:`reap_tombstones` still refuses to remove it while the run has an
       index row or an unfinished-delete audit entry.
       While an ``.inconsistent`` tombstone exists for the run id, a new delete
       is refused (``delete_inconsistent_pending``) rather than adding a second.
    3. **commit** — remove the unfinished marker (:data:`UNFINISHED_SUFFIX`), which
       was written and locked before step 1. From here nothing restores the capsule.
    4. **purge** — ``rmtree`` the tombstone. The delete has already happened
       logically; a failure leaves a hidden, unindexed residue (reported in
       :class:`DeleteOutcome`, reaped by :func:`reap_tombstones` later), never a
       visible capsule without its index or the reverse.

    One ``run.index_delete`` audit entry is written when MetadataStore rows
    were actually removed.

    *audit_path* is the log in which the caller records the delete once this returns.
    Room for that entry is held there until then, and a log that cannot take one
    refuses the delete before step 1 (``delete_failed``): the entry comes after the
    bytes are gone, too late to refuse.

    *identity* (``(st_dev, st_ino)``) is the directory the caller checked: when what
    step 1 moved is anything else, it is put back and nothing is deleted (``run_changed``).

    *reap* ``False`` skips :func:`reap_tombstones`: a caller without an index
    connection cannot tell an orphan from the only copy of a still indexed run.

    *run_id* must be one safe path segment (:func:`is_valid_run_id`), so the
    path removed is always a direct child of *capsule_dir*. Routes check it
    first; this check is the last line before the filesystem is touched.

    **Holds are read again here** (:func:`refuse_held`, with *locations* as for
    :func:`check_deletable`), under :func:`~novafabric.retention.holds.deletion_guard`,
    which is kept until the capsule is gone. The caller's earlier checks do not count:
    a hold may have been placed since.

    Raises:
        DeleteBlockedError: a legal hold keeps the capsule; nothing was changed.
        DeleteFailedError: see above; also when the holds cannot be locked and read.
    """
    if not is_valid_run_id(run_id):
        raise DeleteFailedError(
            f"refusing to delete {run_id!r}: not a single capsule name",
            code="invalid_run_id",
            details={"stage": "validate"},
        )
    if reap:
        reap_tombstones(capsule_dir, conn=conn, store=store, tenant_id=tenant_id)
    pending = inconsistent_tombstones(capsule_dir, run_id)
    if pending:
        raise DeleteFailedError(
            f"refusing to delete '{run_id}': a previous delete failed and its rollback "
            f"failed; the capsule bytes are at {pending[0]} (never reaped). Restore "
            f"them (rename back to '{capsule_dir / run_id}') or remove that directory "
            f"by hand, then retry",
            code="delete_inconsistent_pending",
            details={"stage": "pending", "tombstone": str(pending[0])},
        )
    with _room_for_entry(run_id, audit_path), _unheld(capsule_dir, run_id, locations):
        return _delete_in_order(
            capsule_dir, run_id, conn, store, tenant_id, actor, audit_log, drop_rows, known,
            identity,
        )


@contextmanager
def _unheld(capsule_dir: Path, run_id: str, locations: HoldLocations | None) -> Iterator[None]:
    """Refuse a held capsule, and let no hold be placed until the block ends."""
    from novafabric.capsule._manifest_write import ManifestWriteError  # noqa: PLC0415
    from novafabric.retention.holds import deletion_guard  # noqa: PLC0415

    with ExitStack() as held:
        try:
            held.enter_context(
                deletion_guard(_hold_roots(capsule_dir, locations), store=capsule_dir)
            )
            refuse_held(capsule_dir, run_id, locations=locations)
        except (OSError, ManifestWriteError) as exc:
            raise DeleteFailedError(
                f"capsule '{run_id}' was not deleted: the legal holds cannot be locked "
                f"and read again: {exc}",
                code="delete_failed",
                details={"stage": "holds"},
            ) from exc
        yield


@contextmanager
def _room_for_entry(run_id: str, audit_path: Path | None) -> Iterator[None]:
    """Hold room in *audit_path* for the caller's entry, or refuse the delete."""
    if audit_path is None:
        yield
        return
    from novafabric.audit import audit_room

    with ExitStack() as held:
        try:
            held.enter_context(audit_room(audit_path))
        except OSError as exc:
            raise DeleteFailedError(
                f"capsule '{run_id}' was not deleted: the audit log {audit_path} cannot "
                f"take the entry that records it: {exc}",
                code="delete_failed",
                details={"stage": "audit"},
            ) from exc
        yield


def _delete_in_order(
    capsule_dir: Path,
    run_id: str,
    conn: sqlite3.Connection | None,
    store: MetadataStore | None,
    tenant_id: UUID | None,
    actor: str,
    audit_log: AuditLog | None,
    drop_rows: Callable[[], None] | None,
    known: RunIdDirs | None,
    identity: tuple[int, int] | None,
) -> DeleteOutcome:
    """Steps 1 to 4 of :func:`execute_delete`."""
    src = capsule_dir / run_id
    score_keys = keys_removed_with(src)  # read from the seal while it is still there
    tomb, lock_fd = _move_to_tombstone(capsule_dir, run_id)
    if identity is not None:
        _require_moved(capsule_dir, run_id, tomb, lock_fd, identity)
    tomb_dir = tomb.parent
    marker = _unfinished_marker(tomb)

    try:
        removed_rows = _remove_index_and_capsule(
            capsule_dir, run_id, tomb, conn, store, tenant_id, drop_rows, known
        )
        remove_stored_scores(score_keys)  # the delete stands, whatever the purge leaves
        residue: str | None = None
        # Held before the marker goes, so no sweep sees an unlocked, markerless purge.
        purge_fd = _lock_for_purge(tomb)
        try:
            # Commit point, before the purge: a partly purged capsule must not be
            # restorable. If the marker stays, so do all the bytes.
            marker.unlink(missing_ok=True)
            fsync_dir(tomb_dir)
            shutil.rmtree(tomb)
        except OSError:
            logger.warning("capsule %s deleted but residue remains at %s", run_id, tomb)
            residue = str(tomb)
        finally:
            if purge_fd is not None:
                os.close(purge_fd)
    finally:
        os.close(lock_fd)
        _drop_empty_in_store(capsule_dir, tomb_dir)
    if removed_rows:
        audit_index_event(
            False,
            actor,
            run_id,
            {"tenant_id": str(tenant_id), "scope": "metadata_index", "via": "capsule_delete"},
            audit_log,
        )
    return DeleteOutcome(metadata_rows_removed=removed_rows, residue=residue)


def _remove_index_and_capsule(
    capsule_dir: Path,
    run_id: str,
    tomb: Path,
    conn: sqlite3.Connection | None,
    store: MetadataStore | None,
    tenant_id: UUID | None,
    drop_rows: Callable[[], None] | None,
    known: RunIdDirs | None,
) -> int:
    """Step 2 of :func:`execute_delete`, with its rollback; return store rows removed."""
    src = capsule_dir / run_id
    tomb_dir = tomb.parent
    removed_rows = 0
    try:
        # Durable before the index rows go: after a crash the capsule is either
        # still in place or in the tombstone, never indexed-away and back.
        fsync_dir(capsule_dir)
        fsync_dir(tomb_dir)
        # With drop_rows the registry rows go there, in one commit with the lineage:
        # committed here, they would be lost when a later step fails, and the re-sync
        # below cannot rebuild the search rows while content indexing is off.
        if conn is not None and drop_rows is None:
            try:
                capsule_index.remove_run(conn, run_id)
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
        rid: UUID | None = None
        if store is not None and tenant_id is not None:
            try:
                rid = UUID(run_id)
            except ValueError:
                pass  # not a UUID run: the store cannot hold it
        if rid is not None:
            from novafabric.retention.derived import run_id_stays  # noqa: PLC0415

            if run_id_stays(src, run_id, known):
                rid = None  # another capsule has this run: its rows stay
        # drop_rows goes last: the steps above can be undone, its rows cannot. It
        # runs inside the store's delete so that its failure keeps the store rows.
        if store is not None and tenant_id is not None and rid is not None:
            with (
                store.begin_tenant_context(tenant_id) as ctx,
                ctx.delete_run_undoable(rid, tenant_id) as removed,
            ):
                removed_rows = int(removed)
                if drop_rows is not None:
                    drop_rows()
        elif drop_rows is not None:
            drop_rows()
    except BaseException as exc:  # Ctrl-C too: the capsule must not stay hidden
        # Mark first (see "Ordering" above): the name must be un-reapable before
        # any step that can fail leaves it as the only copy.
        marked = tomb.with_name(tomb.name + INCONSISTENT_SUFFIX)
        try:
            os.rename(tomb, marked)
            held = marked
        except OSError:
            held = tomb  # marking failed; fall through to the plain rollback
        try:
            os.rename(held, src)
            fsync_dir(capsule_dir)
            fsync_dir(tomb_dir)
        except OSError as rb_exc:
            logger.error("rollback of %s failed; bytes remain at %s", run_id, held)
            if not isinstance(exc, Exception):
                raise exc from rb_exc
            raise DeleteFailedError(
                f"index delete failed ({exc}) and rollback failed ({rb_exc}); "
                f"capsule bytes are at {held}"
                + (
                    f" (never reaped; restore by renaming it back to '{src}')"
                    if held == marked
                    else " (NOT protected from reaping: restore it within an hour)"
                ),
                code="delete_inconsistent",
                details={"stage": "rollback", "tombstone": str(held)},
            ) from exc
        with suppress(OSError):  # an orphan marker is harmless
            _unfinished_marker(tomb).unlink(missing_ok=True)  # the capsule is back in place
        if conn is not None:
            try:
                capsule_index.sync_index(conn, capsule_dir)  # re-heal runs-cache
            except Exception:  # noqa: BLE001 — next list request backfills
                logger.warning("runs-cache resync after rollback failed", exc_info=True)
        if not isinstance(exc, Exception):
            raise
        raise DeleteFailedError(
            f"index delete failed, capsule '{run_id}' restored: {exc}",
            code="delete_failed",
            details={"stage": "index"},
        ) from exc
    return removed_rows
