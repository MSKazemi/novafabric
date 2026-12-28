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
"""Retention sweep executor (ADR-0134 D5/D6): dispatch + evidence.

Every action the sweep takes — and every skip — is appended to the
hash-chained audit log (ADR-0031 §3) as a :class:`RetentionActionRecord`
carried inside an :class:`novafabric.audit.AuditEntry`. The sweep never
destroys data without leaving a record that it did so and why.

The executor owns **no** deletion mechanism: ``crypto-shred`` dispatches to
the existing ADR-0069 :class:`~novafabric.pii.dek.DEKStore` (never
reimplemented), ``purge`` goes through the governed delete core
(:mod:`novafabric.server.capsule_delete`): the planner's gates, then the
every-registry checks of the other delete paths, then the tombstoned delete. And
``expire-metadata`` writes a marker file, leaving the capsule object untouched.
"""

from __future__ import annotations

import json
import logging
import os
import sqlite3
from collections.abc import Callable, Iterable, Sequence
from contextlib import ExitStack, nullcontext, suppress
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from fnmatch import fnmatchcase
from pathlib import Path
from typing import TYPE_CHECKING

from novafabric._capsule_fs import CapsuleRootChangedError
from novafabric._safe_path import atomic_write_bytes, safe_child
from novafabric._storage_full import caused_by_full_volume
from novafabric.audit import AuditEventType, AuditLog, audit_room
from novafabric.pii.dek import (
    DataSubjectDEK,
    DEKStore,
    ErasureDeferredReceipt,
    ErasureHeldReceipt,
    ErasureReceipt,
    active_erasure_holds,
)
from novafabric.pii.erasure_audit import read_erasure_note, record_pending_erasures
from novafabric.retention.binding_holds import BINDING_HOLD_PREFIX
from novafabric.retention.derived import (
    RunIdDirs,
    drop_derived_rows,
    graph_entry,
    not_erased,
    scrub,
    scrub_pending,
)
from novafabric.retention.external import ExternalStores
from novafabric.retention.holds import HoldLocations
from novafabric.retention.models import (
    PURGE_RESIDUE_REASON,
    Decision,
    PlannedDecision,
    RetentionAction,
    RetentionActionRecord,
    SweepItem,
    SweepOutcome,
    shred_receipt_name,
)
from novafabric.retention.sweep import (
    EXPIRED_MARKER,
    NO_SEAL_DIGEST,
    SEALED_SKIPPED,
    CapsuleInventory,
    is_sealed,
    read_seal_root_digest,
    within_retention,
)
from novafabric.server import capsule_delete

if TYPE_CHECKING:
    from novafabric.pii.dek.window import Looked

log = logging.getLogger(__name__)

#: Re-check run immediately before each destructive action: returns why the item
#: is held *now* (``"legal_hold_active: <ids>"``, ``"worm_hold"``), or ``None``.
HoldCheck = Callable[[PlannedDecision], "str | None"]

#: The same for several items that must all be free at one moment: ``{item_id: why held}``.
HoldCheckAll = Callable[[list[PlannedDecision]], dict[str, str]]

#: How many capsules a reason names; the rest are counted.
#: The reason is written to the audit log once per refused item, so it stays bounded.
INVENTORY_INCOMPLETE_SHOWN = 20


def bounded_names(names: list[str]) -> str:
    """``a, b, …`` naming at most the first 20, then `` … and N more``."""
    shown = ", ".join(names[:INVENTORY_INCOMPLETE_SHOWN])
    more = len(names) - INVENTORY_INCOMPLETE_SHOWN
    return shown + (f" … and {more} more" if more > 0 else "")


def inventory_incomplete_reason(unknown: list[str]) -> str:
    """``inventory_incomplete: <first 20 capsules> … and N more`` (bounded)."""
    return "inventory_incomplete: " + bounded_names(unknown)


#: Reason prefix of an applied shred whose receipt only the key store has.
RECEIPT_NOT_WRITTEN = "receipt_not_written"


def _receipt_bytes(
    receipt: ErasureReceipt | ErasureDeferredReceipt | ErasureHeldReceipt,
) -> bytes:
    """The receipt as its file holds it. It names the subject: the file is mode 0600."""
    return (receipt.model_dump_json(indent=2) + "\n").encode("utf-8")


def _receipt_at(path: Path) -> ErasureReceipt | None:
    """The receipt at *path*; ``None`` when there is none, or nothing that is one."""
    if path.is_file():
        with suppress(ValueError):
            return ErasureReceipt.model_validate_json(path.read_bytes())
    return None


def _is_due_shred(decision: PlannedDecision) -> bool:
    return (
        decision.decision is Decision.DUE
        and decision.action is RetentionAction.CRYPTO_SHRED
    )


class _KeyStillNeededError(Exception):
    """The last check before a key is destroyed refused; the text is the reason."""


def _retained_reason(capsules: set[str]) -> str:
    """``subject_in_retained_capsule: <first 20 capsules> … and N more`` (bounded)."""
    return "subject_in_retained_capsule: " + bounded_names(sorted(capsules))


def _may_have_acted(record: RetentionActionRecord) -> bool:
    """Whether *record* is of an action that destroyed something, or may have.

    A failed purge puts the capsule back unless it left a residue. A failed crypto-shred
    may have destroyed the key before it failed, at its receipt say.
    """
    if record.outcome is not SweepOutcome.ERROR:
        return record.outcome is SweepOutcome.APPLIED
    return record.action is RetentionAction.CRYPTO_SHRED or (record.reason or "").startswith(
        PURGE_RESIDUE_REASON
    )


#: ``reason`` of a purge skipped because its directory was not the one checked.
RUN_CHANGED_SKIPPED = "run_changed: the capsule directory changed while it was checked"


class _PurgeHold(ExitStack):
    """The hold on the directory a purge checks, until the purge moves it."""

    #: ``(st_dev, st_ino)`` of the held directory; ``None`` when nothing is held.
    identity: tuple[int, int] | None = None

    def take(self, decision: PlannedDecision) -> None:
        """Hold the directory *decision* would purge, when a real one is there."""
        path = decision.item.path
        if (
            decision.action is RetentionAction.PURGE
            and path is not None
            and path.is_dir()
            and not os.path.islink(path)  # refused, and never held: it is not followed
        ):
            self.identity = self.enter_context(capsule_delete.held_for_delete(path))


