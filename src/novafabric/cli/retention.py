# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""``nova retention`` — data-retention policy scheduler CLI (ADR-0134).

An on-demand, idempotent sweep that applies ADR-0031 retention windows over
time. NovaFabric embeds no daemon: run ``nova retention apply`` manually or
from ``cron``/``systemd``. ``plan`` (and ``apply --dry-run``) previews with
the identical due-computation code path and touches nothing.
"""

from __future__ import annotations

import json
import os
import sqlite3
from collections.abc import Callable
from contextlib import suppress
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import NoReturn, Optional

import typer
import yaml
from pydantic import ValidationError
from rich.console import Console
from rich.table import Table

from novafabric import _paths as _nf_paths
from novafabric._command_line import nova_command
from novafabric._sqlite_util import DatabaseUnusableError
from novafabric._storage_full import DELETE_ADVICE, caused_by_full_volume
from novafabric._stored_record import StoredRecordError
from novafabric.audit import AuditLog, resolve_audit_log_path
from novafabric.capsule._manifest_write import SealedCapsuleError
from novafabric.cli._markup import safe as escape
from novafabric.cli._path_arg import require_directory, require_local_path
from novafabric.pii.dek import (
    KEY_TEXT_NOTICE,
    DataSubjectDEK,
    DEKStore,
    count_unreadable_rows,
    has_unrecorded_erasures,
    open_dek_store,
)
from novafabric.pii.dek.store import DAMAGED_KEY_DOC, read_keys_without_writing
from novafabric.retention.actions import SweepExecutor, bounded_names
from novafabric.retention.binding_holds import declared_binding_holds
from novafabric.retention.holds import (
    RETENTION_POLICY_FILENAME,
    WORM_DB_FILENAME,
    HoldLocations,
    RegistryStateUnreadableError,
    canonical_registry_file,
    preferred_registry_file,
    retention_policy_paths,
    warn_legacy_registry_file,
)
from novafabric.retention.models import (
    Decision,
    PlannedDecision,
    RetentionAction,
    RetentionActionRecord,
    RetentionBinding,
    SweepItem,
    SweepOptions,
    SweepOutcome,
)
from novafabric.retention.reads import (
    erases,
    explain_matches,
    explain_record,
    plan_record,
    status_record,
    status_rows,
    unknown_subjects,
)
from novafabric.retention.sweep import (
    MANIFEST_YAML,
    NO_LONGER_DUE,
    CapsuleInventory,
    HoldContext,
    UnreadableCapsule,
    arrived_since,
    capture_exclusion_notice,
    changed_since_planned,
    enumerate_capsules,
    folder_marks,
    load_bindings,
    load_sweep_options,
    plan_sweep,
    scan_capsules,
    shreds_due_in_both,
    split_by_scope,
    unreadable_since,
    within_retention,
)
from novafabric.retention.worm_state import (
    WormStateUnavailableError,
    read_worm_locks,
    worm_db_paths,
    worm_hold,
)
from novafabric.storage._retention import (
    RetentionPolicy,
    RetentionPolicyFileError,
    read_policy_text,
)

console = Console(emoji=False)
# Errors go to stderr, so that ``--json`` output on stdout stays parseable.
err_console = Console(emoji=False, stderr=True)

app = typer.Typer(
    help=(
        "Apply data-retention policy bindings: plan (dry-run), apply, "
        "status, explain (experimental, ADR-0134)."
    ),
    no_args_is_help=True,
)

_WORM_DB_HELP = (
    "Local WORM adapter DB consulted for locked_until. Default: every worm.db found "
    "for the registry — $NOVAFABRIC_HOME/registries/<registry>/worm.db, the legacy "
    "./.novafabric/registries/<registry>/worm.db (read with a warning) and the swept "
    "capsule base's ../registries/<registry>/worm.db; a lock in any of them holds. "
    "A worm.db that exists but cannot be read (or a --worm-db that does not exist) "
    "refuses the whole command with worm_state_unavailable; no worm.db anywhere "
    "means no local WORM is configured. A purge and a crypto-shred are also stopped by "
    "a lock in the worm.db of any other registry; one that cannot be read skips the item."
)

#: Refusal code for a retention-policy.yaml that exists but cannot be read.
POLICY_UNAVAILABLE = "retention_policy_unavailable"


# ---------------------------------------------------------------------------
# Context assembly (ground truth read fresh on every sweep — no cursor)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _RegistryFiles:
    """One sweep's per-registry files, resolved once (ADR-0134; hold-store locations).

    * ``policy`` — the ``retention-policy.yaml`` whose ``bindings:`` and sweep switches
      are used: ``$NOVAFABRIC_HOME/registries/<r>/`` when it exists, else the legacy
      ``./.novafabric/registries/<r>/`` under the working directory (logged), else the
      canonical path (where a new file belongs; it need not exist).
    * ``policies`` — every existing policy copy, including the swept capsule base's
      ``<capsule_dir>/../registries/<r>/``; ``deletion_mode: prohibited`` in any of
      them blocks a purge (fail closed, like ``nova capsule delete``).
    * ``worm_dbs`` — ``--worm-db`` when given, else every ``worm.db`` entry in the
      same locations; a lock in any of them holds the item, and one that cannot be
      read refuses the command (fail closed, :mod:`novafabric.retention.worm_state`).
    * ``worm_required`` — ``--worm-db`` when given: it must exist.
    """

    policy: Path
    policies: tuple[Path, ...]
    worm_dbs: tuple[Path, ...]
    worm_required: tuple[Path, ...] = ()


def _resolve_registry_files(
    registry: str, locations: HoldLocations, worm_db: Optional[Path]  # noqa: UP045
) -> _RegistryFiles:
    from novafabric.retention.holds import InvalidRegistryNameError

    try:
        policy = preferred_registry_file(registry, RETENTION_POLICY_FILENAME)
        policies = tuple(retention_policy_paths(registry, extra_roots=locations))
        worm_dbs, worm_required = _discover_worm_dbs(registry, locations, worm_db)
        if worm_db is None:
            canonical_worm = canonical_registry_file(registry, WORM_DB_FILENAME)
            for path in worm_dbs:
                if path != canonical_worm:
                    warn_legacy_registry_file(path, canonical_worm, used=True)
    except InvalidRegistryNameError as exc:
        err_console.print(f"[red]✗[/red] {escape(exc)}")
        raise typer.Exit(code=1) from exc
    except RegistryStateUnreadableError as exc:
        _refuse(f"{POLICY_UNAVAILABLE}: {exc}")
    except WormStateUnavailableError as exc:
        _refuse(str(exc))
    return _RegistryFiles(
        policy=policy, policies=policies, worm_dbs=worm_dbs, worm_required=worm_required
    )


def _refuse(message: str) -> NoReturn:
    """Print a fail-closed refusal and exit 1 before anything is acted on."""
    err_console.print(
        f"[red]✗[/red] {escape(message)}\n"
        "  Nothing was planned or applied. Repair or restore the file "
        "(docs/ops/backup-restore.md, 'Unreadable WORM or retention-policy files').",
        soft_wrap=True,
    )
    raise typer.Exit(code=1)


def _discover_worm_dbs(
    registry: str, locations: HoldLocations, worm_db: Optional[Path]  # noqa: UP045
) -> tuple[tuple[Path, ...], tuple[Path, ...]]:
    """``(worm_dbs, required)``: ``--worm-db`` alone (and required), else every entry.

    Raises:
        WormStateUnavailableError: a registry location cannot be examined.
    """
    if worm_db is not None:
        return (worm_db,), (worm_db,)
    return tuple(worm_db_paths(registry, extra_roots=locations)), ()


def _shred_worm_locks(
    locations: HoldLocations, worm_db: Optional[Path]  # noqa: UP045
) -> dict[str, datetime]:
    """The WORM locks of **every** registry, and those of ``--worm-db``.

    A capsule belongs to no registry, and a crypto-shred erases like a purge does.

    Raises:
        WormStateUnavailableError: a database or location cannot be read.
    """
    return read_worm_locks(
        worm_db_paths(extra_roots=locations), required=() if worm_db is None else (worm_db,)
    )


def _worm_refusal(exc: WormStateUnavailableError) -> str:
    return f"{exc.code}: {exc.path}: {exc.reason}"


def _default_capsule_dir() -> Path:
    """Where ``nova capture`` writes: ``$NOVAFABRIC_CAPSULE_DIR``, else ``<home>/capsules``."""
    return _nf_paths.default_capsule_dir()


def _nova_home() -> Path:
    return _nf_paths.nova_home()


def _leftover_advice(
    capsule_dir: Path, tomb: Path, registry: str, given_dir: Path | None
) -> str:
    """What to do about *tomb*: name ``nova capsule delete`` only where it can finish it."""
    from novafabric.server.capsule_delete import computed_age_days, resumable_run_id

    run_id = resumable_run_id(capsule_dir, tomb)
    if run_id is None:
        return (
            "No command can finish it: check what it holds, then restore or remove "
            "the directory by hand."
        )
    # Without it the command counts the age as 0 and any retention window refuses;
    # it uses the smaller of this and the manifest's age, so it cannot shorten one.
    age = computed_age_days(tomb)
    command = nova_command(
        "nova capsule delete",
        run_id,
        options=[
            ("--registry", registry),
            ("--capsule-dir", str(given_dir)) if given_dir is not None else None,
            ("--age-days", str(age)) if age is not None else None,
        ],
    )
    return f"Finish it with `{command}`, or remove the directory once you are sure."


def _pii_pepper() -> bytes | None:
    """``NOVA_PII_PEPPER`` (ADR-0314): resolves a capsule's subject HMAC to its DEK."""
    raw = os.environ.get("NOVA_PII_PEPPER", "")
    return raw.encode("utf-8") if raw else None


