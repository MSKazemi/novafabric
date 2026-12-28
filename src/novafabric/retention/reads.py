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
"""What ``nova retention status|explain|plan --json`` print, and a bounded way to it.

The record builders are used by the command and by the console's read operations, so
the two cannot say different things. :func:`read_sweep` and :func:`read_capsule` are the
console's way to the same ground truth: they write nothing, check the caller's deadline
for every file and capsule, and refuse, with a sentence that names no path, what they
cannot read completely. A hold, lock or policy that could not be read is never "none".
"""

from __future__ import annotations

import os
import sqlite3
import stat
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from novafabric.retention.holds import (
    HOLDS_FILENAME,
    RETENTION_POLICY_FILENAME,
    WORM_DB_FILENAME,
    HoldLocations,
    HoldStoreError,
    active_hold_ids,
    hold_roots,
    preferred_registry_file,
    retention_policy_paths,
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
from novafabric.retention.sweep import (
    MANIFEST_JSON,
    MANIFEST_YAML,
    REDACTION_MANIFEST,
    SEALED_MANIFEST,
    CapsuleInventory,
    HoldContext,
    UnreadableCapsule,
    load_bindings,
    load_sweep_options,
    matches,
    plan_sweep,
    scan_capsules,
    split_by_scope,
)
from novafabric.retention.windows import compute_due_at
from novafabric.retention.worm_state import (
    WORM_STATE_UNAVAILABLE,
    WormStateUnavailableError,
    read_worm_locks,
    worm_db_paths,
    worm_hold,
)
from novafabric.storage._retention import RetentionPolicy

#: The version of the three records.
SCHEMA_VERSION = "0.1.0"

#: The most entries of a capsule directory that a bounded sweep reads.
MAX_CAPSULES = 10_000
#: The largest file of a capsule that it reads, and the most of all of them together.
MAX_CAPSULE_FILE_BYTES = 16 * 1024 * 1024
MAX_CAPSULE_BYTES = 256 * 1024 * 1024
#: The legal-hold ledgers, together.
MAX_LEDGER_BYTES = 16 * 1024 * 1024
#: One WORM database.
MAX_WORM_BYTES = 256 * 1024 * 1024

_CAPSULE_FILES = (MANIFEST_YAML, MANIFEST_JSON, REDACTION_MANIFEST, SEALED_MANIFEST)
#: Reason codes whose text is made of ids only. Any other can quote an error or a path.
_REASONS_OF_IDS = (
    "identity_mismatch",
    "inventory_incomplete",
    "legal_hold_active",
    "subject_in_retained_capsule",
    "worm_hold",
)

Check = Callable[[], None]


class RetentionReadError(Exception):
    """Something the answer depends on cannot be read. The message names no path."""


class RetentionTooLargeError(Exception):
    """Something the answer depends on is over a read limit. The message names no path."""


class CapsuleNotFoundError(Exception):
    """No capsule of the directory has this id."""


def _unchecked() -> None:
    return None


# ---------------------------------------------------------------------------
# The records
# ---------------------------------------------------------------------------


def swept_by_apply(item: SweepItem, options: SweepOptions) -> bool:
    """Whether ``nova retention apply`` acts on *item* at all."""
    return options.include_capture_capsules or item.manifest != MANIFEST_YAML


def shown_reason(reason: str) -> str:
    """*reason* without the text of an error, which can quote a path."""
    code = reason.partition(":")[0]
    return reason if code in _REASONS_OF_IDS else code


def unknown_subjects(
    unreadable: Iterable[UnreadableCapsule],
    items: Iterable[SweepItem],
    unreadable_keys: int,
) -> dict[str, list[str] | int]:
    """Every capsule whose subjects are unknown, in full."""
    return {
        "unreadable_capsules": sorted(u.name for u in unreadable),
        "redaction_manifest_unreadable": sorted(
            i.item_id for i in items if i.redaction_manifest_error is not None
        ),
        **({"unreadable_keys": unreadable_keys} if unreadable_keys else {}),
    }


def status_rows(
    bindings: Iterable[RetentionBinding],
    acted: list[PlannedDecision],
    excluded: list[PlannedDecision],
    items: list[SweepItem],
    options: SweepOptions,
    refused: Collection[str],
    now: datetime,
    check: Check = _unchecked,
) -> list[dict[str, Any]]:
    """One row for each enabled binding; *refused* are the due items apply would skip or defer."""
    rows: list[dict[str, Any]] = []
    for binding in bindings:
        if not binding.enabled:
            continue
        check()
        mine = [d for d in acted if binding.id in d.matched_binding_ids]
        due = [d for d in mine if d.decision is Decision.DUE]
        pending = [
            compute_due_at(binding.window, i.created_at)
            for i in items
            if swept_by_apply(i, options)
            and matches(binding, i, now)
            and now < compute_due_at(binding.window, i.created_at)
        ]
        rows.append(
            {
                "binding_id": binding.id,
                "action": binding.action.value,
                "due_now": len(due),
                "held": len(mine) - len(due),
                "due_now_refused": sum(1 for d in due if d.item.item_id in refused),
                "excluded_capture_capsules": sum(
                    1 for d in excluded if binding.id in d.matched_binding_ids
                ),
                "next_due_at": min(pending).isoformat() if pending else None,
            }
        )
    return rows


def status_record(
    registry: str,
    options: SweepOptions,
    capture_capsules: int,
    rows: list[dict[str, Any]],
    unknown: dict[str, list[str] | int],
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "registry": registry,
        "include_capture_capsules": options.include_capture_capsules,
        "capture_capsules_enumerated": capture_capsules,
        "bindings": rows,
        "unknown_subjects": unknown,
    }


def explain_matches(
    bindings: Iterable[RetentionBinding], item: SweepItem, now: datetime
) -> list[dict[str, Any]]:
    """The enabled bindings that match *item*, each with when it is due."""
    return [
        {
            "binding_id": b.id,
            "action": b.action.value,
            "due_at": compute_due_at(b.window, item.created_at).isoformat(),
            "due_now": now >= compute_due_at(b.window, item.created_at),
        }
        for b in bindings
        if b.enabled and matches(b, item, now)
    ]


def erases(matched: Iterable[dict[str, Any]]) -> bool:
    """Whether a matched binding destroys something: then every registry's holds apply."""
    return any(m["action"] != RetentionAction.EXPIRE_METADATA.value for m in matched)


def explain_record(
    registry: str,
    item: SweepItem,
    options: SweepOptions,
    hold_ids: list[str],
    locked_until: datetime | None,
    matched: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "registry": registry,
        "item_id": item.item_id,
        "created_at": item.created_at.isoformat(),
        "manifest": item.manifest,
        "swept_by_apply": swept_by_apply(item, options),
        "expired": item.expired,
        "active_legal_holds": hold_ids,
        "worm_locked_until": locked_until.isoformat() if locked_until else None,
        "matched_bindings": matched,
    }


def plan_record(
    registry: str,
    mode: str,
    records: list[RetentionActionRecord],
    excluded: list[RetentionActionRecord],
    options: SweepOptions,
    capture_capsules: int,
    notice: str | None,
    unknown: dict[str, list[str] | int],
) -> dict[str, Any]:
    """The result of one sweep or preview; *excluded* are what apply does not act on."""
    acted = (SweepOutcome.DRY_RUN, SweepOutcome.APPLIED)

    def dumped(chosen: Iterable[RetentionActionRecord]) -> list[dict[str, Any]]:
        return [r.model_dump(mode="json", exclude_none=True) for r in chosen]

    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "mode": mode,
        "swept_at": datetime.now(tz=timezone.utc).isoformat(),
        "registry": registry,
        "due": dumped(r for r in records if r.outcome in acted),
        "held": dumped(r for r in records if r.outcome not in acted),
        "capture_capsules": {
            "included": options.include_capture_capsules,
            "enumerated": capture_capsules,
            "excluded": dumped(excluded),
            "notice": notice,
        },
        "unknown_subjects": unknown,
    }
    if left := sorted({store for r in records for store in r.not_erased or ()}):
        payload["not_erased"] = left
    return payload


