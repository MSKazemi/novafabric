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
from collections.abc import Callable, Iterable
from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from novafabric._safe_path import safe_child
from novafabric._storage_full import caused_by_full_volume
from novafabric.audit import AuditEventType, AuditLog, audit_room
from novafabric.pii.dek import (
    DEKStore,
    ErasureDeferredReceipt,
    ErasureHeldReceipt,
    ErasureReceipt,
)
from novafabric.retention.derived import (
    RunIdDirs,
    drop_derived_rows,
    graph_entry,
    not_erased,
    scrub,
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
)
from novafabric.retention.sweep import (
    EXPIRED_MARKER,
    SEALED_SKIPPED,
    is_sealed,
    read_seal_root_digest,
    within_retention,
)
from novafabric.server import capsule_delete

log = logging.getLogger(__name__)

#: Re-check run immediately before each destructive action: returns why the item
#: is held *now* (``"legal_hold_active: <ids>"``, ``"worm_hold"``), or ``None``.
HoldCheck = Callable[[PlannedDecision], "str | None"]

#: How many capsules an ``inventory_incomplete`` reason names; the rest are counted.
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
        self._pepper = pepper
        self._include_sealed = include_sealed
        self._shred_siblings: list[SweepItem] = []
        self._shred_unreadable: list[str] = []
        self._shred_due: set[str] = set()
        self._shredded_this_pass: dict[str, str] = {}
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
        """Default re-check: active holds, read fresh (any registry's for a purge)."""
        from novafabric.retention.holds import active_hold_ids  # noqa: PLC0415

        registry = None if decision.action is RetentionAction.PURGE else self._registry
        ids = active_hold_ids(registry, extra_roots=self._hold_roots)
        return f"legal_hold_active: {', '.join(ids)}" if ids else None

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
        self._shred_due = {
            d.item.item_id
            for d in plan
            if d.decision is Decision.DUE and d.action is RetentionAction.CRYPTO_SHRED
        }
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
        waiting: list[RetentionActionRecord] = []  # in order, not yet in the audit log
        try:
            for decision in plan:
                if decision.decision is Decision.DUE:
                    if limit is not None and applied_count >= limit:
                        continue  # carried to the next pass (D2)
                    applied_count += 1
                refused_before = self._refused
                record = self._dispatch(decision, dry_run=dry_run)
                # A standing refusal must not use up --limit on every pass.
                applied_count -= self._refused - refused_before
                waiting.append(record)
                if not self._gone or len(waiting) >= group:
                    self._finish(waiting, records, dry_run=dry_run)
        finally:  # Ctrl-C too: what was purged is purged, and must be on record
            self._finish(waiting, records, dry_run=dry_run)
        if self._purged:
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
                self._external.purge([d.item.item_id for d in gone if self._still_free(d)])
        finally:
            for record in done:
                cleared = self._external.cleared(record.item_id)
                if record.not_erased and cleared:
                    left = [store for store in record.not_erased if store not in cleared]
                    record = record.model_copy(update={"not_erased": left or None})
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

    def _still_free(self, decision: PlannedDecision) -> bool:
        """Whether the hold check, which also knows ``--worm-db``, still passes."""
        try:
            return not self._hold_check(decision)
        except Exception:  # noqa: BLE001 — fail closed: the rows stay and are named
            return False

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
        # ADR-0137 lifecycle event. Only the APPLIED outcome counts as
        # "retention applied": emitting for SKIPPED/HELD/DRY_RUN/ERROR would
        # make a consumer counting deletions over-count, which is the number a
        # retention consumer is most likely to trust.
        if outcome is SweepOutcome.APPLIED:
            from novafabric.events.lifecycle_sources import (  # noqa: PLC0415
                emit_retention_applied,
            )

            emit_retention_applied(
                item_id=decision.item.item_id,
                item_kind=str(decision.item.item_kind),
                action=str(decision.action),
                binding_id=decision.binding_id,
                reason=reason if reason is not None else decision.reason,
            )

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
                self._shred_refusal(decision.item)
                if decision.action is RetentionAction.CRYPTO_SHRED
                else None
            )
            if refusal is not None:
                return self._record(decision, SweepOutcome.SKIPPED, reason=refusal)
            return self._record(decision, SweepOutcome.DRY_RUN)

        # D4 at apply time: the plan's hold snapshot may be stale.
        try:
            held = self._hold_check(decision)
        except Exception as exc:  # noqa: BLE001 — fail closed, never destroy on doubt
            log.warning(
                "retention: hold re-check failed for %s, skipping: %s",
                decision.item.item_id,
                exc,
            )
            return self._record(
                decision, SweepOutcome.SKIPPED, reason=f"hold_check_failed: {exc}"
            )
        if held:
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
                    return self._apply_purge(decision)
                return self._apply_crypto_shred(decision)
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
        """Why the other delete paths would refuse this purge, or ``None``.

        The planner reads only its own registry's policies and WORM databases, but a
        capsule belongs to no registry. This adds the checks of
        ``DELETE /v0/capsules``: WORM locks, ``deletion_mode`` and
        ``retention_days`` of every registry. It only ever refuses more.
        """
        path = decision.item.path
        if decision.action is not RetentionAction.PURGE or path is None or not path.is_dir():
            return None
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

    # ------------------------------------------------------------------
    # Actions (each dispatches to an existing mechanism)
    # ------------------------------------------------------------------

    def _apply_expire(self, decision: PlannedDecision) -> RetentionActionRecord:
        path = decision.item.path
        if path is None or not path.is_dir():
            return self._record(decision, SweepOutcome.APPLIED, reason="already_absent")
        marker = path / EXPIRED_MARKER
        if marker.exists():  # terminal no-op (D2)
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

    def _apply_purge(self, decision: PlannedDecision) -> RetentionActionRecord:
        path = decision.item.path
        if path is None or not path.is_dir():
            return self._record(
                decision,
                SweepOutcome.APPLIED,
                reason="already_absent",
                not_erased=not_erased(),
            )
        seal_digest: str | None = None
        # Re-checked here, not trusted from the plan: a seal may have been added since.
        if is_sealed(path):
            if not self._include_sealed:
                return self._record(decision, SweepOutcome.SKIPPED, reason=SEALED_SKIPPED)
            seal_digest = read_seal_root_digest(path)
            if seal_digest is None:
                # The record must keep the integrity evidence of what was destroyed.
                return self._record(
                    decision, SweepOutcome.SKIPPED, reason="seal_root_digest_unavailable"
                )
        graph = graph_entry(path)  # before the delete moves it
        known = self._known_run_ids()
        left: list[str] = []  # local stores that keep rows of the run
        # The other delete paths' core: moved aside first, and a failure to drop the
        # rows puts the capsule back for the next sweep.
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
        )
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
        if item.pii_subject_id is not None:
            subject_ids = [item.pii_subject_id]
        elif self._pepper is None:
            return self._record(decision, SweepOutcome.SKIPPED, reason="pii_pepper_unavailable")
        else:
            subject_ids = self._resolve_subject_refs(store, item.pii_subject_refs, self._pepper)
            if not subject_ids:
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
                receipt = self._receipt_path(item.item_id)
                if receipt.is_file():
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
                reason="subject_in_retained_capsule: " + ", ".join(sorted(retained)),
            )
        records = [self._shred_one(decision, store, subject_id) for subject_id in subject_ids]
        # The least final outcome speaks for the item: held > error > deferred > applied.
        for outcome in (SweepOutcome.SKIPPED, SweepOutcome.ERROR, SweepOutcome.DEFERRED):
            for record in records:
                if record.outcome is outcome:
                    return record
        return records[0]

    def _shred_refusal(self, item: SweepItem) -> str | None:
        """Why no crypto-shred of *item* may destroy a key, judged from the inventory.

        One check for both apply and the dry-run preview (``plan``,
        ``apply --dry-run``, ``status``), so a preview never shows an action
        apply then refuses: ``redaction_manifest_unreadable`` when the item's own
        bookkeeping is unusable, ``inventory_incomplete: <capsules>`` when it
        names a subject and a capsule whose subjects are unknown is present.
        ``None`` for an item with no subject (no key to destroy, ``no_dek``).
        """
        if item.redaction_manifest_error is not None:
            return "redaction_manifest_unreadable"
        if item.pii_subject_id is None and not item.pii_subject_refs:
            return None
        unknown = self._unknown_siblings(item)
        return inventory_incomplete_reason(unknown) if unknown else None

    def _unknown_siblings(self, item: SweepItem) -> list[str]:
        """Capsules whose subjects are unknown and that a shred of *item* could harm.

        Every capsule whose manifest could not be read, plus every other readable
        item whose ``redaction_manifest.json`` is unusable and that is not itself
        due for crypto-shred in this plan.
        """
        torn = {
            other.item_id
            for other in self._shred_siblings
            if other.item_id != item.item_id
            and other.redaction_manifest_error is not None
            and other.item_id not in self._shred_due
        }
        return sorted(torn.union(self._shred_unreadable))

    def _retained_siblings(self, item: SweepItem, subject_ids: list[str]) -> set[str]:
        """Other inventory items carrying one of *subject_ids* that are not due to shred."""
        from novafabric.pii.envelope import subject_ref  # noqa: PLC0415

        ids = set(subject_ids)
        refs = (
            {subject_ref(self._pepper, s) for s in subject_ids}
            if self._pepper is not None
            else set()
        )
        return {
            other.item_id
            for other in self._shred_siblings
            if other.item_id != item.item_id
            and other.item_id not in self._shred_due
            and (other.pii_subject_id in ids or refs.intersection(other.pii_subject_refs))
        }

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
        try:
            result = store.erase_subject(
                subject_id=subject_id,
                capsule_ids=[decision.item.item_id],
                retention_months=self._retention_months,
                hold_roots=self._hold_roots,
            )
        except KeyError:
            # Already shredded or never registered: idempotent no-op (D2).
            return self._record(decision, SweepOutcome.APPLIED, reason="no_dek")
        receipt_ref = self._write_receipt(decision.item.item_id, result)
        if isinstance(result, ErasureHeldReceipt):
            # Never APPLIED: a restore replays applied shreds as evidenced erasures.
            return self._record(
                decision,
                SweepOutcome.SKIPPED,
                reason="legal_hold_active",
                erasure_receipt_ref=receipt_ref,
            )
        if isinstance(result, ErasureDeferredReceipt):
            return self._record(
                decision,
                SweepOutcome.DEFERRED,
                reason="art17_retention_window",
                erasure_receipt_ref=receipt_ref,
            )
        if self._pepper is not None and receipt_ref is not None:
            from novafabric.pii.envelope import subject_ref  # noqa: PLC0415

            self._shredded_this_pass[subject_ref(self._pepper, subject_id)] = receipt_ref
        return self._record(
            decision, SweepOutcome.APPLIED, erasure_receipt_ref=receipt_ref
        )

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
        result: ErasureReceipt | ErasureDeferredReceipt | ErasureHeldReceipt,
    ) -> str | None:
        if self._receipt_dir is None:
            return None
        self._receipt_dir.mkdir(parents=True, exist_ok=True)
        if isinstance(result, ErasureHeldReceipt):
            suffix = "held.receipt.json"
        elif isinstance(result, ErasureDeferredReceipt):
            suffix = "deferred.receipt.json"
        else:
            suffix = "receipt.json"
        path = self._receipt_path(item_id, suffix)
        path.write_text(result.model_dump_json(indent=2) + "\n", encoding="utf-8")
        return str(path)