def _read_active_hold_ids(
    registry: Optional[str], locations: HoldLocations  # noqa: UP045
) -> list[str]:
    """Active holds on *registry* (``None``: any registry) from the one legal-hold store.

    Same store ``nova hold`` and ``POST /api/holds`` write
    (:mod:`novafabric.retention.holds`), plus the pre-unification locations —
    ``./.novafabric/registries`` and the swept capsule base's
    ``<capsule_dir>/../registries`` (*locations*) — so a hold placed on either
    surface stops the sweep. A damaged ledger line counts as a hold (fail closed).
    """
    from novafabric.retention.holds import InvalidRegistryNameError, active_hold_ids

    try:
        return active_hold_ids(registry, extra_roots=locations)
    except InvalidRegistryNameError as exc:
        err_console.print(f"[red]✗[/red] {escape(exc)}")
        raise typer.Exit(code=1) from exc


def _apply_time_hold_check(
    registry: str,
    locations: HoldLocations,
    worm_db: Optional[Path],  # noqa: UP045
    policy_changed: Callable[[], Optional[str]],  # noqa: UP045
) -> Callable[[PlannedDecision], Optional[str]]:  # noqa: UP045
    """Re-read holds, WORM locks and ``deletion_mode`` right before each action (ADR-0134 D4).

    The plan was built from a snapshot; the confirmation prompt and the sweep
    itself take time, and a hold placed meanwhile must still win. ``worm.db``
    locations are re-discovered too, so a database that appeared, was emptied or
    became unreadable since planning is seen: an unreadable one skips the item as
    ``worm_state_unavailable`` (fail closed). Before a ``purge`` every policy copy
    is re-read as well, so ``deletion_mode: prohibited`` set since planning skips
    the item as ``deletion_prohibited``, and a copy that became unreadable or
    invalid skips it as ``retention_policy_unavailable`` (the plan applies the
    same rule, :func:`_read_deletion_rules`). *locations* are the ones the plan was
    read from: storage that has gone away since then holds every item left.

    Before a ``purge`` or ``expire-metadata``, *policy_changed* (see
    :func:`_policy_change_check`) is asked for what the plan read in the bindings,
    and the capsule is read again. A ``crypto-shred`` has its own checks: the
    second plan and :func:`_shred_time_check`.
    """
    from novafabric.retention.holds import active_hold_ids

    def check(decision: PlannedDecision) -> Optional[str]:  # noqa: UP045
        # What erases is stopped by the holds and locks of every registry. For a purge the
        # executor adds the other registries' locks (the checks of the delete paths).
        expires = decision.action is RetentionAction.EXPIRE_METADATA
        ids = active_hold_ids(registry if expires else None, extra_roots=locations)
        if ids:
            return f"legal_hold_active: {', '.join(ids)}"
        try:
            if decision.action is RetentionAction.CRYPTO_SHRED:
                locks = _shred_worm_locks(locations, worm_db)
            else:
                paths, required = _discover_worm_dbs(registry, locations, worm_db)
                locks = read_worm_locks(paths, required=required)
        except WormStateUnavailableError as exc:
            return _worm_refusal(exc)
        item = decision.item
        lock = worm_hold(locks, item.item_id, item.path, now=datetime.now(tz=timezone.utc))
        if lock is not None:
            return lock.reason(item.item_id)
        if decision.action is RetentionAction.CRYPTO_SHRED:
            return None
        if decision.action is RetentionAction.PURGE:
            refused = _purge_refused_now(registry, locations, decision.item.created_at)
            if refused is not None:
                return refused
        changed = policy_changed()
        if changed is None and changed_since_planned(decision.item):
            changed = NO_LONGER_DUE
        return changed

    return check


def _policy_texts(registry: str, locations: HoldLocations) -> list[tuple[Path, str]]:
    """Every copy of the registry's retention policy, as it reads now.

    Raises:
        RegistryStateUnreadableError, OSError, ValueError: a copy cannot be looked for
            or read.
    """
    paths = retention_policy_paths(registry, extra_roots=locations)
    return [(path, read_policy_text(path)) for path in paths]


def _policy_change_check(
    registry: str, locations: HoldLocations
) -> Callable[[], Optional[str]]:  # noqa: UP045
    """Why the policy stops what a sweep has not destroyed yet, or None.

    A binding added or changed while the sweep runs can hold an item, or cover it for
    longer, and only a new plan can say which. So any change of a policy copy since this
    call stops everything that is left, as does a copy that cannot be read. Make it
    before the plan it guards.
    """
    try:
        planned: Optional[list[tuple[Path, str]]] = _policy_texts(registry, locations)  # noqa: UP045
    except (RegistryStateUnreadableError, OSError, ValueError):
        planned = None  # never equal: the plan after this refuses such a policy

    def changed() -> Optional[str]:  # noqa: UP045
        try:
            if _policy_texts(registry, locations) == planned:
                return None
        except Exception as exc:  # noqa: BLE001 — fail closed, never destroy on doubt
            return f"{POLICY_UNAVAILABLE}: {exc}"
        return "retention_policy_changed: run the command again to plan with the policy as it is"

    return changed


def _shred_time_check(
    registry: str, locations: HoldLocations, worm_db: Optional[Path]  # noqa: UP045
) -> Callable[[list[PlannedDecision]], dict[str, str]]:
    """The last look before a key is destroyed: the WORM locks, then the policy.

    See :func:`_policy_change_check`: make this before the plan it guards, too.
    """
    locked = _shred_time_lock_check(locations, worm_db)
    changed = _policy_change_check(registry, locations)

    def check(decisions: list[PlannedDecision]) -> dict[str, str]:
        held = locked(decisions)
        if held:
            return held
        why = changed()
        return {} if why is None else {d.item.item_id: why for d in decisions}

    return check