# ---------------------------------------------------------------------------
# The bounded reads
# ---------------------------------------------------------------------------


def _found(path: Path) -> os.stat_result | None:
    """``stat`` of *path*; ``None`` when it is absent or cannot be examined.

    The readers that follow tell those two apart and fail closed on the second.
    """
    try:
        return os.stat(path)
    except OSError:
        return None


def _wal(database: Path) -> bool:
    """Whether *database* is in WAL mode, where even a read-only open makes side files."""
    try:
        fd = os.open(database, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
        try:
            header = os.read(fd, 20)
        finally:
            os.close(fd)
    except OSError:
        return False  # the reader cannot open it either, and refuses
    return header.startswith(b"SQLite format 3\x00") and 2 in header[18:20]


def _guard_state_files(locations: HoldLocations, check: Check) -> None:
    """Refuse, before they are read, ledgers and WORM databases that may not be.

    A FIFO would never end, and the readers have no size limit of their own.
    """
    ledgers = 0
    for root in hold_roots(locations):
        try:
            names = sorted(os.listdir(root))
        except OSError:  # absent, or unreadable: the readers judge which
            continue
        for name in names:
            check()
            if (ledger := _found(root / name / HOLDS_FILENAME)) is not None:
                if not stat.S_ISREG(ledger.st_mode):
                    raise RetentionReadError("a legal-hold ledger is not a regular file")
                ledgers += ledger.st_size
                if ledgers > MAX_LEDGER_BYTES:
                    raise RetentionTooLargeError(
                        "the legal-hold ledgers are over the read limit, so the holds "
                        "cannot be read completely"
                    )
            path = root / name / WORM_DB_FILENAME
            database = _found(path)
            if database is None or not stat.S_ISREG(database.st_mode):
                continue  # not a file: the reader refuses it
            if database.st_size > MAX_WORM_BYTES:
                raise RetentionTooLargeError("a WORM database is over the read limit")
            if _wal(path):
                raise RetentionReadError(
                    "a WORM database is in WAL mode and cannot be read without writing beside it"
                )


@dataclass(frozen=True)
class _Policy:
    bindings: list[RetentionBinding]
    options: SweepOptions
    deletion_mode: str
    retention_days: int


def _read_policy(registry: str, locations: HoldLocations) -> _Policy:
    """What the policy copies of *registry* say: the strictest deletion rules win."""
    try:
        copies = [
            RetentionPolicy.from_yaml(path)
            for path in retention_policy_paths(registry, extra_roots=locations)
        ]
        path = preferred_registry_file(registry, RETENTION_POLICY_FILENAME)
        bindings = load_bindings(path)
        options = load_sweep_options(path)
    except (
        HoldStoreError, OSError, ValueError, ValidationError, yaml.YAMLError, RecursionError
    ) as exc:  # fmt: skip
        # The text of the error quotes the file and names it: neither is passed on.
        raise RetentionReadError("the retention policy of this registry cannot be read") from exc
    prohibited = any(c.deletion_mode == "prohibited" for c in copies)
    return _Policy(
        bindings,
        options,
        "prohibited" if prohibited else "defensible",
        max((c.retention_days for c in copies), default=0),
    )


def _worm_locks(
    locations: HoldLocations, registry: str | None, check: Check
) -> dict[str, datetime]:
    """The locks of *registry*, or of every registry for ``None``."""
    return read_worm_locks(worm_db_paths(registry, extra_roots=locations), check=check)


def _required_worm_locks(
    locations: HoldLocations, registry: str | None, check: Check
) -> dict[str, datetime]:
    try:
        return _worm_locks(locations, registry, check)
    except WormStateUnavailableError as exc:
        raise RetentionReadError(
            "the WORM state cannot be read, so it is not known what is locked"
        ) from exc


def _capsule_size(directory: Path, over_limits: Callable[[Path], bool]) -> int:
    """The bytes a sweep reads of the capsule in *directory*; refuses one too large."""
    try:
        if not stat.S_ISDIR(os.lstat(directory).st_mode):
            return 0  # a link is not followed, and a file is no capsule
    except OSError:
        return 0  # the sweep reports it as unreadable
    size = 0
    for name in _CAPSULE_FILES:
        try:
            # A linked .seal leads out of the capsule: nothing under it is measured.
            if name == SEALED_MANIFEST and not stat.S_ISDIR(
                os.lstat(directory / ".seal").st_mode
            ):
                continue
            found = os.lstat(directory / name)
        except OSError:
            continue
        if stat.S_ISREG(found.st_mode):
            if found.st_size > MAX_CAPSULE_FILE_BYTES:
                raise RetentionTooLargeError("a capsule of this store is over the read limit")
            size += found.st_size
    if over_limits(directory):
        raise RetentionTooLargeError("a capsule of this store is over the read limit")
    return size


def _scan(store: Path, check: Check, over_limits: Callable[[Path], bool]) -> CapsuleInventory:
    """:func:`scan_capsules`, a capsule at a time."""
    try:
        names = sorted(os.listdir(store))
    except (FileNotFoundError, NotADirectoryError):
        return CapsuleInventory(items=[])
    except OSError as exc:
        raise RetentionReadError("the capsule directory cannot be listed") from exc
    if len(names) > MAX_CAPSULES:
        raise RetentionTooLargeError(
            f"the capsule directory holds more than {MAX_CAPSULES} capsules or other entries"
        )
    inventory = CapsuleInventory(items=[])
    total = 0
    for name in names:
        check()
        total += _capsule_size(store / name, over_limits)
        if total > MAX_CAPSULE_BYTES:
            raise RetentionTooLargeError("the capsules of this store are over the read limit")
        found = scan_capsules(store, only=[name])
        inventory.items.extend(found.items)
        inventory.unreadable.extend(found.unreadable)
    return inventory


@dataclass(frozen=True)
class ReadSweep:
    """One sweep's ground truth, as a preview needs it."""

    bindings: list[RetentionBinding]
    options: SweepOptions
    items: list[SweepItem]
    unreadable: list[UnreadableCapsule]
    plan: list[PlannedDecision]
    acted: list[PlannedDecision]
    excluded: list[PlannedDecision]
    #: Every hold consulted, of the registry and of every other.
    hold_ids: list[str]

    @property
    def capture_capsules(self) -> int:
        return sum(1 for i in self.items if i.manifest == MANIFEST_YAML)


def read_sweep(
    registry: str,
    store: Path,
    locations: HoldLocations,
    *,
    action: str | None = None,
    check: Check = _unchecked,
    over_limits: Callable[[Path], bool],
    now: datetime,
) -> ReadSweep:
    """The plan of ``nova retention plan --registry <registry> --capsule-dir <store>``.

    Raises:
        RetentionReadError, RetentionTooLargeError: something cannot be read completely.
    """
    _guard_state_files(locations, check)
    policy = _read_policy(registry, locations)
    bindings = policy.bindings
    if action is not None:
        # A hold binding of another action still holds what it matches.
        bindings = [b for b in bindings if b.action is RetentionAction(action) or b.legal_hold]
    inventory = _scan(store, check, over_limits)
    registry_holds = active_hold_ids(registry, extra_roots=locations, check=check)
    every_hold = active_hold_ids(None, extra_roots=locations, check=check)
    shred_locks, shred_refusal = None, None
    if any(b.action is RetentionAction.CRYPTO_SHRED for b in bindings):
        try:
            shred_locks = _worm_locks(locations, None, check)
        except WormStateUnavailableError:
            shred_refusal = WORM_STATE_UNAVAILABLE
    holds = HoldContext(
        active_hold_ids=registry_holds,
        purge_hold_ids=every_hold,
        deletion_mode=policy.deletion_mode,  # type: ignore[arg-type]
        retention_days=policy.retention_days,
        worm_locks=_required_worm_locks(locations, registry, check),
        shred_worm_locks=shred_locks,
        shred_worm_refusal=shred_refusal,
    )
    plan: list[PlannedDecision] = []
    for item in inventory.items:  # each item is planned on its own
        check()
        plan.extend(plan_sweep([item], bindings, holds, now))
    acted, excluded = split_by_scope(plan, policy.options)
    return ReadSweep(
        bindings, policy.options, inventory.items, inventory.unreadable, plan, acted, excluded,
        list(dict.fromkeys([*registry_holds, *every_hold])),
    )  # fmt: skip


@dataclass(frozen=True)
class ReadCapsule:
    """What ``nova retention explain`` says of one capsule, and what it is said from."""

    record: dict[str, Any]
    item: SweepItem


def read_capsule(
    registry: str,
    capsule_id: str,
    store: Path,
    locations: HoldLocations,
    *,
    check: Check = _unchecked,
    over_limits: Callable[[Path], bool],
    now: datetime,
) -> ReadCapsule:
    """``nova retention explain``. *capsule_id* is one name, the capsule's directory.

    Raises:
        CapsuleNotFoundError: the directory has no capsule of this name.
        RetentionReadError, RetentionTooLargeError: something cannot be read completely.
    """
    _guard_state_files(locations, check)
    policy = _read_policy(registry, locations)
    check()
    try:
        os.lstat(store / capsule_id)
    except FileNotFoundError as exc:
        raise CapsuleNotFoundError from exc
    except OSError as exc:
        raise RetentionReadError("this capsule cannot be read") from exc
    _capsule_size(store / capsule_id, over_limits)
    try:
        found = scan_capsules(store, only=[capsule_id])
    except OSError as exc:
        raise RetentionReadError("this capsule cannot be read") from exc
    item = next((i for i in found.items if i.item_id == capsule_id), None)
    if item is None:
        if found.unreadable:
            raise RetentionReadError("this capsule cannot be read")
        raise CapsuleNotFoundError
    matched = explain_matches(policy.bindings, item, now)
    # Of every registry, whatever matches: a capsule belongs to none, and a delete is
    # refused by a hold or a lock of any of them.
    locks = _required_worm_locks(locations, None, check)
    try:
        lock = _lock_of(locks, item, now)
    except (OSError, sqlite3.Error) as exc:
        raise RetentionReadError("this capsule cannot be read") from exc
    hold_ids = active_hold_ids(None, extra_roots=locations, check=check)
    record = explain_record(registry, item, policy.options, hold_ids, lock, matched)
    return ReadCapsule(record, item)


def _lock_of(locks: dict[str, datetime], item: SweepItem, now: datetime) -> datetime | None:
    """When the lock that keeps *item* ends; ``None`` when none does, an ended one too."""
    lock = worm_hold(locks, item.item_id, item.path, now=now)
    return lock.locked_until if lock is not None else None