class SweepExecutor:
    """Applies a sweep plan one item at a time, bounded and fail-safe (D6).

    A failure on item *N* is recorded ``outcome: error`` and the sweep
    continues to *N+1*; a scheduler failure never harms capsules or blocks
    the user workload. Dry-run performs no action, emits no receipt, and
    appends no audit record (D3).

    **Holds are re-read at apply time (D4).** The plan's hold context is a
    snapshot; a hold placed after planning (while a confirmation prompt waits, or
    during a long sweep) must still win. Immediately before each action the
    executor calls *hold_check* (default: the active holds on *registry* from the
    unified hold store, including *hold_roots*); a hit records ``skipped`` with
    the hold as the reason. A failing check fails closed (``skipped``,
    ``hold_check_failed``). A crypto-shred the DEK store refuses under a hold is
    recorded ``skipped``, never ``applied``. *hold_roots* may be a
    :class:`~novafabric.retention.holds.HoldLocations` made before the plan; the
    locations are worked out again for each action, and one that is gone holds
    every later action.

    An item whose manifest ``run_id`` is not its directory name is never acted on
    (``identity_mismatch``). A purge re-checks for a NovaSeal ``.seal/`` directory
    at apply time and skips a sealed capsule (``sealed_capsule``) unless
    *include_sealed*; a sealed capsule purged on that opt-in records the sealed
    manifest's digest (``seal_root_digest``), and one whose digest cannot be read
    is skipped (``seal_root_digest_unavailable``), never deleted without it.
    """

    def __init__(
        self,
        *,
        registry: str,
        principal: str,
        audit_log: AuditLog | None,
        dek_store: DEKStore | None = None,
        receipt_dir: Path | None = None,
        retention_months: int | None = None,
        hold_check: HoldCheck | None = None,
        hold_roots: Iterable[Path] = (),
        pepper: bytes | None = None,
        include_sealed: bool = False,
        hold_check_all: HoldCheckAll | None = None,
        late_capsules: Callable[[], CapsuleInventory] | None = None,
        read_keys: Callable[[], list[DataSubjectDEK] | None] | None = None,
        probe_check: Callable[[], None] | None = None,
    ) -> None:
        self._registry = registry
        self._principal = principal
        self._audit_log = audit_log
        self._dek_store = dek_store
        self._receipt_dir = receipt_dir
        #: ``None``: the window of ``NOVA_AI_ACT_RETENTION_MONTHS``, read at the shred.
        self._retention_months = retention_months
        #: Never a fixed list: storage lost during the sweep must refuse the rest.
        self._hold_roots = (
            hold_roots
            if isinstance(hold_roots, HoldLocations)
            else HoldLocations(roots=hold_roots)
        )
        self._hold_check: HoldCheck = hold_check or self._registry_hold_check
        self._hold_check_all: HoldCheckAll = hold_check_all or self._check_one_by_one
        #: The capsules that came, or changed, after the plan's inventory; read before each key.
        self._late_capsules = late_capsules or (lambda: CapsuleInventory(items=[]))
        self._pepper = pepper
        #: Every subject key; a preview, which has no *dek_store*, passes its own reader.
        if read_keys is None and dek_store is not None:
            read_keys = dek_store.read_keys
        self._read_keys = read_keys
        #: Read once in a pass.
        self._keys: list[DataSubjectDEK] | None = None
        self._keys_read = False
        #: Raises to stop the reading of a capsule's text; only a preview has one.
        self._probe_check = probe_check
        self._dry_run = False
        #: The capsules of the stores, read once in a pass for the retention window.
        self._looked: Looked | None = None
        #: :meth:`_staying` of a preview.
        self._staying_items: list[SweepItem] | None = None
        #: :meth:`_due_subjects`, found once in a pass.
        self._due_ids: set[str] | None = None
        #: capsule of the inventory -> :meth:`_opened_by`, read once in a pass.
        self._opened: dict[str, set[str] | None] = {}
        #: Capsules with a file too large to read, which the reason says.
        self._over_limit: set[str] = set()
        #: After a preview: a shred is shown refused because the keys cannot be read.
        self.keys_unreadable = False
        self._include_sealed = include_sealed
        self._shred_siblings: list[SweepItem] = []
        self._shred_unreadable: list[str] = []
        self._shred_due: set[str] = set()
        self._shredded_this_pass: dict[str, str] = {}
        #: ``(capsule, subject)`` -> receipt of the shred of this pass that covered the capsule.
        self._covered_this_pass: dict[tuple[str, str], str] = {}
        #: Items whose crypto-shred was not done in this pass; see :meth:`_check_earlier`.
        self._shred_not_done: set[str] = set()
        #: Records whose receipt is written: with the audit entry, nothing is left to do.
        self._receipt_written: set[str] = set()
        #: capsule -> subject -> the newest sweep receipt that lists it; read once.
        self._named_receipts: dict[str, dict[str, tuple[float, bool, Path]]] | None = None
        #: The capsules whose key this pass destroyed, or is the first to put on record.
        self._keys_gone_now: set[str] = set()
        #: After :meth:`execute`: the shreds of earlier sweeps that this one put on record.
        self.recorded_late: list[RetentionActionRecord] = []
        #: After :meth:`execute`: the items whose key is gone and whose receipt is not written.
        self.receipts_missing: list[str] = []
        #: After :meth:`execute`: the items whose destroyed key may have left its text in the
        #: files of the key store (``ErasureReceipt.key_text_may_remain``).
        self.key_text_left: list[str] = []
        #: After :meth:`execute`: items whose key may remain in ``dek-row-backups/``.
        self.key_copies_left: list[str] = []
        #: After :meth:`execute`: the notes of a destroyed key that say nothing usable.
        self.unusable_notes: list[str] = []
        #: After :meth:`execute`: erasures by command, route or queue that this one put on
        #: record, and those that it could not.
        self.recorded_erasures = 0
        self.erasures_left = 0
        #: What each retained capsule of the inventory carries, for the preview.
        self._retained_by_subject: dict[str, set[str]] | None = None
        self._purged = False
        self._refused = 0
        #: After :meth:`execute`: whether an action failed because a volume was full.
        self.storage_full = False
        #: The entries the audit log did not take, of actions that did or may have done something.
        self.unrecorded: list[RetentionActionRecord] = []
        #: The plan being applied, and the run ids of its stores, read at the first purge.
        self._plan: list[PlannedDecision] = []
        self._run_ids: RunIdDirs | None = None
        self._external = ExternalStores(actor=principal, locations=self._hold_roots)
        #: Purged items whose external stores are still to be cleared.
        self._gone: list[PlannedDecision] = []
        #: Databases the last pass could not scrub after a purge (see ``derived.scrub``).
        self.scrub_failures: list[str] = []

    def _registry_hold_check(self, decision: PlannedDecision) -> str | None:
        """Default re-check: active holds, read fresh (any registry's, unless it expires)."""
        from novafabric.retention.holds import active_hold_ids  # noqa: PLC0415

        registry = (
            self._registry if decision.action is RetentionAction.EXPIRE_METADATA else None
        )
        ids = active_hold_ids(registry, extra_roots=self._hold_roots)
        return f"legal_hold_active: {', '.join(ids)}" if ids else None

    def _check_one_by_one(self, decisions: list[PlannedDecision]) -> dict[str, str]:
        held = {}
        for decision in decisions:
            try:
                reason = self._hold_check(decision)
            except Exception as exc:  # noqa: BLE001 — fail closed: this one is held
                reason = f"hold_check_failed: {exc}"
            if reason:
                held[decision.item.item_id] = reason
        return held

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def execute(
        self,
        plan: list[PlannedDecision],
        *,
        dry_run: bool,
        limit: int | None = None,
        inventory: Iterable[SweepItem] | None = None,
        unreadable: Iterable[str] = (),
    ) -> list[RetentionActionRecord]:
        """Execute (or preview) *plan*; return one record per decision.

        ``limit`` bounds the number of *applied* actions in one pass; held and
        errored decisions are always recorded (never silently dropped).

        *inventory* is every item the plan was built from (review
        compliance-privacy-08). A crypto-shred destroys a per-**subject** key, so
        it is applied only when every inventory item carrying that subject is
        itself due for crypto-shred in *plan*; a held, not-yet-due or unbound
        sibling keeps the key. Without it, only the plan's own items are known.

        *unreadable* names the capsules the inventory found but could not read
        (:attr:`~novafabric.retention.sweep.CapsuleInventory.unreadable`). Their
        subjects are unknown, so while any is present no crypto-shred destroys a
        key (``skipped``, ``inventory_incomplete``).
        """
        if not dry_run and self._receipt_dir is not None:
            from novafabric.capsule._manifest_write import check_export_directory  # noqa: PLC0415

            # Refused before anything is erased, not at the first receipt.
            check_export_directory(self._receipt_dir)
        self._shred_siblings = list(inventory) if inventory is not None else [
            d.item for d in plan
        ]
        self._shred_unreadable = sorted(set(unreadable))
        self._shred_due = {d.item.item_id for d in plan if _is_due_shred(d)}
        self._shred_not_done = set()
        self._retained_by_subject = None
        self._keys, self._keys_read, self._opened = None, False, {}
        self._due_ids = None
        self._dry_run, self._staying_items = dry_run, None
        self._looked = None
        self._over_limit, self.keys_unreadable = set(), False
        records: list[RetentionActionRecord] = []
        applied_count = 0
        self._refused = 0
        self._purged = False
        self.storage_full = False
        self.unrecorded = []
        self.scrub_failures = []
        self._plan, self._run_ids = plan, None
        self._external = ExternalStores(actor=self._principal, locations=self._hold_roots)
        self._gone = []
        group = 1 if dry_run else self._external.group_size()
        self.recorded_late = []
        self.receipts_missing = []
        self.key_text_left = []
        self.key_copies_left = []
        self.unusable_notes = []
        self.recorded_erasures = self.erasures_left = 0
        self._named_receipts = None
        self._covered_this_pass = {}
        self._keys_gone_now = set()
        if not dry_run:
            self._record_earlier_shreds()
        waiting: list[RetentionActionRecord] = []  # in order, not yet in the audit log
        try:
            for decision in plan:
                if decision.decision is Decision.DUE:
                    if limit is not None and applied_count >= limit:
                        continue  # carried to the next pass (D2)
                    applied_count += 1
                refused_before = self._refused
                record = self._dispatch(decision, dry_run=dry_run)
                if (
                    record.action is RetentionAction.CRYPTO_SHRED
                    and record.outcome is not SweepOutcome.APPLIED
                ):
                    self._shred_not_done.add(record.item_id)
                # A standing refusal must not use up --limit on every pass.
                applied_count -= self._refused - refused_before
                waiting.append(record)
                if not self._gone or len(waiting) >= group:
                    self._finish(waiting, records, dry_run=dry_run)
        finally:  # Ctrl-C too: what was purged is purged, and must be on record
            try:
                self._finish(waiting, records, dry_run=dry_run)
            finally:
                # Here too, so an interrupted pass rewrites the databases. A pass
                # that was killed, or could not, leaves it pending for this one.
                if not dry_run and (self._purged or scrub_pending()):
                    self.scrub_failures = scrub()
        return records

    def _finish(
        self,
        waiting: list[RetentionActionRecord],
        records: list[RetentionActionRecord],
        *,
        dry_run: bool,
    ) -> None:
        """Clear the external stores of the purged items; move *waiting* to *records*.

        One call for a group of items, so the audit entries of a group wait for it.
        An entry that cannot be written does not cost the group the others: each is
        tried, and then the first error is raised, which ends the sweep.
        """
        unwritten: Exception | None = None
        done, waiting[:] = list(waiting), []
        gone, self._gone = self._gone, []
        try:
            if gone and self._external.present():
                free: list[str] = []
                held: list[str] = []
                for d in gone:
                    (free if self._still_free(d) else held).append(d.item.item_id)
                self._external.purge(free, held=held)
        finally:
            for record in done:
                cleared = self._external.cleared(record.item_id)
                found = self._external.found(record.item_id)
                if found or (record.not_erased and cleared):
                    left = [s for s in record.not_erased or [] if s not in cleared]
                    left = list(dict.fromkeys(found + left))
                    record = record.model_copy(update={"not_erased": left or None})
                if self._reports_a_shred(record):
                    # The key opens nothing in the stores a delete has to clear by itself.
                    record = record.model_copy(update={"not_erased": not_erased() or None})
                records.append(record)
                if dry_run or self._audit_log is None:
                    continue
                try:
                    self._audit_log.append(
                        event_type=AuditEventType.RETENTION_ACTION,
                        actor=self._principal,
                        resource_id=record.item_id,
                        details=record.model_dump(mode="json", exclude_none=True),
                    )
                    self._forget_shred(record.record_id)
                except Exception as exc:  # noqa: BLE001 — raised below, after the others
                    log.error(
                        "retention: no audit entry for %s (%s, %s)",
                        record.item_id, record.outcome.value, type(exc).__name__,
                    )
                    unwritten = unwritten or exc
                    if _may_have_acted(record):
                        self.unrecorded.append(record)
        if unwritten is not None:
            raise unwritten

    def _reports_a_shred(self, record: RetentionActionRecord) -> bool:
        """Whether *record* is of a key that this run destroyed, or is the first to record.

        A shredded capsule stays due. Its later ``already_shredded`` records name no
        store: nothing a sweep does clears one, so every scheduled run would fail.
        """
        if (
            record.action is not RetentionAction.CRYPTO_SHRED
            or record.outcome is not SweepOutcome.APPLIED
        ):
            return False
        if record.reason == "already_shredded":
            return record.item_id in self._keys_gone_now
        return record.reason != "no_dek"

    def _still_free(self, decision: PlannedDecision) -> bool:
        """Whether the hold check, which also knows ``--worm-db``, still passes."""
        try:
            reason = self._hold_check(decision)
        except Exception as exc:  # noqa: BLE001 — fail closed: the rows stay and are named
            reason = f"hold_check_failed: {exc}"
        if reason:
            log.warning(
                "retention: %s keeps its rows in the configured metadata and lineage stores: %s",
                decision.item.item_id,
                reason,
            )
        return not reason

    # ------------------------------------------------------------------
    # Dispatch
    # ------------------------------------------------------------------

    def _record(
        self,
        decision: PlannedDecision,
        outcome: SweepOutcome,
        reason: str | None = None,
        erasure_receipt_ref: str | None = None,
        seal_root_digest: str | None = None,
        not_erased: list[str] | None = None,
    ) -> RetentionActionRecord:
        record = self._new_record(
            decision, outcome, reason, erasure_receipt_ref, seal_root_digest, not_erased
        )
        # ADR-0137 lifecycle event. Only the APPLIED outcome counts as
        # "retention applied": emitting for SKIPPED/HELD/DRY_RUN/ERROR would
        # make a consumer counting deletions over-count, which is the number a
        # retention consumer is most likely to trust.
        if outcome is SweepOutcome.APPLIED:
            self._emit_applied(record)
        return record

    @staticmethod
    def _emit_applied(record: RetentionActionRecord) -> None:
        from novafabric.events.lifecycle_sources import emit_retention_applied  # noqa: PLC0415

        emit_retention_applied(
            item_id=record.item_id,
            item_kind=str(record.item_kind),
            action=str(record.action),
            binding_id=record.binding_id,
            reason=record.reason,
        )

    def _new_record(
        self,
        decision: PlannedDecision,
        outcome: SweepOutcome,
        reason: str | None = None,
        erasure_receipt_ref: str | None = None,
        seal_root_digest: str | None = None,
        not_erased: list[str] | None = None,
    ) -> RetentionActionRecord:
        return RetentionActionRecord(
            swept_at=datetime.now(tz=timezone.utc),
            principal=self._principal,
            registry=self._registry,
            binding_id=decision.binding_id,
            item_kind=decision.item.item_kind,
            item_id=decision.item.item_id,
            action=decision.action,
            outcome=outcome,
            due_at=decision.due_at,
            reason=reason if reason is not None else decision.reason,
            worm_locked_until=decision.worm_locked_until,
            erasure_receipt_ref=erasure_receipt_ref,
            description=decision.description,
            seal_root_digest=seal_root_digest,
            not_erased=not_erased or None,
        )

    def _dispatch(
        self, decision: PlannedDecision, *, dry_run: bool
    ) -> RetentionActionRecord:
        if decision.decision is Decision.HELD:
            return self._record(decision, SweepOutcome.SKIPPED)
        if decision.decision is Decision.ERROR:
            return self._record(decision, SweepOutcome.ERROR)
        if decision.item.identity_error is not None:
            # A plan built elsewhere may mark it due: the lock lookup and the purge
            # would still disagree about which capsule this is.
            return self._record(
                decision, SweepOutcome.SKIPPED, reason=decision.item.identity_error
            )
        if dry_run:
            refused = self._delete_refusal(decision)
            if refused is not None:
                return self._record(decision, SweepOutcome.SKIPPED, reason=refused)
            # Preview the inventory refusals apply would make (same check, same reason).
            refusal = (
                self._shred_refusal(decision.item) or self._retained_refusal(decision.item)
                if decision.action is RetentionAction.CRYPTO_SHRED
                else None
            )
            if refusal is not None:
                return self._record(decision, SweepOutcome.SKIPPED, reason=refusal)
            if decision.action is RetentionAction.CRYPTO_SHRED:
                return self._previewed_shred(decision)
            return self._record(decision, SweepOutcome.DRY_RUN)

        try:
            with _PurgeHold() as hold:
                hold.take(decision)  # before the first check of the directory
                return self._check_and_apply(decision, hold)
        except CapsuleRootChangedError as exc:
            log.warning("retention: %s changed, skipping: %s", decision.item.item_id, exc)
            return self._record(decision, SweepOutcome.SKIPPED, reason=RUN_CHANGED_SKIPPED)
        except OSError as exc:
            # Letting go looks at the held directory again, which one that may be searched
            # but not read refuses. It is this item's error, not the sweep's.
            log.warning("retention: cannot check %s: %s", decision.item.item_id, exc)
            return self._record(
                decision, SweepOutcome.ERROR, reason=f"delete_check_failed: {exc}"
            )

    def _previewed_shred(self, decision: PlannedDecision) -> RetentionActionRecord:
        """*decision* as apply would record it under the Art.17(3)(b) retention window."""
        from novafabric.pii.dek import window  # noqa: PLC0415
        from novafabric.pii.erasure_queue import retention_months_from_env  # noqa: PLC0415

        months = self._retention_months
        if months is None:
            try:
                months = retention_months_from_env()
            except ValueError:  # apply destroys no key then
                return self._record(
                    decision, SweepOutcome.SKIPPED, reason="retention_window_unreadable"
                )
        subjects = self._subjects_of(decision.item)
        keys = {key.subject_id: key for key in self._subject_keys()}
        for subject_id in subjects if months else []:
            key = keys.get(subject_id)
            if key is None:
                continue  # apply finds no key to destroy
            deferral = window.judge(
                subject_id,
                self._look(
                    *window.stores_of(self._hold_roots, self._capsule_dirs(decision.item))
                ),
                months=months,
                now=datetime.now(timezone.utc),
                key_made=key.created_at,
                last_used=key.last_used_at,
                last_use_unreadable=key.last_use_unreadable,
                capsule_ids=self._receipt_capsules(decision.item, subject_id),
                known_subjects=keys,
                pepper=self._pepper,
            )
            if deferral is not None:
                return self._record(
                    decision, SweepOutcome.DEFERRED, reason="art17_retention_window"
                )
        return self._record(decision, SweepOutcome.DRY_RUN)

    def _look(self, required: Sequence[Path], searched: Sequence[Path]) -> Looked:
        """The capsule stores for the retention window, read once in a pass."""
        from novafabric.pii.dek import window  # noqa: PLC0415

        if self._looked is None or not self._looked.covers(required, searched):
            self._looked = window.look(required, searched)
        return self._looked

    def _capsule_dirs(self, item: SweepItem) -> list[Path]:
        """The stores of the capsules that this sweep has read."""
        return list(
            dict.fromkeys(
                i.path.parent for i in (item, *self._shred_siblings) if i.path is not None
            )
        )

    def _receipt_capsules(self, item: SweepItem, subject_id: str) -> list[str]:
        """The capsules that the receipt of the shred of *item* lists, *item* first.

        One key covers every capsule of its subject. The receipt lists them, so that a later
        record of any of them can name it: a restore learns the subject from a receipt only.
        """
        due = [d.item for d in self._due_shreds().values()]
        siblings = {
            s.item_id
            for s in (
                *self._carrying(due, item, [subject_id]),
                *self._opening(due, item, [subject_id]),
            )
        }
        return [item.item_id, *sorted(siblings)]

    def _check_and_apply(
        self, decision: PlannedDecision, hold: _PurgeHold
    ) -> RetentionActionRecord:
        # D4 at apply time: the plan's hold snapshot may be stale.
        try:
            held = self._hold_check(decision)
        except Exception as exc:  # noqa: BLE001 — fail closed, never destroy on doubt
            log.warning(
                "retention: hold re-check failed for %s, skipping: %s",
                decision.item.item_id,
                exc,
            )
            held = f"hold_check_failed: {exc}"
        if held:
            self._shred_due.discard(decision.item.item_id)  # for the rest of the pass
            return self._record(decision, SweepOutcome.SKIPPED, reason=held)
        refused = self._delete_refusal(decision)
        if refused is not None:
            return self._record(decision, SweepOutcome.SKIPPED, reason=refused)

        try:
            # The entry is written after the action, which cannot be undone: an audit log
            # that cannot take one refuses it here. _finish then fails and ends the sweep.
            log_file = self._audit_log.path if self._audit_log is not None else None
            with audit_room(log_file) if log_file is not None else nullcontext():
                if decision.action is RetentionAction.EXPIRE_METADATA:
                    return self._apply_expire(decision)
                if decision.action is RetentionAction.PURGE:
                    return self._apply_purge(decision, hold)
                return self._apply_crypto_shred(decision)
        except CapsuleRootChangedError:
            raise  # not a backend error: _dispatch records it
        except Exception as exc:  # noqa: BLE001 — fail-safe sweep (D6)
            self.storage_full = self.storage_full or caused_by_full_volume(exc)
            log.warning(
                "retention: action %s failed on %s: %s",
                decision.action.value,
                decision.item.item_id,
                exc,
            )
            return self._record(
                decision, SweepOutcome.ERROR, reason=f"backend_error: {exc}"
            )

    def _delete_refusal(self, decision: PlannedDecision) -> str | None:
        """Why the other delete paths would refuse this purge or shred, or ``None``.

        The planner reads only its own registry's policies and WORM databases, but a
        capsule belongs to no registry. This adds the checks of
        ``DELETE /v0/capsules``: WORM locks, ``deletion_mode`` and
        ``retention_days`` of every registry. It only ever refuses more.
        """
        if decision.action is RetentionAction.CRYPTO_SHRED:
            return self._shred_binding_refusal(decision.item)
        path = decision.item.path
        if decision.action is not RetentionAction.PURGE or path is None or not path.is_dir():
            return None
        if os.path.islink(path):  # linked since the plan, which never lists one
            self._refused += 1
            return "linked capsule directory (not followed)"
        try:
            # Seals are left to the planner and _apply_purge, which make the same check
            # and keep the digest; here only this run's --include-sealed opts in.
            capsule_delete.check_deletable(
                path.parent,
                path.name,
                allow_sealed=True,
                retention_window=False,
                locations=self._hold_roots,
            )
            policies = capsule_delete.registry_policies(
                path.parent, locations=self._hold_roots
            )
            # The window runs from the younger of the two ages: the on-disk manifest
            # the sweep read and the one the seal binds.
            created = decision.item.created_at
            age = capsule_delete.computed_age_days(path) if policies else None
            # An opted-in sealed capsule whose manifest cannot be read is age 0, as
            # for the other delete paths: the date on disk is not signed.
            if age is None and policies and self._include_sealed and is_sealed(path):
                age = 0
            now = datetime.now(tz=timezone.utc)
            if age is not None:
                created = max(created, now - timedelta(days=age))
            if any(within_retention(created, p.retention_days, now) for _, p in policies):
                reason = "retention_window"
            else:
                return None
        except capsule_delete.DeleteBlockedError as exc:
            # A lock that only may be the capsule's says why, and what to do.
            plain = exc.code in ("worm_hold", "deletion_prohibited") and exc.details.get(
                "run_id_known", True
            )
            reason = exc.code if plain else f"{exc.code}: {exc}"
        except Exception as exc:  # noqa: BLE001 — fail closed, never destroy on doubt
            reason = f"delete_check_failed: {exc}"
        self._refused += 1
        return reason

    def _shred_binding_refusal(self, item: SweepItem) -> str | None:
        """The binding holds on *item* and on the other capsules of its subject.

        The key store asks again about every capsule of the store before the key goes.
        """
        def marked(one: SweepItem) -> set[str]:
            other = one.other_manifest
            return self._subject_marks(one) | (self._subject_marks(other) if other else set())

        marks = marked(item)
        if not marks:
            return None
        held: dict[str, None] = {}
        why = None
        try:
            for one in [item, *self._shred_siblings]:
                if one.path is None or (one is not item and not marks & marked(one)):
                    continue
                held.update(
                    dict.fromkeys(
                        capsule_delete.binding_holds(
                            one.path.parent, one.path.name, locations=self._hold_roots
                        )
                    )
                )
        except capsule_delete.DeleteBlockedError as exc:
            why = str(exc)  # it starts with its code
        if held:
            why = f"legal_hold_active: {', '.join(list(held)[:3])}"
        if why is not None:
            self._refused += 1
        return why

    # ------------------------------------------------------------------
    # Actions (each dispatches to an existing mechanism)
    # ------------------------------------------------------------------

    def _apply_expire(self, decision: PlannedDecision) -> RetentionActionRecord:
        path = decision.item.path
        if path is None or not path.is_dir():
            return self._record(decision, SweepOutcome.APPLIED, reason="already_absent")
        marker = path / EXPIRED_MARKER
        # lexists: a write through a link would land outside the capsule.
        if os.path.lexists(marker):  # terminal no-op (D2)
            return self._record(decision, SweepOutcome.APPLIED, reason="already_expired")
        text = (
            json.dumps(
                {
                    "expired_at": datetime.now(tz=timezone.utc).isoformat(),
                    "binding_id": decision.binding_id,
                    "registry": self._registry,
                },
                indent=2,
            )
            + "\n"
        )
        try:
            marker.write_text(text, encoding="utf-8")
        except OSError:  # an empty marker would read as "already expired"
            marker.unlink(missing_ok=True)
            raise
        return self._record(decision, SweepOutcome.APPLIED)

    def _apply_purge(
        self, decision: PlannedDecision, hold: _PurgeHold | None = None
    ) -> RetentionActionRecord:
        if hold is None:
            with _PurgeHold() as own:
                own.take(decision)
                return self._apply_purge(decision, own)
        path = decision.item.path
        if path is None or not path.is_dir():
            return self._record(
                decision,
                SweepOutcome.APPLIED,
                reason="already_absent",
                not_erased=not_erased(),
            )
        identity = hold.identity
        if identity is None:  # there now, and not there to be held and checked
            return self._record(decision, SweepOutcome.SKIPPED, reason=RUN_CHANGED_SKIPPED)
        seal_digest: str | None = None
        # Re-checked here, not trusted from the plan: a seal may have been added since.
        if is_sealed(path):
            if not self._include_sealed:
                return self._record(decision, SweepOutcome.SKIPPED, reason=SEALED_SKIPPED)
            seal_digest = read_seal_root_digest(path)
            if seal_digest is None:
                # The record must keep the integrity evidence of what was destroyed.
                return self._record(decision, SweepOutcome.SKIPPED, reason=NO_SEAL_DIGEST)
        graph = graph_entry(path)  # before the delete moves it
        known = self._known_run_ids()
        left: list[str] = []  # local stores that keep rows of the run
        hold.close()  # the last look at the held directory: the delete must move that one
        # The other delete paths' core: moved aside first, and a failure to drop the
        # rows puts the capsule back for the next sweep. It reads the holds once more,
        # with none able to be placed until the capsule is gone.
        try:
            outcome = capsule_delete.execute_delete(
                path.parent,
                path.name,
                None,
                actor=self._principal,
                drop_rows=lambda: drop_derived_rows(
                    decision.item.item_id, path, graph=graph, known=known, left=left,
                    external=self._external,
                ),
                reap=False,  # no index connection here: it could erase another capsule
                identity=identity,
                locations=self._hold_roots,
            )
        except capsule_delete.DeleteBlockedError as exc:
            self._refused += 1
            held = exc.details.get("hold_ids")
            reason = f"{exc.code}: {', '.join(map(str, held))}" if isinstance(held, list) else None
            return self._record(decision, SweepOutcome.SKIPPED, reason=reason or str(exc))
        self._purged = True
        self._gone.append(decision)  # the external stores are cleared per group
        if outcome.residue is not None:
            # Never "applied" while the bytes are still on disk.
            return self._record(
                decision,
                SweepOutcome.ERROR,
                reason=f"{PURGE_RESIDUE_REASON} at {outcome.residue}",
                seal_root_digest=seal_digest,
                not_erased=not_erased(kept=left),
            )
        return self._record(
            decision,
            SweepOutcome.APPLIED,
            seal_root_digest=seal_digest,
            not_erased=not_erased(kept=left),
        )

    def _known_run_ids(self) -> RunIdDirs:
        """The stores' run ids for every capsule this pass may purge, read once."""
        if self._run_ids is None:
            entries = []
            for d in self._plan:
                path = d.item.path
                if d.action is RetentionAction.PURGE and path is not None and path.is_dir():
                    entry = graph_entry(path)
                    # ``item_id`` is the id the purge is asked for, too.
                    entries += [entry, replace(entry, run_id=d.item.item_id)]
            self._run_ids = RunIdDirs(entries)
        return self._run_ids

    def _apply_crypto_shred(self, decision: PlannedDecision) -> RetentionActionRecord:
        """Destroy the DEK of the capsule's data subject (ADR-0069/ADR-0314, experimental).

        The subject is ``metadata.pii_subject_id`` when a manifest names it, else
        the subject whose HMAC ``nova capture --pii-subject`` recorded in the
        capsule's ``redaction_manifest.json``, resolved against the DEK store with
        ``NOVA_PII_PEPPER`` (*pepper*). The DEK is per subject: destroying it makes
        that subject's PII unreadable in every capsule captured with the same
        ``--pii-subject``. A capsule that names no subject records ``no_dek``;
        one whose subject cannot be resolved is ``skipped``, never ``applied``.

        Fails closed on unknown subjects: a capsule whose ``redaction_manifest.json``
        is present but unusable is ``skipped`` (``redaction_manifest_unreadable``),
        and no key is destroyed while the inventory holds a capsule whose subjects
        could not be read (``inventory_incomplete: <capsules>``).
        """
        item = decision.item
        # Before any key is touched: an id whose receipt would leave the receipt
        # directory raises here (recorded ``error``), not after the erasure.
        self._receipt_path(item.item_id)
        refusal = self._shred_refusal(item)  # the same check the dry-run preview makes
        if item.redaction_manifest_error is not None:
            # "Cannot read which subjects" is not "no subject": claiming no_dek here
            # would record an erasure while the subject's key is still live.
            log.warning(
                "retention: crypto-shred of %s refused, unreadable redaction manifest: %s",
                item.item_id,
                item.redaction_manifest_error,
            )
            return self._record(decision, SweepOutcome.SKIPPED, reason=refusal)
        store = self._dek_store
        if store is None or (item.pii_subject_id is None and not item.pii_subject_refs):
            # No PII subject / no DEK store: no-op erasure (spec edge case).
            return self._record(decision, SweepOutcome.APPLIED, reason="no_dek")
        # list_subjects raises (recorded ``error``) when a row cannot be read: it may be a key
        # of this subject, so neither "no key" nor "its key is destroyed" could be said.
        if item.pii_subject_id is not None:
            store.list_subjects()
            subject_ids = [item.pii_subject_id]
        elif self._pepper is None:
            return self._record(decision, SweepOutcome.SKIPPED, reason="pii_pepper_unavailable")
        else:
            subject_ids = self._resolve_subject_refs(store, item.pii_subject_refs, self._pepper)
            if not subject_ids:
                from novafabric.pii.envelope import subject_ref  # noqa: PLC0415

                # The store cannot tell "erased" from "wrong pepper / other dek.db":
                # only this sweep's own receipt proves the shred already happened.
                # A sibling capsule's shred earlier in this pass destroyed the
                # same subject's key: that receipt is the proof.
                earlier = next(
                    (self._shredded_this_pass[r] for r in item.pii_subject_refs
                     if r in self._shredded_this_pass),
                    None,
                )
                if earlier is not None:
                    return self._record(
                        decision,
                        SweepOutcome.APPLIED,
                        reason="already_shredded",
                        erasure_receipt_ref=earlier,
                    )
                pepper, refs = self._pepper, item.pii_subject_refs
                receipt = self._own_receipt(item, lambda s: subject_ref(pepper, s) in refs)
                if receipt is not None:
                    # Carry the receipt so a restore can still re-shred this subject.
                    return self._record(
                        decision,
                        SweepOutcome.APPLIED,
                        reason="already_shredded",
                        erasure_receipt_ref=str(receipt),
                    )
                return self._record(
                    decision, SweepOutcome.SKIPPED, reason="pii_subject_unresolved"
                )
        if refusal is not None:
            # inventory_incomplete: an unknown capsule may carry the same subject, so
            # the key cannot be shown to be needed by no retained capsule; it is kept.
            return self._record(decision, SweepOutcome.SKIPPED, reason=refusal)
        retained = self._retained_siblings(item, subject_ids)
        if retained:
            # The key is per subject: destroying it would erase this subject's PII
            # in capsules that must keep it (WORM-locked, held, not yet due, or
            # under no crypto-shred binding at all).
            return self._record(
                decision,
                SweepOutcome.SKIPPED,
                reason=_retained_reason(retained),
            )
        # One: _shred_refusal leaves no capsule of several subjects.
        return self._shred_one(decision, store, subject_ids[0])

    def _shred_refusal(self, item: SweepItem) -> str | None:
        """Why no crypto-shred of *item* may destroy a key, judged from the inventory.

        One check for both apply and the dry-run preview (``plan``,
        ``apply --dry-run``, ``status``), so a preview never shows an action
        apply then refuses: ``redaction_manifest_unreadable`` when the item's own
        bookkeeping is unusable, ``several_pii_subjects`` when it names more than one
        (an item has one record and one receipt, and a restore repeats the shred of the
        subject in that receipt only), ``pii_pepper_unavailable`` when it names its
        subject by id and it or another capsule by HMAC, which cannot be compared without
        the pepper, and ``inventory_incomplete: <capsules>`` when it
        names a subject and a capsule whose subjects are unknown is present.
        ``None`` for an item with no subject (no key to destroy, ``no_dek``).
        """
        own = self._own_refusal(item)
        if own is not None or (item.pii_subject_id is None and not item.pii_subject_refs):
            return own
        if item.pii_subject_id is not None and self._pepper is None and any(
            other.pii_subject_refs for other in self._shred_siblings  # it may name an id too
        ):
            return "pii_pepper_unavailable"
        unknown = self._unknown_siblings(item)
        return inventory_incomplete_reason(unknown) if unknown else None

    def _own_refusal(self, item: SweepItem) -> str | None:
        """Why no crypto-shred of *item* is ever done, from what its own files say."""
        from novafabric.pii.envelope import subject_ref  # noqa: PLC0415

        if item.redaction_manifest_error is not None:
            return "redaction_manifest_unreadable"
        refs = set(item.pii_subject_refs)
        if refs and item.pii_subject_id is not None:
            if self._pepper is None:
                return "pii_pepper_unavailable"  # are the two one subject? nobody can tell
            refs.add(subject_ref(self._pepper, item.pii_subject_id))
        return "several_pii_subjects" if len(refs) > 1 else None

    def _retained_refusal(self, item: SweepItem) -> str | None:
        """The preview of the retained siblings, without a key store to ask for subjects.

        The capsules are matched by the subject's HMAC, or by its id where a manifest
        names it; an id and an HMAC only match when the pepper is known.
        """
        if self._retained_by_subject is None:
            self._retained_by_subject = {}
            for other in self._staying():
                for mark in self._subject_marks(other):
                    self._retained_by_subject.setdefault(mark, set()).add(other.item_id)
        found: set[str] = set()
        for mark in self._subject_marks(item):
            found |= self._retained_by_subject.get(mark, set())
        stays = self._staying()
        found |= {o.item_id for o in self._opening(stays, item, self._subjects_of(item))}
        found.discard(item.item_id)
        return _retained_reason(found) if found else self._untold_refusal(item, stays)

    def _untold_refusal(self, item: SweepItem, stays: list[SweepItem]) -> str | None:
        """For a preview that cannot read the keys: it cannot say that the key of *item*
        goes while a capsule that stays names another reference, which may be its subject."""
        own = {mark for mark in self._subject_marks(item) if mark.startswith("ref:")}
        others = [
            other.item_id
            for other in stays
            if other.item_id != item.item_id
            and {f"ref:{ref}" for ref in other.pii_subject_refs} - own
        ]
        if not own or not others:
            return None
        self._subject_keys()
        if self._keys is not None:
            return None
        self.keys_unreadable = True
        return inventory_incomplete_reason(sorted(others))

    def _subject_marks(self, item: SweepItem) -> set[str]:
        from novafabric.pii.envelope import subject_ref  # noqa: PLC0415

        marks = {f"ref:{ref}" for ref in item.pii_subject_refs}
        if item.pii_subject_id is not None:
            marks.add(f"id:{item.pii_subject_id}")
            if self._pepper is not None:
                marks.add(f"ref:{subject_ref(self._pepper, item.pii_subject_id)}")
        return marks

    def _unknown_siblings(self, item: SweepItem) -> list[str]:
        """Capsules whose subjects are unknown and that a shred of *item* could harm.

        Every capsule whose manifest could not be read, plus every other readable
        item whose ``redaction_manifest.json`` is unusable and that is not itself
        due for crypto-shred in this plan, and every one that stays whose text
        cannot be read to see whether the key opens it.
        """
        torn = {
            other.item_id
            for other in self._shred_siblings
            if other.item_id != item.item_id
            and other.redaction_manifest_error is not None
            and other.item_id not in self._shred_due
        }
        torn.update(
            other.item_id
            for other in self._staying()
            if other.item_id != item.item_id and self._opened_in_inventory(other) is None
        )
        return [
            name + self._limit_note(name)
            for name in sorted(torn.union(self._shred_unreadable))
        ]

    def _limit_note(self, item_id: str) -> str:
        return " (a file is over the read limit)" if item_id in self._over_limit else ""

    def _retained_siblings(self, item: SweepItem, subject_ids: list[str]) -> set[str]:
        """Other inventory items carrying one of *subject_ids* that are not to be shredded.

        Not due, or due with an unusable ``redaction_manifest.json`` or several subjects:
        that shred is refused at its own turn, which may come after this one.
        """
        stays = self._staying()
        return {
            other.item_id
            for other in (
                *self._carrying(stays, item, subject_ids),
                *self._opening(stays, item, subject_ids),
            )
        }

    def _stays(self, other: SweepItem) -> bool:
        """Whether the shred of *other* is not one that this pass may do."""
        return other.item_id not in self._shred_due or bool(self._own_refusal(other))

    def _staying(self) -> list[SweepItem]:
        """The inventory items that :meth:`_stays`.

        A preview builds the list once. A pass that acts builds it each time: a hold takes
        an item out of the due shreds while it runs.
        """
        if self._staying_items is not None:
            return self._staying_items
        found = [other for other in self._shred_siblings if self._stays(other)]
        if self._dry_run:
            self._staying_items = found
        return found

    def _subject_keys(self) -> list[DataSubjectDEK]:
        """The keys; none also when they cannot be read, which leaves ``_keys`` unset."""
        if not self._keys_read:
            self._keys = self._read_keys() if self._read_keys is not None else []
            self._keys_read = True
        return self._keys or []

    def _subjects_of(self, item: SweepItem) -> list[str]:
        """The subjects with a key that *item* names."""
        from novafabric.pii.envelope import subject_ref  # noqa: PLC0415

        if item.pii_subject_id is not None:
            return [item.pii_subject_id]
        pepper = self._pepper
        if pepper is None or not item.pii_subject_refs:
            return []
        return [
            key.subject_id
            for key in self._subject_keys()
            if subject_ref(pepper, key.subject_id) in item.pii_subject_refs
        ]

    def _due_subjects(self) -> set[str]:
        """The subjects that a due shred of this pass names: whose keys it may destroy."""
        from novafabric.pii.envelope import subject_ref  # noqa: PLC0415

        if self._due_ids is None:
            due = [d.item for d in self._due_shreds().values()]
            found = {i.pii_subject_id for i in due if i.pii_subject_id is not None}
            refs = {ref for item in due for ref in item.pii_subject_refs}
            if self._pepper is not None:
                found |= {
                    key.subject_id
                    for key in self._subject_keys()
                    if subject_ref(self._pepper, key.subject_id) in refs
                }
            self._due_ids = found
        return self._due_ids

    def _opened_by(self, item: SweepItem) -> set[str] | None:
        """The subjects whose key opens text of *item*; ``None`` when that cannot be told.

        Only a capsule with an HMAC that no key has under this pepper is read: it may be
        of any subject under another pepper. Any other names whose text it holds.
        """
        from novafabric.pii.envelope import (  # noqa: PLC0415
            CapsuleTextUnreadableError,
            ProbeStopped,
            subject_ref,
            subjects_opened,
        )

        pepper = self._pepper
        if pepper is None or item.path is None or not item.pii_subject_refs:
            return set()  # without the pepper no key is destroyed while a capsule names one
        keys = self._subject_keys()
        if not keys:
            return set()
        named = {subject_ref(pepper, key.subject_id) for key in keys}
        if named.issuperset(item.pii_subject_refs):
            return set()
        try:
            return subjects_opened(
                item.path, keys, due=self._due_subjects(), check=self._probe_check
            )
        except ProbeStopped as stopped:
            raise stopped.error from None
        except CapsuleTextUnreadableError as exc:
            if exc.over_limit:
                self._over_limit.add(item.item_id)
            why = f"{exc.rel}: {exc.why}"
        except Exception as exc:  # noqa: BLE001 — fail closed: the key stays
            why = type(exc).__name__
        log.warning(
            "retention: cannot read the text of capsule %s, so no key is destroyed while it "
            "stays (%s)", item.item_id, why,
        )
        return None

    def _opened_in_inventory(self, item: SweepItem) -> set[str] | None:
        if item.item_id not in self._opened:
            self._opened[item.item_id] = self._opened_by(item)
        return self._opened[item.item_id]

    def _opening(
        self, items: Iterable[SweepItem], item: SweepItem, subject_ids: list[str]
    ) -> list[SweepItem]:
        """The *items* of the inventory, other than *item*, with text that a key of
        *subject_ids* opens."""
        wanted = set(subject_ids)
        if not wanted:
            return []
        return [
            other
            for other in items
            if other.item_id != item.item_id
            and wanted & (self._opened_in_inventory(other) or set())
        ]

    def _due_shreds(self) -> dict[str, PlannedDecision]:
        return {d.item.item_id: d for d in self._plan if _is_due_shred(d)}

    def _check_earlier(self, decision: PlannedDecision, subject_ids: list[str]) -> None:
        """Refuse when the shred of a sibling was not done earlier in this pass.

        It was held, or it failed. Its record is written and says that the key is kept,
        so the key stays, also when the reason for it has ended meanwhile.

        Raises:
            _KeyStillNeededError: the key must stay; it carries the reason to record.
        """
        due = [d.item for d in self._due_shreds().values()]
        # By name only: a due capsule of another pepper is never "done" (its subject is not
        # resolved), and its text goes with the key, as its binding asks.
        siblings = {s.item_id for s in self._carrying(due, decision.item, subject_ids)}
        not_done = self._shred_not_done & siblings
        if not_done:
            raise _KeyStillNeededError(_retained_reason(not_done))

    def _check_all(self, decision: PlannedDecision, subject_ids: list[str]) -> None:
        """Refuse when a lock or hold placed since the plan keeps a capsule of the subject.

        The last look before the key is destroyed, at the item itself and at the siblings,
        whose own turn comes after it. So are the due capsules whose subjects cannot be
        read looked at: any of them may be a sibling. One that is held, or whose check
        fails, is not due for the rest of the pass.

        Raises:
            _KeyStillNeededError: the key must stay; it carries the reason to record.
        """
        due = self._due_shreds()
        item_id = decision.item.item_id
        items = [d.item for d in due.values()]
        siblings = {
            s.item_id
            for s in (
                *self._carrying(items, decision.item, subject_ids),
                *self._opening(items, decision.item, subject_ids),
            )
        }
        unknown = {
            i.item_id
            for i in items
            if i.redaction_manifest_error is not None or self._opened_in_inventory(i) is None
        }
        others = sorted((siblings | unknown) - {item_id})
        held = self._hold_check_all([decision, *(due[other] for other in others)])
        self._shred_due -= held.keys()
        if item_id in held:
            raise _KeyStillNeededError(held[item_id])
        if siblings & held.keys():
            raise _KeyStillNeededError(_retained_reason(siblings & held.keys()))
        if held:
            raise _KeyStillNeededError(inventory_incomplete_reason(sorted(held)))
        self._check_late(decision, subject_ids)
        # Many siblings take a while, and the store read the holds before them.
        if active_erasure_holds(self._hold_roots):
            raise _KeyStillNeededError("legal_hold_active")

    def _check_late(self, decision: PlannedDecision, subject_ids: list[str]) -> None:
        """Refuse when a capsule that arrived or changed since the plan needs the key, or may.

        Also one that a binding covers: nobody was asked about it. One whose subjects
        cannot be read, or not be compared without the pepper, may need it. So may the one
        that now has the name of the capsule this shred is for: the plan was about another.

        Raises:
            _KeyStillNeededError: the key must stay; it carries the reason to record.
        """
        late = self._late_capsules()
        # Read now, not from the inventory's readings: these are new, or have changed.
        opened = {
            item.item_id: self._opened_by(item)
            for item in late.items
            if item.item_id != decision.item.item_id
        }
        carrying = {s.item_id for s in self._carrying(late.items, decision.item, subject_ids)}
        carrying |= {
            item_id for item_id, found in opened.items() if found and found & set(subject_ids)
        }
        if carrying:
            raise _KeyStillNeededError(_retained_reason(carrying))
        unknown = [str(u.path.absolute()) for u in late.unreadable] + [
            str(item.path.absolute()) + self._limit_note(item.item_id)
            for item in late.items
            if item.path is not None
            and (
                item.item_id == decision.item.item_id
                or item.redaction_manifest_error is not None
                or (item.pii_subject_refs and self._pepper is None)
                or opened.get(item.item_id, set()) is None
            )
        ]
        if unknown:
            raise _KeyStillNeededError(inventory_incomplete_reason(sorted(unknown)))

    def _carrying(
        self, items: Iterable[SweepItem], item: SweepItem, subject_ids: list[str]
    ) -> list[SweepItem]:
        """The *items* other than *item* that carry one of *subject_ids*."""
        from novafabric.pii.envelope import subject_ref  # noqa: PLC0415

        ids = set(subject_ids)
        refs = (
            {subject_ref(self._pepper, s) for s in subject_ids}
            if self._pepper is not None
            else set()
        )
        return [
            other
            for other in items
            if other.item_id != item.item_id
            and (other.pii_subject_id in ids or refs.intersection(other.pii_subject_refs))
        ]

    @staticmethod
    def _resolve_subject_refs(store: DEKStore, refs: list[str], pepper: bytes) -> list[str]:
        """Subjects with a live DEK whose ``HMAC(pepper, subject_id)`` is in *refs*."""
        from novafabric.pii.envelope import subject_ref  # noqa: PLC0415

        wanted = set(refs)
        return sorted(
            record.subject_id
            for record in store.list_subjects()
            if subject_ref(pepper, record.subject_id) in wanted
        )

    def _shred_one(
        self, decision: PlannedDecision, store: DEKStore, subject_id: str
    ) -> RetentionActionRecord:
        item_id = decision.item.item_id
        done: list[RetentionActionRecord] = []
        capsule_ids = self._receipt_capsules(decision.item, subject_id)

        def before_destroy(_: ErasureReceipt) -> tuple[str, str]:
            self._check_earlier(decision, [subject_id])
            self._check_all(decision, [subject_id])
            ref = str(self._receipt_path(item_id)) if self._receipt_dir is not None else None
            record = self._new_record(decision, SweepOutcome.APPLIED, erasure_receipt_ref=ref)
            done.append(record)
            # The store keeps it with the receipt when, and only when, the key is deleted.
            return record.record_id, record.model_dump_json(exclude_none=True)

        try:
            result = store.erase_subject(
                subject_id=subject_id,
                capsule_ids=capsule_ids,
                retention_months=self._retention_months,
                hold_roots=self._hold_roots,
                capsule_dirs=self._capsule_dirs(decision.item),
                look=self._look,
                before_destroy=before_destroy,
            )
        except _KeyStillNeededError as exc:
            return self._record(decision, SweepOutcome.SKIPPED, reason=str(exc))
        except KeyError as exc:
            unchecked = getattr(exc, "count", 0)  # UncheckedKeyCopiesError
            if unchecked:
                self.key_copies_left.append(item_id)
            # Already shredded or never registered: idempotent no-op (D2). A receipt of this
            # capsule that names the subject shows the first, and a restore needs it: it
            # skips ``no_dek``.
            receipt = self._covered_this_pass.get((item_id, subject_id)) or self._own_receipt(
                decision.item, subject_id.__eq__
            )
            if receipt is None and unchecked:  # its key may be in one of those files
                return self._record(
                    decision, SweepOutcome.SKIPPED, reason="row_copies_unchecked"
                )
            if receipt is None:
                return self._record(decision, SweepOutcome.APPLIED, reason="no_dek")
            return self._record(
                decision,
                SweepOutcome.APPLIED,
                reason="already_shredded",
                erasure_receipt_ref=str(receipt),
            )
        if isinstance(result, ErasureReceipt):
            self._keys_gone_now.update(result.capsule_ids_affected)
            if result.key_text_may_remain:
                self.key_text_left.append(item_id)
            if result.key_copies_may_remain:
                self.key_copies_left.append(item_id)
            record = self._shredded(done[-1], result)
            self._emit_applied(record)
            return record
        receipt_ref = self._write_receipt(item_id, result)
        if isinstance(result, ErasureHeldReceipt):
            bound = [
                h.hold_id for h in result.holds if h.hold_id.startswith(BINDING_HOLD_PREFIX)
            ]
            # Never APPLIED: a restore replays applied shreds as evidenced erasures.
            return self._record(
                decision,
                SweepOutcome.SKIPPED,
                reason=(
                    f"legal_hold_active: {', '.join(bound[:3])}" if bound else "legal_hold_active"
                ),
                erasure_receipt_ref=receipt_ref,
            )
        return self._record(
            decision,
            SweepOutcome.DEFERRED,
            reason="art17_retention_window",
            erasure_receipt_ref=receipt_ref,
        )

    def _shredded(
        self, record: RetentionActionRecord, receipt: ErasureReceipt, *, late: bool = False
    ) -> RetentionActionRecord:
        """*record* of a key that is gone, with its receipt written.

        The receipt gets the item's name, or the record's own name
        (:func:`shred_receipt_name`) when the first cannot be written or something else is
        there. Whatever is not known to be this subject's receipt is never replaced, and
        never named in the record: a restore would take it for this shred's. So a *late*
        one, and one that cannot be written, always has the record's own name.

        The record stays ``applied`` when the receipt cannot be written: the reason says so,
        and the key store keeps the receipt for the next sweep.
        """
        ref = problem = None
        if self._receipt_dir is not None:
            own = self._receipt_dir / shred_receipt_name(record.record_id)
            ref = str(own)
            try:
                if not late and self._write_item_receipt(record.item_id, receipt):
                    ref = str(self._receipt_path(record.item_id))
                else:
                    atomic_write_bytes(own, _receipt_bytes(receipt), mode=0o600)
            except OSError as exc:
                self.storage_full = self.storage_full or caused_by_full_volume(exc)
                log.warning("retention: the receipt of a shred is not written: %s", exc)
                problem = f"{RECEIPT_NOT_WRITTEN}: {ref}: {exc.strerror or exc}"
                self.receipts_missing.append(record.item_id)
        if problem is None:
            self._receipt_written.add(record.record_id)
        if ref is not None:
            for capsule in receipt.capsule_ids_affected:
                self._covered_this_pass[(capsule, receipt.subject_id)] = ref
        if self._pepper is not None and ref is not None:
            from novafabric.pii.envelope import subject_ref  # noqa: PLC0415

            self._shredded_this_pass[subject_ref(self._pepper, receipt.subject_id)] = ref
        return record.model_copy(
            update={"erasure_receipt_ref": ref, "reason": problem or record.reason}
        )

    def _write_item_receipt(self, item_id: str, receipt: ErasureReceipt) -> bool:
        """Write ``<item_id>.receipt.json``, unless that is not possible, or not safe."""
        try:
            path = self._receipt_path(item_id)
            if os.path.lexists(path):
                there = _receipt_at(path)
                if there is None or there.subject_id != receipt.subject_id:
                    return False
            atomic_write_bytes(path, _receipt_bytes(receipt), mode=0o600)
        except (OSError, ValueError) as exc:  # ValueError: a link, which is not followed
            log.warning("retention: the receipt of a shred gets the record's name: %s", exc)
            return False
        return True

    def _own_receipt(self, item: SweepItem, is_subject: Callable[[str], bool]) -> Path | None:
        """The receipt of a shred of *item* and of the subject it names, if there is one.

        *is_subject* says whether a subject id is that subject. The receipt with the item's
        name can be of another one, whose capsule had the name before. One that cannot be
        read, or that was made with another pepper, shows nothing. Else the newest receipt
        of a sweep that lists the capsule: of one that destroyed a key covering several.
        """
        path = self._receipt_path(item.item_id)
        with suppress(OSError):
            there = _receipt_at(path)
            if there and is_subject(there.subject_id):
                return path
        if self._named_receipts is None:
            self._named_receipts = self._read_sweep_receipts()
        named = self._named_receipts.get(item.item_id, {})
        return next((found[2] for subject, found in named.items() if is_subject(subject)), None)

    def _read_sweep_receipts(self) -> dict[str, dict[str, tuple[float, bool, Path]]]:
        """capsule -> subject -> ``(erased at, named after a record, path)`` of the receipts.

        Only those that a sweep wrote: they have the name of a record, or of a capsule they
        list. A receipt of the erasure queue has neither; no shred record owns it, so a
        restore could not use a record that names it.
        """
        found: dict[str, dict[str, tuple[float, bool, Path]]] = {}
        folder = self._receipt_dir
        for path in sorted(folder.glob("*.receipt.json")) if folder else []:
            receipt = None
            with suppress(OSError):  # one that cannot be read shows nothing
                receipt = None if path.is_symlink() else _receipt_at(path)
            if receipt is None:
                continue
            of_record = fnmatchcase(path.name, shred_receipt_name("*"))
            stem = path.name.removesuffix(".receipt.json")
            if not of_record and stem not in receipt.capsule_ids_affected:
                continue
            # At one time, the one with the record's name: it is what the record names.
            entry = (receipt.erased_at.timestamp(), of_record, path)
            for capsule in receipt.capsule_ids_affected:
                subjects = found.setdefault(capsule, {})
                if subjects.get(receipt.subject_id, entry) <= entry:
                    subjects[receipt.subject_id] = entry
        return found

    def _record_earlier_shreds(self) -> None:
        """Put on record the keys that earlier sweeps and erasures destroyed without saying so.

        Such a sweep was cut off, or could not write the receipt or the audit entry. The
        plan is not asked: the capsule may be locked or gone by now, the key is gone anyway.
        So was an erasure by command, route or queue that still has its note.
        """
        store, audit = self._dek_store, self._audit_log
        if store is None or audit is None:
            return
        self.recorded_erasures, self.erasures_left = record_pending_erasures(store, audit)
        rows = store.unrecorded_erasures()
        if not rows:
            return
        on_record = {
            (entry.get("details") or {}).get("record_id")
            for entry in audit.select([AuditEventType.RETENTION_ACTION])
        }
        for record_id, receipt_json, record_json in rows:
            note = read_erasure_note(record_json)
            if note is not None and note.record_id == record_id:
                try:  # an entry that could not be written stays; this one never can be
                    ErasureReceipt.model_validate_json(receipt_json)
                except ValueError:
                    self.unusable_notes.append(str(record_id))
                continue
            try:
                record = RetentionActionRecord.model_validate_json(record_json)
                receipt = ErasureReceipt.model_validate_json(receipt_json)
            except ValueError:  # its text is not shown: it can name the subject
                record = None
            if record is None or record.record_id != record_id:
                self.unusable_notes.append(str(record_id))
                continue
            record = self._shredded(record, receipt, late=True)
            if receipt.key_copies_may_remain:
                self.key_copies_left.append(record.item_id)
            if record_id in on_record:
                self._forget_shred(record_id)
                continue
            self._keys_gone_now.update(receipt.capsule_ids_affected)
            self._emit_applied(record)
            self._finish([record], self.recorded_late, dry_run=False)

    def _forget_shred(self, record_id: str) -> None:
        """Drop the note of a shred whose receipt is written, now that it is on record."""
        if self._dek_store is None or record_id not in self._receipt_written:
            return
        try:
            self._dek_store.forget_erasure(record_id)
        except (sqlite3.Error, OSError) as exc:  # the next sweep finds the entry, and drops it
            log.warning("retention: the note of a recorded shred stays: %s", exc)

    def _receipt_path(self, item_id: str, suffix: str = "receipt.json") -> Path:
        """``<receipt_dir>/<item_id>.<suffix>``, refused unless it stays a direct child.

        *item_id* is the capsule's directory name, but a receipt path is never
        built from an id holding a separator or ``..``: it could write outside the
        receipt directory, or match another capsule's receipt (``already_shredded``).

        Raises:
            ValueError: the id is not one path segment, the receipt is a link, or
                it does not resolve directly inside the receipt directory.
        """
        base = self._receipt_dir if self._receipt_dir is not None else Path(".")
        return safe_child(base, item_id, field="item_id", suffix=f".{suffix}")

    def _write_receipt(
        self,
        item_id: str,
        result: ErasureDeferredReceipt | ErasureHeldReceipt,
    ) -> str | None:
        if self._receipt_dir is None:
            return None
        held = isinstance(result, ErasureHeldReceipt)
        suffix = "held.receipt.json" if held else "deferred.receipt.json"
        path = self._receipt_path(item_id, suffix)
        atomic_write_bytes(path, _receipt_bytes(result), mode=0o600)
        return str(path)