#: How often the locks may change under the last look before it gives up.
_LOCK_READS = 5


def _shred_time_lock_check(
    locations: HoldLocations, worm_db: Optional[Path]  # noqa: UP045
) -> Callable[[list[PlannedDecision]], dict[str, str]]:
    """The WORM locks on all capsules of a subject, right before its key is destroyed.

    Judging many capsules takes a while (a manifest each, when a lock is active), and a
    lock may land on one already judged. So the locks are read again at the end, and the
    capsules are free only when these are the locks they were judged by. The legal holds
    are not read here: the executor reads those of every registry after this.
    """

    def check(decisions: list[PlannedDecision]) -> dict[str, str]:
        why = f"hold_check_failed: the WORM locks changed {_LOCK_READS} times in a row"
        try:
            locks = _shred_worm_locks(locations, worm_db)
            for _ in range(_LOCK_READS):
                now = datetime.now(tz=timezone.utc)
                held = {}
                for item in (d.item for d in decisions):
                    lock = worm_hold(locks, item.item_id, item.path, now=now)
                    if lock is not None:
                        held[item.item_id] = lock.reason(item.item_id)
                if held:
                    return held
                judged_by, locks = locks, _shred_worm_locks(locations, worm_db)
                if locks == judged_by:
                    return {}
        except WormStateUnavailableError as exc:
            why = _worm_refusal(exc)
        except Exception as exc:  # noqa: BLE001 — fail closed, never destroy on doubt
            why = f"hold_check_failed: {exc}"
        return {d.item.item_id: why for d in decisions}

    return check


def _purge_refused_now(
    registry: str, locations: HoldLocations, created_at: datetime
) -> Optional[str]:  # noqa: UP045
    """Why a purge must not run now per the policy files as they are now, or None.

    Every copy is re-discovered and re-read: ``prohibited`` or an unexpired
    ``retention_days`` window in any one wins, and a copy that cannot be listed,
    read or validated fails closed.
    """
    try:
        policies = retention_policy_paths(registry, extra_roots=locations)
    except RegistryStateUnreadableError as exc:
        return f"{POLICY_UNAVAILABLE}: {exc}"
    for path in policies:
        try:
            policy = RetentionPolicy.from_yaml(path)
        except (OSError, ValueError, ValidationError, yaml.YAMLError, RecursionError) as exc:
            return f"{POLICY_UNAVAILABLE}: {path}: {type(exc).__name__}"
        if policy.deletion_mode == "prohibited":
            return "deletion_prohibited"
        if within_retention(created_at, policy.retention_days, datetime.now(tz=timezone.utc)):
            return "retention_window"
    return None


def _read_deletion_rules(policies: tuple[Path, ...]) -> tuple[str, int]:
    """``(deletion_mode, retention_days)`` over every policy copy: the strictest wins.

    ``prohibited`` if any copy says so, else ``defensible``; the longest
    ``retention_days`` (fail closed).

    A copy that cannot be read or validated may be the one saying ``prohibited``,
    so it refuses the command (:data:`POLICY_UNAVAILABLE`).
    """
    modes: set[str] = set()
    days = 0
    for path in policies:
        try:
            policy = RetentionPolicy.from_yaml(path)
            modes.add(policy.deletion_mode)
            days = max(days, policy.retention_days)
        except (OSError, ValueError, ValidationError, yaml.YAMLError, RecursionError) as exc:
            _refuse(
                f"{POLICY_UNAVAILABLE}: retention policy {path} is unreadable or invalid: {exc}"
            )
    return ("prohibited" if "prohibited" in modes else "defensible"), days


def _read_worm_locks(files: _RegistryFiles) -> dict[str, datetime]:
    """Every WORM lock across the sweep's databases; refuses if one cannot be read."""
    try:
        return read_worm_locks(files.worm_dbs, required=files.worm_required)
    except WormStateUnavailableError as exc:
        _refuse(str(exc))


def _load_bindings_or_exit(policy: Path) -> list[RetentionBinding]:
    try:
        return load_bindings(policy)
    except RetentionPolicyFileError as exc:  # a FIFO, device or oversized entry
        _refuse(f"{POLICY_UNAVAILABLE}: retention policy {policy} cannot be read: {exc}")
    except ValueError as exc:
        # The ValidationError text quotes the file's own values: never Rich markup.
        err_console.print(f"[red]✗[/red] {escape(str(exc))}", soft_wrap=True)
        raise typer.Exit(code=1) from exc
    except (OSError, yaml.YAMLError, RecursionError) as exc:
        _refuse(f"{POLICY_UNAVAILABLE}: retention policy {policy} cannot be read: {exc}")


def _load_options_or_exit(policy: Path) -> SweepOptions:
    try:
        return load_sweep_options(policy)
    except RetentionPolicyFileError as exc:  # a FIFO, device or oversized entry
        _refuse(f"{POLICY_UNAVAILABLE}: retention policy {policy} cannot be read: {exc}")
    except ValueError as exc:
        err_console.print(f"[red]✗[/red] {escape(str(exc))}", soft_wrap=True)
        raise typer.Exit(code=1) from exc
    except (OSError, yaml.YAMLError, RecursionError) as exc:
        _refuse(f"{POLICY_UNAVAILABLE}: retention policy {policy} cannot be read: {exc}")


@dataclass(frozen=True)
class _Sweep:
    """One sweep's ground truth, split by what ``apply`` may act on."""

    plan: list[PlannedDecision]
    bindings: list[RetentionBinding]
    items: list[SweepItem]
    options: SweepOptions
    acted: list[PlannedDecision]
    excluded: list[PlannedDecision]
    files: _RegistryFiles
    #: Where the holds, locks and policies may lie; kept so that apply notices a loss.
    locations: HoldLocations
    #: Capsule dirs whose manifest could not be read (crypto-shred refuses).
    unreadable: tuple[UnreadableCapsule, ...] = ()
    #: Rows of ``dek.db`` that make apply record a crypto-shred as ``error``: of any subject,
    #: and of their own only.
    unreadable_keys: tuple[int, int] = (0, 0)

    @property
    def capture_capsules(self) -> int:
        return sum(1 for i in self.items if i.manifest == MANIFEST_YAML)

    def inventory(self) -> CapsuleInventory:
        return CapsuleInventory(self.items, list(self.unreadable))

    def in_scope(self, item: SweepItem) -> bool:
        return self.options.include_capture_capsules or item.manifest != MANIFEST_YAML

    def notice(self, registry: str) -> str | None:
        if self.options.include_capture_capsules:
            return None
        return capture_exclusion_notice(
            self.capture_capsules, len(self.excluded), self.files.policy
        )

    def unknown_subjects(self) -> dict[str, list[str] | int]:
        """Every capsule whose subjects are unknown, in full (the JSON output)."""
        return unknown_subjects(self.unreadable, self.items, sum(self.unreadable_keys))

    def names(self) -> set[str]:
        """The directory names of all capsules that were found, readable or not."""
        paths = [item.path for item in self.items] + [u.path for u in self.unreadable]
        return {path.name for path in paths if path is not None}

    def blocking(self) -> list[str]:
        """The directories of :attr:`unreadable`: a skip reason says where to look.

        One without a manifest is no capsule to any other command.
        """
        return sorted(str(u.path.absolute()) for u in self.unreadable)

    def preview(
        self, registry: str, plan: list[PlannedDecision], retention_months: int | None = None
    ) -> list[RetentionActionRecord]:
        """Dry-run *plan* over apply's own inventory: shows the skips apply would make.

        The excluded items are shown as if the policy included them: beside the others,
        which are then as due as they are.
        """
        excluded = plan is self.excluded
        executor = SweepExecutor(
            registry=registry,
            principal="dry-run",
            audit_log=None,
            hold_roots=self.locations,
            pepper=_pii_pepper(),
            read_keys=_subject_keys,
            retention_months=retention_months,
        )
        records = executor.execute(
            self.plan if excluded else plan,
            dry_run=True, inventory=self.items, unreadable=self.blocking(),
        )
        if not excluded:
            _say_keys_unreadable(executor)
            return records
        shown = {d.item.item_id for d in plan}
        return [r for r in records if r.item_id in shown]


def _shreds_a_key(sweep: _Sweep) -> bool:
    return any(
        d.decision is Decision.DUE and d.action is RetentionAction.CRYPTO_SHRED
        for d in sweep.acted
    )


def _unreadable_keys(acted: list[PlannedDecision]) -> tuple[int, int]:
    """:func:`count_unreadable_rows`, when a crypto-shred of a subject is due in *acted*."""
    if not any(
        d.decision is Decision.DUE and d.action is RetentionAction.CRYPTO_SHRED
        and (d.item.pii_subject_id is not None or d.item.pii_subject_refs)
        for d in acted
    ):
        return 0, 0
    try:
        return count_unreadable_rows(_nova_home() / "dek.db")
    except (DatabaseUnusableError, OSError, sqlite3.Error) as exc:
        typer.echo(
            f"Warning: cannot read {_nova_home() / 'dek.db'} ({exc}); while that is so, apply "
            "destroys no key.",
            err=True,
        )
        return 0, 0


def _subject_keys() -> list[DataSubjectDEK] | None:
    """The keys of ``dek.db``, without writing it; ``None`` when it is there and cannot be read."""
    try:
        return read_keys_without_writing(_nova_home() / "dek.db")
    except FileNotFoundError:
        return []
    except (StoredRecordError, OSError, sqlite3.Error):
        return None


def _say_keys_unreadable(executor: SweepExecutor) -> None:
    if executor.keys_unreadable:
        typer.echo(
            f"Warning: cannot read the keys of {_nova_home() / 'dek.db'} without writing it, so "
            "this preview cannot tell whether a capsule that stays holds text of a subject; such "
            "a crypto-shred is shown skipped (inventory_incomplete). apply reads the store and "
            "decides.",
            err=True,
        )


def _shreds_to_record() -> bool:
    """Whether an earlier run destroyed a key and did not record it. Warns when unknown.

    A run that destroys no key does not depend on the key store, so it goes on.
    """
    try:
        return has_unrecorded_erasures(_nova_home() / "dek.db")
    except (DatabaseUnusableError, OSError, sqlite3.Error) as exc:
        typer.echo(
            f"Warning: cannot read {_nova_home() / 'dek.db'} ({exc}); if an earlier run "
            "destroyed a key and did not record it, that is still not on record.",
            err=True,
        )
        return False


def _say_what_is_not_checked(sweep: _Sweep, capsule_dir: Path) -> None:
    """Name, on stderr, the capsules a due crypto-shred does not look at.

    They are not looked for: two stores that hold capsules of one subject, each swept on
    its own, would keep the key for each other for ever.
    """
    if _shreds_a_key(sweep):
        typer.echo(
            f"Note: only capsules directly in {capsule_dir} are checked for a subject whose "
            f"key is to be destroyed. The key is shared by all of the subject's capsules in "
            f"{_nova_home()}: one in another store, or in a deeper folder, is not seen, and "
            "its encrypted text can no longer be read.",
            err=True,
        )
    anybodys, own = sweep.unreadable_keys
    if anybodys:
        typer.echo(
            f"Warning: {anybodys} row(s) of {_nova_home() / 'dek.db'} cannot be read, and may be "
            "keys of any subject. Until they are repaired, apply records every crypto-shred of "
            "a capsule that names a subject as error, destroys no key for it, and exits 1 "
            f"(see {DAMAGED_KEY_DOC}).",
            err=True,
        )
    if own:
        typer.echo(
            f"Warning: {own} key(s) in {_nova_home() / 'dek.db'} are damaged. If a due "
            "crypto-shred is of such a subject, apply records it as error and exits 1 "
            f"(see {DAMAGED_KEY_DOC}).",
            err=True,
        )


def _unknown_subjects_note(sweep: _Sweep) -> str | None:
    """One line naming (at most 20) capsules that make apply refuse every crypto-shred."""
    shreds = any(b.action is RetentionAction.CRYPTO_SHRED for b in sweep.bindings)
    if not sweep.unreadable or not shreds:
        return None
    return (
        f"{len(sweep.unreadable)} capsule(s) could not be read; no crypto-shred destroys a "
        "key until they are repaired or removed: "
        + bounded_names(sweep.blocking())
    )


def _build_plan(
    registry: str,
    capsule_dir: Path,
    worm_db: Optional[Path],  # noqa: UP045
    action_filter: Optional[str],  # noqa: UP045
    *,
    include_sealed: bool = False,
    locations: HoldLocations | None = None,
) -> _Sweep:
    """Read policy, holds, locks and capsules, and plan the sweep.

    *locations*: ones made before this call, so that what a caller read from them, or
    an earlier plan did, is checked against the same places.
    """
    # Before anything else is read: what goes away from here on refuses.
    if locations is None:
        locations = HoldLocations(capsule_dir)
    files = _resolve_registry_files(registry, locations, worm_db)
    bindings = _load_bindings_or_exit(files.policy)
    options = _load_options_or_exit(files.policy)
    if action_filter is not None:
        try:
            wanted = RetentionAction(action_filter)
        except ValueError as exc:
            err_console.print(
                f"[red]✗[/red] unknown action {escape(repr(action_filter))}; "
                "expected expire-metadata | purge | crypto-shred"
            )
            raise typer.Exit(code=1) from exc
        # A hold binding of another action still holds what it matches.
        bindings = [b for b in bindings if b.action is wanted or b.legal_hold]
    inventory = scan_capsules(capsule_dir)
    items = inventory.items
    hold_ids = _read_active_hold_ids(registry, locations)
    purge_hold_ids = _read_active_hold_ids(None, locations)
    deletion_mode, retention_days = _read_deletion_rules(files.policies)
    shred_locks, shred_refusal = None, None
    if any(b.action is RetentionAction.CRYPTO_SHRED for b in bindings):
        try:
            shred_locks = _shred_worm_locks(locations, worm_db)
        except WormStateUnavailableError as exc:
            shred_refusal = _worm_refusal(exc)
    holds = HoldContext(
        active_hold_ids=hold_ids,
        purge_hold_ids=purge_hold_ids,
        deletion_mode=deletion_mode,  # type: ignore[arg-type]
        retention_days=retention_days,
        worm_locks=_read_worm_locks(files),
        shred_worm_locks=shred_locks,
        shred_worm_refusal=shred_refusal,
    )
    plan = plan_sweep(items, bindings, holds, include_sealed=include_sealed)
    acted, excluded = split_by_scope(plan, options)
    return _Sweep(
        plan, bindings, items, options, acted, excluded, files, locations,
        tuple(inventory.unreadable), _unreadable_keys(acted),
    )


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------


def _records_table(records: list[RetentionActionRecord], title: str) -> Table:
    table = Table(title=escape(title))  # names the registry
    table.add_column("item")
    table.add_column("binding")
    table.add_column("action")
    table.add_column("due at")
    table.add_column("outcome")
    table.add_column("reason")
    for r in records:
        # Item ids and reasons carry capsule-controlled text (an identity_mismatch
        # reason quotes the manifest's run_id): printed literally, never as markup.
        table.add_row(
            escape(r.item_id),
            escape(r.binding_id),
            r.action.value,
            r.due_at.isoformat(),
            r.outcome.value,
            escape(r.reason or ""),
        )
    return table


#: ``apply`` erased, but a configured store was not cleared. Distinct from 1
#: (failure) and typer's 2 (usage).
EXIT_INCOMPLETE = 4


def _left_behind(records: list[RetentionActionRecord]) -> list[str]:
    return sorted({store for r in records for store in r.not_erased or ()})


def _nothing_to_check(sweep: _Sweep) -> list[str]:
    """What the sweep could not check, so "nothing due" does not read as checked."""
    lines: list[str] = []
    if not sweep.bindings:
        there = "lists none for this run" if sweep.files.policy.exists() else "does not exist"
        lines.append(f"there is no retention binding to apply: {sweep.files.policy} {there}")
    if sweep.unreadable:
        lines.append(f"{len(sweep.unreadable)} capsule(s) could not be read and are not swept")
    return lines


def _emit_records(
    records: list[RetentionActionRecord],
    *,
    registry: str,
    mode: str,
    json_out: bool,
    sweep: _Sweep,
    excluded: list[RetentionActionRecord],
    late: list[RetentionActionRecord] | None = None,
) -> None:
    """Print the sweep result; *excluded* are capture capsules apply does not act on.

    *excluded* are previewed (never applied) so the operator sees what opting in
    with ``include_capture_capsules: true`` would do to them. *late* are shreds of an
    earlier run that this one put on record: what they did not clear counts too.
    """
    if any(r.reason == "pii_pepper_unavailable" for r in records):  # a table cuts it
        typer.echo(
            "Note: NOVA_PII_PEPPER is not set. A crypto-shred is skipped where it is needed to "
            "tell which subject a capsule names (pii_pepper_unavailable).",
            err=True,
        )
    if any((r.reason or "").startswith("inventory_incomplete") for r in records):
        typer.echo(
            "Note: a capsule that cannot be examined can stop the crypto-shred of any subject "
            "(inventory_incomplete), not only its own. Repair each named capsule, or delete or "
            "purge it, then run again; --json lists them under unknown_subjects.",
            err=True,
        )
    notice = sweep.notice(registry)
    unchecked = _nothing_to_check(sweep)
    if json_out:
        payload = plan_record(
            registry, mode, records, excluded, sweep.options, sweep.capture_capsules,
            notice, sweep.unknown_subjects(),
        )
        if left := _left_behind([*records, *(late or [])]):
            payload["not_erased"] = left
        typer.echo(json.dumps(payload, indent=2))
        for line in unchecked:
            typer.echo(f"Warning: {line}", err=True)
        return
    for line in unchecked:
        console.print(f"[yellow]Warning:[/yellow] {escape(line)}", soft_wrap=True)
    if not records:
        console.print("[green]Nothing due:[/green] no binding matches a due item.")
    else:
        console.print(
            _records_table(records, f"Retention sweep ({mode}) — registry '{registry}'")
        )
    if excluded:
        console.print(
            _records_table(
                excluded,
                "Capture capsules (capsule.yaml) NOT acted on by apply — "
                "shown as they would be swept with include_capture_capsules: true",
            )
        )
    if notice is not None:
        console.print(f"[yellow]Note:[/yellow] {escape(notice)}")
    unknown_note = _unknown_subjects_note(sweep)
    if unknown_note is not None:
        console.print(f"[yellow]Note:[/yellow] {escape(unknown_note)}", soft_wrap=True)


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


@app.command("plan")
def plan_cmd(
    registry: str = typer.Option(..., "--registry", "-r", help="Registry name"),
    capsule_dir: Optional[Path] = typer.Option(  # noqa: UP045
        None,
        "--capsule-dir",
        help="Capsule directory to sweep (default: where `nova capture` writes — "
        "$NOVAFABRIC_CAPSULE_DIR, else $NOVAFABRIC_HOME/capsules).",
    ),
    worm_db: Optional[Path] = typer.Option(  # noqa: UP045
        None,
        "--worm-db",
        help=_WORM_DB_HELP,
    ),
    action: Optional[str] = typer.Option(  # noqa: UP045
        None, "--action", help="Only consider bindings with this action."
    ),
    json_out: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Dry-run: list what WOULD be affected by the retention bindings. Touches nothing.

    Identical due-computation code path as `nova retention apply` (ADR-0134 D3).
    A crypto-shred apply would refuse because a capsule's subjects are unknown, or
    because a capsule that stays needs the key, is shown `skipped` with apply's
    reason. A key in dek.db that cannot be read stops every crypto-shred of a
    subject: stderr says so.

    Scope: one registry's bindings over one capsule directory. A crypto-shred
    checks only the capsules directly in it; the key is shared with every other
    store of the home, and capsules there or in a deeper folder are not seen.

    \b
    Examples:
      nova retention plan --registry my-registry
      nova retention plan --registry my-registry --json
    """
    require_directory(capsule_dir, "--capsule-dir", must_exist=True)
    require_local_path(worm_db, "--worm-db")
    resolved_dir = capsule_dir if capsule_dir is not None else _default_capsule_dir()
    sweep = _build_plan(registry, resolved_dir, worm_db, action)
    _say_what_is_not_checked(sweep, resolved_dir)
    records = sweep.preview(registry, sweep.acted)
    excluded = sweep.preview(registry, sweep.excluded)
    _emit_records(
        records, registry=registry, mode="dry-run", json_out=json_out,
        sweep=sweep, excluded=excluded,
    )


@app.command("apply")
def apply_cmd(
    registry: str = typer.Option(..., "--registry", "-r", help="Registry name"),
    capsule_dir: Optional[Path] = typer.Option(  # noqa: UP045
        None,
        "--capsule-dir",
        help="Capsule directory to sweep (default: where `nova capture` writes — "
        "$NOVAFABRIC_CAPSULE_DIR, else $NOVAFABRIC_HOME/capsules).",
    ),
    worm_db: Optional[Path] = typer.Option(  # noqa: UP045
        None,
        "--worm-db",
        help=_WORM_DB_HELP,
    ),
    action: Optional[str] = typer.Option(  # noqa: UP045
        None, "--action", help="Only consider bindings with this action."
    ),
    limit: Optional[int] = typer.Option(  # noqa: UP045
        None, "--limit", min=1, help="Bound the number of applied actions this pass."
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Preview only: identical due-computation, no action."
    ),
    yes: bool = typer.Option(
        False, "--yes", "-y", help="Skip the confirmation prompt (for cron/CI)."
    ),
    principal: str = typer.Option(
        "cli-user", "--principal", help="Acting identity recorded in evidence entries."
    ),
    retention_months: Optional[int] = typer.Option(  # noqa: UP007
        None,
        "--retention-months",
        min=0,
        help="Art.17(3)(b) minimum retention window for crypto-shred (ADR-0069). "
        "Default: NOVA_AI_ACT_RETENTION_MONTHS, else 6.",
    ),
    include_sealed: bool = typer.Option(
        False,
        "--include-sealed",
        help="Let a purge delete NovaSeal-sealed capsules (a .seal/ directory). "
        "Default: they are skipped (sealed_capsule), as `nova capsule delete` "
        "refuses them. On opt-in the audit record keeps the seal_root_digest.",
    ),
    json_out: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Apply due retention actions; every decision is appended to the audit log.

    WORM/legal holds always win: a sweep never purges or shreds a WORM-retained
    capsule before its retention date (recorded `skipped: worm_hold`), and a
    legal hold placed with `nova hold` or through `POST /api/holds` holds every
    item. A lock or hold of any other registry also stops every purge and
    crypto-shred it covers. Both are read again right before each action. So are
    the policy copies: after any change since the run began, the bindings too,
    nothing more is done (`skipped: retention_policy_changed`); run the command
    again. A crypto-shred instead takes a change made at its confirmation prompt
    into a new plan. A purge or expire-metadata reads its capsule again as well
    (`skipped: no_longer_due` when it reads differently). Before a key is
    destroyed, so is any capsule whose directory is new or replaced, or had a
    file added, removed or replaced. New seals and a file written in place are
    not read again for a crypto-shred under way.
    Idempotent and fail-safe: re-runs are no-ops; a per-item failure is
    recorded `error` and the sweep continues.

    A capsule whose manifest run_id is not its directory name is never acted on
    (`skipped: identity_mismatch`). A purge waits for the policy's
    retention_days (`skipped: retention_window`), and a matching binding with
    `legal_hold: true` holds the item (from any registry for a purge or
    crypto-shred). A purge skips a NovaSeal-sealed capsule
    (`skipped: sealed_capsule`) unless --include-sealed; a sealed capsule purged
    on that opt-in records the sealed manifest's `seal_root_digest`.

    Exit code 1: an action failed (outcome `error`, reason `backend_error`), the
    receipt of a crypto-shred could not be written (`receipt_not_written`), a key
    that an earlier run destroyed could not be put on record, an
    item was not acted on because its bindings conflict (`ambiguous_binding`; a
    --dry-run only warns), or an
    earlier delete left capsule data behind (warned with its path). A failed purge
    or leftover delete leaves the data on disk.

    Exit code 4: something was purged, or a crypto-shred destroyed a key, while a
    store that was not cleared is configured or present: a PostgreSQL metadata store
    (a purge clears it only for the tenant in NOVAFABRIC_METADATA_TENANT_ID), a
    PostgreSQL or JanusGraph lineage store (cleared only by a purge with
    NOVAFABRIC_PURGE_SHARED_LINEAGE=1), a KuzuDB file that was busy or refused
    (a crypto-shred clears none, so it names any that is there),
    another lineage backend, NATS JetStream, OpenLineage output, spool segments, or
    a DuckDB or ClickHouse evidence store. The erasure is incomplete; the records
    name each store under `not_erased`. A shred is reported once, by the run that
    destroys the key or is the first to record it: later `already_shredded` records
    name no store. Exit code 0 does not prove that no other host or library code
    kept rows.

    A purge is also refused by what refuses `DELETE /v0/capsules/{run_id}` in any
    registry: a WORM lock, deletion_mode=prohibited, an unexpired retention_days
    window or an unreadable policy or worm.db. It runs through the same delete
    steps: the capsule is moved aside, then erased.

    A purge also removes the run's search, lineage, metadata and query-cache
    rows, then VACUUMs those SQLite databases once. That takes time and free disk
    in proportion to their size; a database in use is reported on stderr. Words
    of purged runs can stay in the search index; only `nova search --reindex
    --all` removes them.

    Capture capsules (capsule.yaml, written by `nova capture` and the adapters)
    are acted on only when retention-policy.yaml sets
    `include_capture_capsules: true`; otherwise they are listed and excluded.

    crypto-shred (experimental) destroys the data subject's DEK: for a capsule
    captured with `nova capture --pii-subject`, the subject is resolved from its
    redaction_manifest.json with NOVA_PII_PEPPER, and the subject's PII becomes
    unreadable in every capsule captured for that subject. Without the pepper
    the item is skipped; a capsule with no subject records `no_dek`. Unknown
    subjects fail closed: an unusable redaction_manifest.json is skipped
    (`redaction_manifest_unreadable`), and no key is destroyed while any capsule
    could not be read (`inventory_incomplete`). A capsule of several subjects is
    skipped (`several_pii_subjects`): use `nova pii erase` for each. Subjects are compared under the
    current pepper only: after it changed, a key that an earlier capsule still
    needs may be destroyed.

    Scope: one registry's bindings over one capsule directory. A crypto-shred
    checks only the capsules directly in it; the key is shared with every other
    store of the home, and capsules there or in a deeper folder are not seen.

    \b
    Examples:
      nova retention apply --registry my-registry --dry-run
      nova retention apply --registry my-registry --yes
      nova retention apply -r my-registry --action crypto-shred --limit 100 --yes
      nova retention apply -r my-registry --action purge --include-sealed --dry-run
    """
    require_directory(capsule_dir, "--capsule-dir", must_exist=True)
    require_local_path(worm_db, "--worm-db")
    resolved_dir = capsule_dir if capsule_dir is not None else _default_capsule_dir()
    locations = HoldLocations(resolved_dir)
    policy_changed = _policy_change_check(registry, locations)  # before the plan it guards
    sweep = _build_plan(
        registry, resolved_dir, worm_db, action,
        include_sealed=include_sealed, locations=locations,
    )
    plan = sweep.acted  # capture capsules only when the policy opts in
    due_count = sum(1 for d in plan if d.decision is Decision.DUE)

    needs_shred = _shreds_a_key(sweep)
    from novafabric.pii.erasure_queue import (
        DEFAULT_RETENTION_MONTHS,
        retention_months_from_env,
        retention_window_notice,
    )

    from_option = retention_months is not None
    if retention_months is None:
        # Read only when a key may be destroyed: a bad value must not stop a sweep
        # that shreds nothing.
        try:
            retention_months = (
                retention_months_from_env() if needs_shred else DEFAULT_RETENTION_MONTHS
            )
        except ValueError as exc:
            err_console.print(f"[red]✗[/red] {escape(str(exc))}")
            raise typer.Exit(code=1) from exc
    if needs_shred:  # before the question: the answer may destroy a key
        typer.echo(
            retention_window_notice(retention_months, from_option=from_option), err=True
        )
        _say_what_is_not_checked(sweep, resolved_dir)

    if not dry_run and due_count > 0 and not yes:
        console.print(
            f"[yellow]{escape(due_count)} due item(s)[/yellow] would be acted on "
            f"({escape(len(plan) - due_count)} held/errored). "
            "Run with --dry-run to preview."
        )
        if not typer.confirm(f"Apply {due_count} retention action(s)?"):
            err_console.print("[red]Aborted:[/red] no action taken.")
            raise typer.Exit(code=1)

    dek_store: DEKStore | None = None
    marks: dict[str, tuple[int, ...]] = {}
    shred_unrecorded = False  # a key is gone, and this run cannot put that on record either
    last_look = None  # asked only before a key is destroyed
    if not dry_run and needs_shred:
        # The question can wait for hours, and a key destroyed is destroyed for good: only
        # what is due by everything as it is now, too. A capsule that is not keeps the key.
        with suppress(OSError):  # without marks every capsule is read again before each key
            marks = folder_marks(resolved_dir)  # first: what changes from here on is seen
        last_look = _shred_time_check(registry, sweep.locations, worm_db)  # before the plan
        again = _build_plan(
            registry, resolved_dir, worm_db, action,
            include_sealed=include_sealed, locations=sweep.locations,
        )
        plan = shreds_due_in_both(plan, again.acted)
        sweep = replace(
            sweep,
            items=again.items,
            unreadable=tuple(unreadable_since(sweep.inventory(), again.inventory())),
        )
        dek_store = open_dek_store(_nova_home())
    elif not dry_run and _shreds_to_record():
        # No key is due, but an earlier run destroyed one and could not say so.
        try:
            dek_store = open_dek_store(_nova_home())
        except (SealedCapsuleError, DatabaseUnusableError, OSError, sqlite3.Error) as exc:
            shred_unrecorded = True
            typer.echo(
                "Error: an earlier run destroyed a key and did not record it, and this run "
                f"cannot either: {exc}",
                err=True,
            )
    executor: SweepExecutor | None = None
    names = sweep.names()  # a folder that held no capsule is looked into each time
    known = {name: mark for name, mark in marks.items() if name in names}
    try:
        executor = SweepExecutor(
            registry=registry,
            principal=principal,
            audit_log=None if dry_run else AuditLog(resolve_audit_log_path()),
            dek_store=dek_store,
            receipt_dir=_nova_home() / "evidence" / "erasure",
            retention_months=retention_months,
            hold_check=_apply_time_hold_check(
                registry, sweep.locations, worm_db, policy_changed
            ),
            hold_check_all=last_look,
            late_capsules=lambda: arrived_since(resolved_dir, known, sweep.items),
            hold_roots=sweep.locations,
            pepper=_pii_pepper(),
            include_sealed=include_sealed,
            read_keys=_subject_keys if dry_run else None,  # apply asks the store it opened
        )
        records = executor.execute(
            plan, dry_run=dry_run, limit=limit, inventory=sweep.items,
            unreadable=sweep.blocking(),
        )
    except (SealedCapsuleError, DatabaseUnusableError):
        raise  # main reports these
    except (OSError, sqlite3.Error) as exc:
        _say_key_text_left(executor.key_text_left if executor else [])
        _say_key_copies_left(executor.key_copies_left if executor else [])
        _sweep_stopped(exc, executor.unrecorded if executor else [])
    finally:
        if dek_store is not None:
            dek_store.close()

    _say_keys_unreadable(executor)
    _say_key_text_left(executor.key_text_left)
    _say_key_copies_left(executor.key_copies_left)
    for late in executor.recorded_late:
        typer.echo(
            f"Note: an earlier run destroyed the key of {late.item_id} and did not record it. "
            f"It is on record now ({late.record_id}).",
            err=True,
        )
    if executor.recorded_erasures:
        typer.echo(
            f"Note: {executor.recorded_erasures} earlier erasure(s) of a subject's key were "
            "not in the audit log. They are now.",
            err=True,
        )
    if executor.erasures_left:
        shred_unrecorded = True
        typer.echo(
            f"Error: {executor.erasures_left} earlier erasure(s) of a subject's key are still "
            "not in the audit log. Fix the log and run this command again.",
            err=True,
        )
    if executor.unusable_notes:
        shred_unrecorded = True
        typer.echo(
            "Error: a key was destroyed and there is no record of it, because the note in "
            f"{_nova_home() / 'dek.db'}, table unrecorded_erasures, cannot be used: record_id "
            f"{bounded_names([repr(n[:40]) for n in executor.unusable_notes])}. A restore of an "
            "older backup can bring that key back and report no problem. Repair the row; delete "
            "it only when you know whose key it was.",
            err=True,
        )
    if executor.receipts_missing:
        shred_unrecorded = True
        typer.echo(
            "Error: the key is destroyed, but the receipt of "
            f"{bounded_names(executor.receipts_missing)} could not be written. Until it is, a "
            "restore of an older backup fails. Free or repair "
            f"{_nova_home() / 'evidence' / 'erasure'} and run this command again: it writes "
            "the receipt.",
            err=True,
        )

    from novafabric.server.capsule_delete import leftover_tombstones

    # The sweep cannot see these, so say that they were not erased.
    leftovers = leftover_tombstones(resolved_dir)
    for tomb in leftovers:
        typer.echo(
            f"Warning: a delete did not finish; capsule data is still at {tomb}. "
            + _leftover_advice(resolved_dir, tomb, registry, capsule_dir),
            err=True,
        )
    from novafabric.retention.derived import scrub_advice  # noqa: PLC0415

    for failure in executor.scrub_failures:
        typer.echo(
            f"Warning: deleted text may remain in {failure}. "
            f"Stop what is using the database, then {scrub_advice(failure)}.",
            err=True,
        )
    excluded = sweep.preview(registry, sweep.excluded, retention_months)
    mode = "dry-run" if dry_run else "apply"
    _emit_records(
        records, registry=registry, mode=mode, json_out=json_out,
        sweep=sweep, excluded=excluded, late=executor.recorded_late,
    )
    left = _left_behind([*records, *executor.recorded_late])
    if not dry_run and not json_out:
        applied = sum(1 for r in records if r.outcome is SweepOutcome.APPLIED)
        console.print(
            f"[green]Sweep complete:[/green] {escape(applied)} applied, "
            f"{escape(len(records) - applied)} skipped/deferred/errored. "
            f"Evidence appended to {escape(resolve_audit_log_path())}."
        )
    if left:
        typer.echo(
            f"Warning: erasure is incomplete: rows may remain in {', '.join(left)}. "
            "Delete them there yourself.",
            err=True,
        )
    # A failed action must fail the cron job, ahead of the "incomplete" code.
    if any(
        r.outcome is SweepOutcome.ERROR and (r.reason or "").startswith("backend_error")
        for r in records
    ):
        typer.echo(
            "Error: a retention action failed; see the records with outcome error.", err=True
        )
        if executor.storage_full:
            typer.echo(DELETE_ADVICE, err=True)
        raise typer.Exit(code=1)
    if shred_unrecorded:  # said above
        if executor.storage_full:
            typer.echo(DELETE_ADVICE, err=True)
        raise typer.Exit(code=1)
    ambiguous = [r.item_id for r in records if r.reason == "ambiguous_binding"]
    if ambiguous:
        typer.echo(
            f"{'Warning' if dry_run else 'Error'}: {len(ambiguous)} item(s) have both a "
            "purge and a crypto-shred binding due (ambiguous_binding); nothing was done "
            "to them. Narrow or disable one binding.",
            err=True,
        )
        if not dry_run:
            raise typer.Exit(code=1)
    if leftovers and not dry_run:
        raise typer.Exit(code=1)
    if left:
        raise typer.Exit(code=EXIT_INCOMPLETE)


def _say_key_text_left(items: list[str]) -> None:
    """The notice of ``nova pii erase``, for the capsules whose key this sweep destroyed."""
    if items:
        typer.echo(
            f"Warning: the key of {bounded_names(items)} is destroyed. {KEY_TEXT_NOTICE}.", err=True
        )


def _say_key_copies_left(items: list[str]) -> None:
    """The capsules whose key files in ``dek-row-backups/`` may still hold."""
    if items:
        typer.echo(
            f"Warning: files in dek-row-backups/ may still hold the key of {bounded_names(items)}. "
            "Check them and delete them.",
            err=True,
        )


def _sweep_stopped(exc: Exception, unrecorded: list[RetentionActionRecord]) -> NoReturn:
    """The sweep ended early: say why, and which entries were lost. Exits 1."""
    typer.echo(
        f"Error: the sweep stopped: {exc}. The audit log {resolve_audit_log_path()} holds "
        "what was done before; the other items were not acted on.",
        err=True,
    )
    for record in unrecorded:
        typer.echo(
            "Error: the audit log did not take this entry. Keep this record of it: "
            + record.model_dump_json(exclude_none=True),
            err=True,
        )
    if caused_by_full_volume(exc):
        typer.echo(DELETE_ADVICE, err=True)
    raise typer.Exit(code=1) from None


@app.command("status")
def status_cmd(
    registry: str = typer.Option(..., "--registry", "-r", help="Registry name"),
    capsule_dir: Optional[Path] = typer.Option(  # noqa: UP045
        None,
        "--capsule-dir",
        help="Capsule directory to sweep (default: where `nova capture` writes — "
        "$NOVAFABRIC_CAPSULE_DIR, else $NOVAFABRIC_HOME/capsules).",
    ),
    worm_db: Optional[Path] = typer.Option(  # noqa: UP045
        None, "--worm-db", help=_WORM_DB_HELP
    ),
    json_out: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Read-only: per binding, how many items are due, held, and the next due date.

    Scope: one registry's bindings over one capsule directory. A crypto-shred
    checks only the capsules directly in it; the key is shared with every other
    store of the home, and capsules there or in a deeper folder are not seen.

    \b
    Examples:
      nova retention status --registry my-registry
      nova retention status --registry my-registry --json
    """
    require_directory(capsule_dir, "--capsule-dir", must_exist=True)
    require_local_path(worm_db, "--worm-db")
    resolved_dir = capsule_dir if capsule_dir is not None else _default_capsule_dir()
    sweep = _build_plan(registry, resolved_dir, worm_db, None)
    now = datetime.now(tz=timezone.utc)
    # Due items apply would refuse (unknown subjects) or defer: the same check, via the preview.
    refused = {
        d.item.item_id
        for d, r in zip(sweep.acted, sweep.preview(registry, sweep.acted), strict=True)
        if d.decision is Decision.DUE
        and r.outcome in (SweepOutcome.SKIPPED, SweepOutcome.DEFERRED)
    }

    rows = status_rows(
        sweep.bindings, sweep.acted, sweep.excluded, sweep.items, sweep.options, refused, now
    )
    notice = sweep.notice(registry)
    for line in _nothing_to_check(sweep):  # stderr: stdout may be the JSON
        typer.echo(f"Warning: {line}", err=True)
    if json_out:
        payload = status_record(
            registry, sweep.options, sweep.capture_capsules, rows, sweep.unknown_subjects()
        )
        typer.echo(json.dumps(payload, indent=2))
        return
    if not rows:
        console.print(f"No enabled retention bindings for registry '{escape(registry)}'.")
        return
    show_excluded = notice is not None
    table = Table(title=f"Retention status — registry '{escape(registry)}'")
    table.add_column("binding")
    table.add_column("action")
    table.add_column("due now")
    table.add_column("held")
    if refused:
        table.add_column("refused")  # due, but apply would skip it
    if show_excluded:
        table.add_column("excluded")  # capture capsules apply does not act on
    table.add_column("next due")
    for row in rows:
        binding_id = escape(row["binding_id"])  # written in the policy file
        cells = [binding_id, str(row["action"]), str(row["due_now"]), str(row["held"])]
        if refused:
            cells.append(str(row["due_now_refused"]))
        if show_excluded:
            cells.append(str(row["excluded_capture_capsules"]))
        table.add_row(*cells, escape(row["next_due_at"] or "-"))
    console.print(table)
    if notice is not None:
        console.print(f"[yellow]Note:[/yellow] {escape(notice)}")
    unknown_note = _unknown_subjects_note(sweep)
    if unknown_note is not None:
        console.print(f"[yellow]Note:[/yellow] {escape(unknown_note)}", soft_wrap=True)


@app.command("explain")
def explain_cmd(
    capsule_id: str = typer.Argument(..., help="Capsule ID to explain"),
    registry: str = typer.Option(..., "--registry", "-r", help="Registry name"),
    capsule_dir: Optional[Path] = typer.Option(  # noqa: UP045
        None,
        "--capsule-dir",
        help="Capsule directory to sweep (default: where `nova capture` writes — "
        "$NOVAFABRIC_CAPSULE_DIR, else $NOVAFABRIC_HOME/capsules).",
    ),
    worm_db: Optional[Path] = typer.Option(  # noqa: UP045
        None, "--worm-db", help=_WORM_DB_HELP
    ),
    json_out: bool = typer.Option(False, "--json", help="Emit JSON."),
) -> None:
    """Read-only: which bindings match this capsule, its due date, and its hold state.

    A binding with `legal_hold: true`, of any registry, that holds the capsule is
    named (experimental). A retention policy that cannot be read is reported as
    unknown.

    Scope: single capsule.

    \b
    Examples:
      nova retention explain <capsule-id> --registry my-registry
    """
    require_local_path(capsule_dir, "--capsule-dir")
    require_local_path(worm_db, "--worm-db")
    resolved_dir = capsule_dir if capsule_dir is not None else _default_capsule_dir()
    locations = HoldLocations(resolved_dir)
    files = _resolve_registry_files(registry, locations, worm_db)
    bindings = _load_bindings_or_exit(files.policy)
    options = _load_options_or_exit(files.policy)
    items = enumerate_capsules(resolved_dir)
    item = next((i for i in items if i.item_id == capsule_id), None)
    if item is None:
        err_console.print(
            f"[red]✗[/red] capsule {escape(repr(capsule_id))} not found in {escape(resolved_dir)}"
        )
        raise typer.Exit(code=1)
    now = datetime.now(tz=timezone.utc)
    locks = _read_worm_locks(files)
    matched = explain_matches(bindings, item, now)
    # What erases is stopped by the holds and locks of every registry.
    erasing = erases(matched)
    if erasing:
        try:
            locks = _shred_worm_locks(locations, worm_db)
        except WormStateUnavailableError as exc:
            _refuse(str(exc))
    lock = worm_hold(locks, capsule_id, item.path, now=now)
    # Only an active lock keeps the capsule; `locks` has the expired dates too.
    locked_until = lock.locked_until if lock is not None else None
    hold_ids = _read_active_hold_ids(None if erasing else registry, locations)
    # A capsule belongs to no registry: the bindings of every registry can hold it.
    declared = declared_binding_holds(extra_roots=locations)
    bound = declared.covering(item)
    payload = explain_record(registry, item, options, hold_ids, locked_until, matched)
    payload["binding_holds"] = [h.as_dict() for h in bound]
    payload["binding_holds_unknown"] = [u.as_dict() for u in declared.unknown]
    if json_out:
        typer.echo(json.dumps(payload, indent=2))
        return
    console.print(
        f"Capsule [bold]{escape(capsule_id)}[/bold] (created "
        f"{escape(item.created_at.isoformat())})"
    )
    if not payload["swept_by_apply"]:
        console.print(
            "  [yellow]Not acted on by `nova retention apply`:[/yellow] capture capsule "
            f"(capsule.yaml); set `include_capture_capsules: true` in {escape(files.policy)}."
        )
    if hold_ids:
        console.print(
            f"  [yellow]Active legal holds:[/yellow] {escape(hold_ids)} — deletion "
            f"blocked"
        )
    for hold in bound:
        console.print(
            f"  [yellow]Held by a retention binding:[/yellow] {escape(hold.hold_id)} "
            "(legal_hold: true) — deletion blocked",
            soft_wrap=True,
            highlight=False,
        )
    for unknown in declared.unknown:
        console.print(
            f"  [yellow]Binding holds unknown[/yellow] (registry '{escape(unknown.registry)}'): "
            f"{escape(unknown.policy)}: {escape(unknown.problem)}. Deletion is refused until "
            "it is repaired.",
            soft_wrap=True,
            highlight=False,
        )
    if locked_until is not None:
        console.print(f"  [yellow]WORM locked until:[/yellow] {escape(locked_until.isoformat())}")
    if lock is not None and lock.run_id is None:
        console.print(f"  {escape(lock.reason(capsule_id))}", soft_wrap=True)
    if item.expired:
        console.print("  Metadata already expired (retention-expired marker present).")
    if not matched:
        console.print("  No enabled binding matches — this capsule is never swept.")
        return
    for m in matched:
        marker = "[red]due now[/red]" if m["due_now"] else "not yet due"
        console.print(
            f"  binding [bold]{escape(m['binding_id'])}[/bold] -> {escape(m['action'])} "
            f"at {escape(m['due_at'])} ({marker})"
        )
