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

"""Protected-label maker-checker registry operations (ADR-0114).

Extends the ADR-0113 deployment-label layer with three **additive** tables:

* ``asset_label_protection`` — append-only protect/unprotect events; the
  current setting is a projection (newest row per ``(asset_name, label)``).
* ``asset_label_pending_moves`` — one row per in-flight protected move
  (state machine ``pending → applied | rejected | expired``).
* ``asset_label_move_approvals`` — append-only checker decisions, each
  Ed25519-signed via the ADR-0058 keyring.

Invariants (ADR-0114 D1–D3; spec ``the private design/spec/protected-labels-v0.md``):

* **Two-principal rule, bound to the signer trust list** — the maker and every
  checker sign with an **existing** keyring key (never minted on this path) that
  the ADR-0312 signer trust list (``NOVAFABRIC_PROMOTE_SIGNERS`` →
  ``$NOVAFABRIC_HOME/promote-signers.yaml``) binds to the claimed identity, with
  the ``proposer`` role for the maker and ``approver`` for a checker. An approval
  is refused when the checker's **bound** identity or key fingerprint equals the
  maker's (mirrors :func:`novafabric.registry.service.approve_promotion`). The
  stored maker signature is re-verified at approve time, and only approvals that
  verify against the trust list count — once per bound identity.
* **Policy gate** — ``pending → applied`` additionally requires the
  snapshotted ``policy_ref`` Rego policy (ADR-0019) to allow; ``policy_ref``
  absent means the built-in default policy (exactly the distinctness
  invariants, enforced in code — local-first, no OPA needed). A ``policy_ref``
  is stored as an absolute path; a blank or relative stored one refuses. Every
  decision of the gate, allow or deny, is written to the audit log.
* **Atomic apply** — the ``asset_label_history`` audit row (ADR-0113,
  sharing the pending move's ULID as ``move_id``) and the state transition
  commit in one SQLite transaction; a protected label is never half-moved.
* **Free labels unchanged** — no protection record means
  :func:`novafabric.registry.labels.set_label` behaves exactly as ADR-0113.
"""

from __future__ import annotations

import getpass
import hashlib
import json
import logging
import os
import sqlite3
import stat
import uuid
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from novafabric._decode_error import without_document
from novafabric.audit import AuditEventType, AuditLog, resolve_audit_log_path
from novafabric.capture._ulid import new_ulid
from novafabric.policy import PolicyDecision
from novafabric.registry import labels as _labels
from novafabric.registry.labels import (
    LabelError,
    LabelTargetNotFoundError,
    ReservedLabelError,
)
from novafabric.registry.read_only import RowLimit, reading, stored_rows
from novafabric.registry.signers import (
    InvalidSignatureError,
    SignerTrustList,
    SignerVerificationError,
    TrustedSigner,
    load_signer_trust_list,
)
from novafabric.registry.store import spec_digest
from novafabric.spec.asset_labels import (
    RESERVED_LABEL_LATEST,
    validate_label_name,
)
from novafabric.spec.protected_labels import (
    TERMINAL_MOVE_STATES,
    LabelProtectionConfig,
    PendingLabelMove,
)
from novafabric.trust.keyring import ensure_keypair, sign_payload

logger = logging.getLogger(__name__)


class NotProtectedError(LabelError):
    """``propose-move`` on a free label — use ``nova label set`` instead."""


class PendingMoveExistsError(LabelError):
    """A non-terminal pending move already exists for this (asset, label)."""


class PendingMoveNotFoundError(LabelError):
    """No pending move matches the requested ``move_id``."""


class MoveStateError(LabelError):
    """The move is in a terminal state (``applied``/``rejected``/``expired``)."""


class SelfApprovalError(LabelError):
    """SoD violation: the checker matches the maker (identity or keypair)."""


class ProtectionRelaxationRequiresApprovalError(LabelError):
    """Removing or weakening protection on a protected label needs maker-checker.

    Unprotecting, lowering ``required_approvals`` or replacing an existing
    ``policy_ref`` would let one person switch the two-person rule off, move the
    label, and switch it back on. Use :func:`propose_protection_change`.
    """


class PendingProtectionChangeExistsError(LabelError):
    """A pending protection change already exists for this (asset, label)."""


class ProtectionChangeNotFoundError(LabelError):
    """No protection change matches the requested ``change_id``."""


class PolicyAuditUnavailableError(LabelError):
    """The policy decision cannot be recorded, so the move is not decided."""


#: The largest count an SQLite ``INTEGER`` column holds.
_MAX_APPROVALS = 2**63 - 1

_PROTECTED_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS asset_label_protection (
    event_id           TEXT PRIMARY KEY,
    schema_version     TEXT NOT NULL,
    asset_name         TEXT NOT NULL,
    label              TEXT NOT NULL,
    protected          INTEGER NOT NULL,
    required_approvals INTEGER NOT NULL,
    policy_ref         TEXT,
    note               TEXT,
    created_by         TEXT NOT NULL,
    created_at         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_asset_label_protection_key
    ON asset_label_protection(asset_name, label, created_at DESC);
CREATE TRIGGER IF NOT EXISTS trg_asset_label_protection_no_update
    BEFORE UPDATE ON asset_label_protection
    BEGIN SELECT RAISE(ABORT, 'asset_label_protection is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_asset_label_protection_no_delete
    BEFORE DELETE ON asset_label_protection
    BEGIN SELECT RAISE(ABORT, 'asset_label_protection is append-only'); END;

CREATE TABLE IF NOT EXISTS asset_label_pending_moves (
    move_id            TEXT PRIMARY KEY,
    schema_version     TEXT NOT NULL,
    asset_name         TEXT NOT NULL,
    label              TEXT NOT NULL,
    from_version       TEXT,
    proposed_version   TEXT NOT NULL,
    proposed_by        TEXT NOT NULL,
    proposer_key_fp    TEXT NOT NULL,
    proposer_sig       TEXT NOT NULL,
    proposed_at        TEXT NOT NULL,
    reason             TEXT,
    policy_ref         TEXT,
    required_approvals INTEGER NOT NULL,
    state              TEXT NOT NULL,
    expires_at         TEXT,
    evidence_ref       TEXT,
    applied_at         TEXT
);
CREATE INDEX IF NOT EXISTS idx_asset_label_pending_moves_key
    ON asset_label_pending_moves(asset_name, label, state);
CREATE TRIGGER IF NOT EXISTS trg_asset_label_pending_moves_no_delete
    BEFORE DELETE ON asset_label_pending_moves
    BEGIN SELECT RAISE(ABORT, 'asset_label_pending_moves rows are never deleted'); END;

CREATE TABLE IF NOT EXISTS asset_label_move_approvals (
    approval_id     TEXT PRIMARY KEY,
    move_id         TEXT NOT NULL,
    approver        TEXT NOT NULL,
    approver_key_fp TEXT NOT NULL,
    approver_sig    TEXT NOT NULL,
    decision        TEXT NOT NULL,
    note            TEXT,
    approved_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_asset_label_move_approvals_move
    ON asset_label_move_approvals(move_id, approved_at);
CREATE TRIGGER IF NOT EXISTS trg_asset_label_move_approvals_no_update
    BEFORE UPDATE ON asset_label_move_approvals
    BEGIN SELECT RAISE(ABORT, 'asset_label_move_approvals is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_asset_label_move_approvals_no_delete
    BEFORE DELETE ON asset_label_move_approvals
    BEGIN SELECT RAISE(ABORT, 'asset_label_move_approvals is append-only'); END;

-- Maker-checker for relaxing a protection (unprotect, fewer approvals, another
-- policy). base_* snapshot the protection in force when the change was proposed:
-- its event id (a change applies only on top of exactly that config) and its
-- required_approvals (the quorum the relaxation needs).
CREATE TABLE IF NOT EXISTS asset_label_protection_changes (
    change_id               TEXT PRIMARY KEY,
    schema_version          TEXT NOT NULL,
    asset_name              TEXT NOT NULL,
    label                   TEXT NOT NULL,
    base_event_id           TEXT NOT NULL,
    base_required_approvals INTEGER NOT NULL,
    protected               INTEGER NOT NULL,
    required_approvals      INTEGER NOT NULL,
    policy_ref              TEXT,
    note                    TEXT,
    proposed_by             TEXT NOT NULL,
    proposer_key_fp         TEXT NOT NULL,
    proposer_sig            TEXT NOT NULL,
    proposed_at             TEXT NOT NULL,
    state                   TEXT NOT NULL,
    applied_at              TEXT,
    applied_event_id        TEXT
);
CREATE INDEX IF NOT EXISTS idx_asset_label_protection_changes_key
    ON asset_label_protection_changes(asset_name, label, state);
CREATE TRIGGER IF NOT EXISTS trg_asset_label_protection_changes_no_delete
    BEFORE DELETE ON asset_label_protection_changes
    BEGIN SELECT RAISE(ABORT, 'asset_label_protection_changes rows are never deleted'); END;

CREATE TABLE IF NOT EXISTS asset_label_protection_change_approvals (
    approval_id     TEXT PRIMARY KEY,
    change_id       TEXT NOT NULL,
    approver        TEXT NOT NULL,
    approver_key_fp TEXT NOT NULL,
    approver_sig    TEXT NOT NULL,
    decision        TEXT NOT NULL,
    note            TEXT,
    approved_at     TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_asset_label_protection_change_approvals_change
    ON asset_label_protection_change_approvals(change_id, approved_at);
CREATE TRIGGER IF NOT EXISTS trg_asset_label_protection_change_approvals_no_update
    BEFORE UPDATE ON asset_label_protection_change_approvals
    BEGIN SELECT RAISE(ABORT, 'asset_label_protection_change_approvals is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_asset_label_protection_change_approvals_no_delete
    BEFORE DELETE ON asset_label_protection_change_approvals
    BEGIN SELECT RAISE(ABORT, 'asset_label_protection_change_approvals is append-only'); END;
"""


def ensure_protected_schema(conn: sqlite3.Connection) -> None:
    """Create the additive protected-label tables (idempotent, additive-only)."""
    conn.executescript(_PROTECTED_SCHEMA_SQL)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _lock_for_write(conn: sqlite3.Connection) -> None:
    """Take the write lock before reading the state a decision is made from.

    Without it two writers both judge the old state and the later one overwrites
    the earlier: an approval applied a move another checker had just rejected.
    Closing without a commit rolls back.
    """
    conn.execute("BEGIN IMMEDIATE")


def _records(
    conn: sqlite3.Connection,
    table: str,
    which: str,
    params: list[str],
    limit: RowLimit | None,
    record: Callable[[sqlite3.Connection, sqlite3.Row, RowLimit | None], dict[str, Any]],
) -> list[dict[str, Any]]:
    """The *record* of each row, up to *limit*. One without all its approvals is left out."""
    records = []
    for row in stored_rows(conn, table, which, tuple(params), limit):
        found = record(conn, row, limit)
        if limit is not None and limit.is_full:
            break
        records.append(found)
    return records


def _open(db_path: Path | None, *, read: bool = False) -> sqlite3.Connection:
    conn = _labels._open(db_path, read=read)
    ensure_protected_schema(conn)
    return conn


# ---------------------------------------------------------------------------
# Signature pre-images (deterministic, so signatures stay verifiable)
# ---------------------------------------------------------------------------


def proposal_payload(
    move_id: str,
    asset_name: str,
    label: str,
    from_version: str | None,
    proposed_version: str,
    proposed_at: str,
    *,
    spec_sha256: str,
) -> bytes:
    """The canonical bytes the maker signs when proposing a move.

    Scheme v2 also covers *spec_sha256*, the :func:`spec_digest` of the proposed
    version's stored content, so content swapped under that version before approval
    no longer verifies. v1 signed the version string only.
    """
    return (
        f"label-move/v2|{move_id}|{asset_name}:{label}|"
        f"{from_version or ''}->{proposed_version}|{proposed_at}|{spec_sha256}"
    ).encode()


def approval_payload(
    move_id: str, decision: str, approver: str, approved_at: str, *, spec_sha256: str
) -> bytes:
    """The canonical bytes a checker signs when approving/rejecting.

    *spec_sha256* is the content the checker saw (scheme v2); a rejection of a move
    whose target is gone signs an empty digest.
    """
    return (
        f"label-move-approval/v2|{move_id}|{decision}|{approver}|{approved_at}|{spec_sha256}"
    ).encode()


# ---------------------------------------------------------------------------
# Record builders (schema-shaped, validated through the pydantic models)
# ---------------------------------------------------------------------------


def _config_record(row: sqlite3.Row) -> dict[str, Any]:
    return LabelProtectionConfig(
        schema_version="0.1.0",
        asset_name=row["asset_name"],
        label=row["label"],
        protected=bool(row["protected"]),
        required_approvals=row["required_approvals"],
        policy_ref=row["policy_ref"],
        created_by=row["created_by"],
        created_at=row["created_at"],
        note=row["note"],
    ).model_dump(mode="json", exclude_none=True)


def _move_record(
    conn: sqlite3.Connection, row: sqlite3.Row, limit: RowLimit | None = None
) -> dict[str, Any]:
    approvals = [
        {
            "approver": a["approver"],
            "approved_at": a["approved_at"],
            "decision": a["decision"],
            "approver_key_fp": a["approver_key_fp"],
            "approver_signature": a["approver_sig"],
            "note": a["note"],
        }
        for a in stored_rows(
            conn,
            "asset_label_move_approvals",
            "WHERE move_id = ? ORDER BY approved_at, rowid",
            (row["move_id"],),
            limit,
            every_row=True,
        )
    ]
    record = PendingLabelMove(
        schema_version="0.1.0",
        move_id=row["move_id"],
        asset_name=row["asset_name"],
        label=row["label"],
        from_version=row["from_version"],
        proposed_version=row["proposed_version"],
        proposed_by=row["proposed_by"],
        proposer_key_fp=row["proposer_key_fp"],
        proposer_signature=row["proposer_sig"],
        proposed_at=row["proposed_at"],
        state=row["state"],
        approvals=approvals,  # type: ignore[arg-type]
        reason=row["reason"],
        policy_ref=row["policy_ref"],
        required_approvals=row["required_approvals"],
        expires_at=row["expires_at"],
        evidence_ref=row["evidence_ref"],
        applied_at=row["applied_at"],
    ).model_dump(mode="json", exclude_none=True)
    # from_version is required-but-nullable in the schema — keep it present.
    record.setdefault("from_version", None)
    return record


# ---------------------------------------------------------------------------
# Protection configuration (ADR-0114 D1)
# ---------------------------------------------------------------------------


def _protection_row(
    conn: sqlite3.Connection, asset_name: str, label: str
) -> sqlite3.Row | None:
    """Projection: the newest protection event for ``(asset_name, label)``."""
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM asset_label_protection WHERE asset_name = ? AND label = ? "
        "ORDER BY created_at DESC, rowid DESC LIMIT 1",
        (asset_name, label),
    ).fetchone()
    return row


def active_protection(
    conn: sqlite3.Connection, asset_name: str, label: str
) -> dict[str, Any] | None:
    """The active protection config, or ``None`` if the label is free.

    Called by :func:`novafabric.registry.labels.set_label` (lazy import) to
    refuse direct sets on protected labels; ensures its own schema so a
    pre-0114 database answers "free" instead of erroring. Inside a transaction
    the caller must have ensured the schema: ``executescript`` would commit.
    """
    if not conn.in_transaction:
        ensure_protected_schema(conn)
    row = _protection_row(conn, asset_name, label)
    if row is None or not row["protected"]:
        return None
    return _config_record(row)


def protected_labels_pointing_at(
    conn: sqlite3.Connection, asset_name: str, version: str
) -> list[str]:
    """Protected labels of *asset_name* that currently point at *version*.

    A label records a version number, not the row behind it, so removing that
    version or registering it anew changes what the label serves without any
    checker. The caller has ensured the label and protection schemas and holds
    the write lock.
    """
    held: list[str] = []
    for (label,) in conn.execute(
        "SELECT DISTINCT label FROM asset_label_protection "
        "WHERE asset_name = ? ORDER BY label",
        (asset_name,),
    ).fetchall():
        pointer = _labels._current_pointer_row(conn, asset_name, label)
        if (
            pointer is not None
            and pointer["target_version"] == version
            and active_protection(conn, asset_name, label) is not None
        ):
            held.append(label)
    return held


def _anchored_policy_ref(policy_ref: str | None) -> str | None:
    """*policy_ref* as it is stored: absent, or an absolute path.

    A relative path is anchored at the directory of whoever names it, so every
    checker later reads that one file, wherever they run from. ``..`` is kept:
    collapsing it as text would name another file behind a symlink.

    Raises:
        ValueError: empty or blank, such as an unset shell variable.
    """
    if policy_ref is None:
        return None
    if not policy_ref.strip():
        raise ValueError(
            "policy_ref must not be empty or blank; leave it out "
            "(no --policy-ref) for the built-in default policy"
        )
    if Path(policy_ref).is_absolute():
        return policy_ref
    return str(Path.cwd() / policy_ref)


def protect_label(
    asset_name: str,
    label: str,
    *,
    protected: bool = True,
    required_approvals: int = 1,
    policy_ref: str | None = None,
    note: str | None = None,
    created_by: str | None = None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Protect a label, or raise its protection, appending a config event row.

    Protecting an already-assigned label does not move it — it only governs
    future moves. Protecting a free label, raising ``required_approvals`` or
    adding a ``policy_ref`` is a single-actor action.

    Relaxing an **active** protection — ``protected=False``, fewer
    ``required_approvals``, or a different or removed ``policy_ref`` — is refused
    here: it needs the maker-checker of :func:`propose_protection_change` +
    :func:`approve_protection_change`. Any in-flight pending move keeps resolving
    under its propose-time snapshot (spec §Edge cases).

    A relative *policy_ref* is stored as an absolute path, anchored at the
    current directory.

    Raises:
        ProtectionRelaxationRequiresApprovalError: the change would relax an
            active protection.
        ValueError: *policy_ref* is empty or blank.
    """
    validate_label_name(label)
    if label == RESERVED_LABEL_LATEST:
        raise ReservedLabelError(
            "'latest' is auto-maintained by the registry and cannot be protected."
        )
    if required_approvals < 1:
        raise ValueError("required_approvals must be >= 1")
    if required_approvals > _MAX_APPROVALS:
        raise ValueError(f"required_approvals must be at most {_MAX_APPROVALS}")
    policy_ref = _anchored_policy_ref(policy_ref)
    conn = _open(db_path)
    try:
        _lock_for_write(conn)
        current = _protection_row(conn, asset_name, label)
        if is_protection_relaxation(
            current,
            protected=protected,
            required_approvals=required_approvals,
            policy_ref=policy_ref,
        ):
            assert current is not None  # a relaxation needs an active protection
            raise ProtectionRelaxationRequiresApprovalError(
                f"'{label}' on '{asset_name}' is protected "
                f"(required approvals: {current['required_approvals']}"
                + (
                    f", policy: {current['policy_ref']!r}"
                    if current["policy_ref"] is not None
                    else ""
                )
                + "). Removing or weakening that protection needs the same maker-checker "
                "as a move (ADR-0114): propose it with propose_protection_change "
                "(`nova label protect ... --identity <maker>`) and have distinct "
                "checkers approve it (`nova label approve-move`)."
            )
        conn.execute(
            """
            INSERT INTO asset_label_protection
                (event_id, schema_version, asset_name, label, protected,
                 required_approvals, policy_ref, note, created_by, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                new_ulid(),
                "0.1.0",
                asset_name,
                label,
                1 if protected else 0,
                required_approvals,
                policy_ref,
                note,
                created_by or getpass.getuser(),
                _labels._now_not_before(current["created_at"] if current else None),
            ),
        )
        conn.commit()
        row = _protection_row(conn, asset_name, label)
        assert row is not None  # just inserted
        return _config_record(row)
    finally:
        conn.close()


def get_protection(
    asset_name: str,
    label: str,
    *,
    db_path: Path | None = None,
) -> dict[str, Any] | None:
    """The current protection config record, or ``None`` if never configured."""
    validate_label_name(label)
    conn = _open(db_path, read=True)
    try:
        row = _protection_row(conn, asset_name, label)
        return None if row is None else _config_record(row)
    finally:
        conn.close()


def list_protections(
    asset_name: str,
    label: str | None = None,
    *,
    db_path: Path | None = None,
    conn: sqlite3.Connection | None = None,
    limit: RowLimit | None = None,
) -> list[dict[str, Any]]:
    """Current protection config per label (projection of newest events).

    *label* gives that one only, and *limit* the first ones.
    """
    with reading(conn, lambda: _open(db_path, read=True)) as conn:
        which = (
            "WHERE asset_name = ? AND label = COALESCE(?, label) AND rowid = ("
            "SELECT newest.rowid FROM asset_label_protection AS newest "
            "WHERE newest.asset_name = asset_label_protection.asset_name "
            "AND newest.label = asset_label_protection.label "
            "ORDER BY newest.created_at DESC, newest.rowid DESC LIMIT 1) ORDER BY label"
        )
        rows = stored_rows(conn, "asset_label_protection", which, (asset_name, label), limit)
        return [_config_record(row) for row in rows]


# ---------------------------------------------------------------------------
# Relaxing a protection needs maker-checker (ADR-0114 Amendment 2)
# ---------------------------------------------------------------------------

PROTECTION_CHANGE_STATES = ("pending", "applied", "rejected", "superseded")


def is_protection_relaxation(
    current: sqlite3.Row | dict[str, Any] | None,
    *,
    protected: bool,
    required_approvals: int,
    policy_ref: str | None,
) -> bool:
    """True when the requested config is weaker than the active protection.

    Weaker means: protection removed, fewer required approvals, or an existing
    ``policy_ref`` replaced or removed (a different policy cannot be ranked, so it
    is treated as weaker). No active protection → nothing to relax.
    """
    if current is None or not current["protected"]:
        return False
    if not protected:
        return True
    if required_approvals < int(current["required_approvals"]):
        return True
    current_policy = current["policy_ref"]
    # A stored blank refuses every move, so dropping it is a relaxation as well.
    return current_policy is not None and policy_ref != current_policy


def _canonical(obj: dict[str, Any]) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":")).encode()


def protection_change_payload(
    change_id: str,
    asset_name: str,
    label: str,
    base_event_id: str,
    protected: bool,
    required_approvals: int,
    policy_ref: str | None,
    proposed_at: str,
) -> bytes:
    """The canonical bytes the maker signs when proposing a protection change."""
    return _canonical(
        {
            "scheme": "nova-label-protection-change/v1",
            "step": "propose",
            "change_id": change_id,
            "asset": asset_name,
            "label": label,
            "base_event_id": base_event_id,
            "protected": bool(protected),
            "required_approvals": int(required_approvals),
            "policy_ref": policy_ref,
            "proposed_at": proposed_at,
        }
    )


def protection_approval_payload(
    change_id: str, decision: str, approver: str, approved_at: str, proposer_sig: str
) -> bytes:
    """The canonical bytes a checker signs; bound to the exact maker signature."""
    return _canonical(
        {
            "scheme": "nova-label-protection-change/v1",
            "step": decision,
            "change_id": change_id,
            "approver": approver,
            "approved_at": approved_at,
            "proposer_sig_sha256": hashlib.sha256(proposer_sig.encode()).hexdigest(),
        }
    )


def _change_record(
    conn: sqlite3.Connection, row: sqlite3.Row, limit: RowLimit | None = None
) -> dict[str, Any]:
    approvals = [
        {
            "approver": a["approver"],
            "approved_at": a["approved_at"],
            "decision": a["decision"],
            "approver_key_fp": a["approver_key_fp"],
            "approver_signature": a["approver_sig"],
            "note": a["note"],
        }
        for a in stored_rows(
            conn,
            "asset_label_protection_change_approvals",
            "WHERE change_id = ? ORDER BY approved_at, rowid",
            (row["change_id"],),
            limit,
            every_row=True,
        )
    ]
    return {
        "change_id": row["change_id"],
        "asset_name": row["asset_name"],
        "label": row["label"],
        "base_event_id": row["base_event_id"],
        "base_required_approvals": row["base_required_approvals"],
        "protected": bool(row["protected"]),
        "required_approvals": row["required_approvals"],
        "policy_ref": row["policy_ref"],
        "note": row["note"],
        "proposed_by": row["proposed_by"],
        "proposer_key_fp": row["proposer_key_fp"],
        "proposer_signature": row["proposer_sig"],
        "proposed_at": row["proposed_at"],
        "state": row["state"],
        "applied_at": row["applied_at"],
        "applied_event_id": row["applied_event_id"],
        "approvals": approvals,
    }


def _get_change_row(
    conn: sqlite3.Connection, asset_name: str, change_id: str
) -> sqlite3.Row | None:
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM asset_label_protection_changes WHERE asset_name = ? AND change_id = ?",
        (asset_name, change_id),
    ).fetchone()
    return row


def propose_protection_change(
    asset_name: str,
    label: str,
    *,
    protected: bool = True,
    required_approvals: int = 1,
    policy_ref: str | None = None,
    note: str | None = None,
    identity: str | None = None,
    db_path: Path | None = None,
    trust_list: SignerTrustList | None = None,
) -> dict[str, Any]:
    """Propose relaxing an active protection (maker step) — nothing changes yet.

    The requested config must actually be a relaxation (see
    :func:`is_protection_relaxation`); anything else goes through
    :func:`protect_label`. The maker signs with an **existing** keyring key the
    ADR-0312 signer trust list binds to *identity* with the ``proposer`` role. The
    change records the protection in force (its event id and required approvals):
    it needs that many distinct trust-listed checkers, and it applies only on top
    of exactly that config. At most one pending change per ``(asset, label)``.

    Raises:
        NotProtectedError: the label is not protected (nothing to relax).
        LabelError: the requested config is not a relaxation.
        PendingProtectionChangeExistsError: a change is already pending.
        KeyNotFoundError / SignerVerificationError: as :func:`propose_move`.
    """
    validate_label_name(label)
    if required_approvals < 1:
        raise ValueError("required_approvals must be >= 1")
    if required_approvals > _MAX_APPROVALS:
        raise ValueError(f"required_approvals must be at most {_MAX_APPROVALS}")
    policy_ref = _anchored_policy_ref(policy_ref)
    trust = trust_list or load_signer_trust_list()
    conn = _open(db_path)
    try:
        _lock_for_write(conn)
        current = _protection_row(conn, asset_name, label)
        if current is None or not current["protected"]:
            raise NotProtectedError(
                f"Label '{label}' on '{asset_name}' is not protected — there is no "
                "protection to relax."
            )
        if not is_protection_relaxation(
            current,
            protected=protected,
            required_approvals=required_approvals,
            policy_ref=policy_ref,
        ):
            raise LabelError(
                "The requested protection is not a relaxation of the active one; "
                "apply it directly with protect_label / `nova label protect`."
            )
        existing = conn.execute(
            "SELECT change_id FROM asset_label_protection_changes "
            "WHERE asset_name = ? AND label = ? AND state = 'pending'",
            (asset_name, label),
        ).fetchone()
        if existing is not None:
            raise PendingProtectionChangeExistsError(
                f"A pending protection change ({existing['change_id']}) already exists "
                f"for label '{label}' on '{asset_name}'. Approve or reject it first."
            )

        proposer = identity or getpass.getuser()
        private_key, key_fp = ensure_keypair(proposer, create=False)
        change_id = new_ulid()
        proposed_at = _now()
        payload = protection_change_payload(
            change_id,
            asset_name,
            label,
            str(current["event_id"]),
            protected,
            required_approvals,
            policy_ref,
            proposed_at,
        )
        sig = sign_payload(private_key, payload)
        maker = trust.verify(
            claimed_identity=proposer,
            key_fp=key_fp,
            role="proposer",
            payload=payload,
            signature=sig,
            party="proposer",
        )
        conn.execute(
            """
            INSERT INTO asset_label_protection_changes
                (change_id, schema_version, asset_name, label, base_event_id,
                 base_required_approvals, protected, required_approvals, policy_ref,
                 note, proposed_by, proposer_key_fp, proposer_sig, proposed_at, state,
                 applied_at, applied_event_id)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', NULL, NULL)
            """,
            (
                change_id,
                "0.1.0",
                asset_name,
                label,
                current["event_id"],
                current["required_approvals"],
                1 if protected else 0,
                required_approvals,
                policy_ref,
                note,
                maker.identity,
                maker.fingerprint,
                sig,
                proposed_at,
            ),
        )
        conn.commit()
        row = _get_change_row(conn, asset_name, change_id)
        assert row is not None  # just inserted
        return _change_record(conn, row)
    finally:
        conn.close()


def _verify_change_maker(trust: SignerTrustList, row: sqlite3.Row) -> TrustedSigner:
    """Re-verify the stored maker signature over the requested config."""
    return trust.verify(
        claimed_identity=str(row["proposed_by"]),
        key_fp=str(row["proposer_key_fp"]),
        role="proposer",
        payload=protection_change_payload(
            row["change_id"],
            row["asset_name"],
            row["label"],
            row["base_event_id"],
            bool(row["protected"]),
            int(row["required_approvals"]),
            row["policy_ref"],
            row["proposed_at"],
        ),
        signature=str(row["proposer_sig"]),
        party="proposer",
    )


def _verified_change_approvers(
    conn: sqlite3.Connection, trust: SignerTrustList, row: sqlite3.Row, maker: TrustedSigner
) -> set[str]:
    """Bound identities of stored ``approve`` decisions that verify today (not the maker)."""
    identities: set[str] = set()
    for a in conn.execute(
        "SELECT approver, approver_key_fp, approver_sig, approved_at "
        "FROM asset_label_protection_change_approvals "
        "WHERE change_id = ? AND decision = 'approve'",
        (row["change_id"],),
    ):
        try:
            signer = trust.verify(
                claimed_identity=str(a["approver"]),
                key_fp=str(a["approver_key_fp"]),
                role="approver",
                payload=protection_approval_payload(
                    row["change_id"],
                    "approve",
                    str(a["approver"]),
                    str(a["approved_at"]),
                    str(row["proposer_sig"]),
                ),
                signature=str(a["approver_sig"]),
                party="approver",
            )
        except SignerVerificationError as exc:
            logger.warning(
                "protection change %s: stored approval by %r not counted: %s",
                row["change_id"], a["approver"], exc,
            )
            continue
        if signer.identity == maker.identity or signer.fingerprint == maker.fingerprint:
            continue
        identities.add(signer.identity)
    return identities


def approve_protection_change(
    asset_name: str,
    label: str,
    change_id: str,
    *,
    identity: str | None = None,
    reject: bool = False,
    note: str | None = None,
    db_path: Path | None = None,
    trust_list: SignerTrustList | None = None,
) -> tuple[dict[str, Any], str]:
    """Record a checker decision on a protection change; apply it at quorum.

    Same rules as :func:`approve_move`: the checker signs with an existing,
    trust-listed key (``approver`` role); the maker's stored signature is
    re-verified (an edited row is refused); separation of duties compares bound
    identities and fingerprints; only verifying approvals count, once per bound
    identity. The quorum is the ``required_approvals`` of the protection that was
    in force when the change was proposed.

    The change applies only on top of exactly that protection: if the config was
    changed meanwhile, the change becomes ``superseded`` and never applies. Apply
    is atomic — the new protection event row and the state transition commit
    together.

    Raises:
        ProtectionChangeNotFoundError: no such change for this asset and label.
        MoveStateError: the change is not pending, or was superseded now.
        KeyNotFoundError / SignerVerificationError / SelfApprovalError: as
            :func:`approve_move`.
    """
    validate_label_name(label)
    trust = trust_list or load_signer_trust_list()
    conn = _open(db_path)
    try:
        _lock_for_write(conn)
        row = _get_change_row(conn, asset_name, change_id)
        if row is None or row["label"] != label:
            raise ProtectionChangeNotFoundError(
                f"No protection change '{change_id}' found for label '{label}' on "
                f"'{asset_name}'."
            )
        if row["state"] != "pending":
            raise MoveStateError(
                f"Protection change '{change_id}' is '{row['state']}' (terminal) — "
                "propose a new change instead."
            )

        approver = identity or getpass.getuser()
        private_key, key_fp = ensure_keypair(approver, create=False)
        if key_fp == row["proposer_key_fp"] or approver == row["proposed_by"]:
            raise SelfApprovalError(
                "SoD violation: the checker of a protection change must be a different "
                "identity with a different keypair than its maker (ADR-0114)."
            )

        maker: TrustedSigner | None = None
        if not reject:
            maker = _verify_change_maker(trust, row)

        decision = "reject" if reject else "approve"
        approved_at = _now()
        payload = protection_approval_payload(
            change_id, decision, approver, approved_at, str(row["proposer_sig"])
        )
        sig = sign_payload(private_key, payload)
        checker = trust.verify(
            claimed_identity=approver,
            key_fp=key_fp,
            role="approver",
            payload=payload,
            signature=sig,
            party="approver",
        )
        if maker is not None and (
            checker.identity == maker.identity or checker.fingerprint == maker.fingerprint
        ):
            raise SelfApprovalError(
                f"SoD violation: maker and checker resolve to the same bound identity "
                f"{maker.identity!r} in the signer trust list."
            )
        current = _protection_row(conn, asset_name, label)
        if not reject and (current is None or current["event_id"] != row["base_event_id"]):
            conn.execute(
                "UPDATE asset_label_protection_changes SET state = 'superseded' "
                "WHERE change_id = ?",
                (change_id,),
            )
            conn.commit()
            raise MoveStateError(
                f"The protection of '{label}' on '{asset_name}' changed after protection "
                f"change '{change_id}' was proposed; it is now superseded and will never "
                "apply. Propose a new change against the current protection."
            )
        conn.execute(
            """
            INSERT INTO asset_label_protection_change_approvals
                (approval_id, change_id, approver, approver_key_fp, approver_sig,
                 decision, note, approved_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                new_ulid(), change_id, checker.identity, checker.fingerprint, sig,
                decision, note, approved_at,
            ),
        )
        if reject:
            conn.execute(
                "UPDATE asset_label_protection_changes SET state = 'rejected' "
                "WHERE change_id = ?",
                (change_id,),
            )
            conn.commit()
            return _refreshed_change(conn, asset_name, change_id), "rejected"

        assert maker is not None  # verified above for every non-reject decision
        distinct = _verified_change_approvers(conn, trust, row, maker)
        required: int = row["base_required_approvals"]
        if len(distinct) < required:
            conn.commit()
            detail = f"pending ({len(distinct)}/{required} distinct approvals)"
            return _refreshed_change(conn, asset_name, change_id), detail

        # ---- atomic apply: new protection event + state transition, one commit ----
        assert current is not None  # the superseded check above requires it
        applied_at = _labels._now_not_before(current["created_at"])
        event_id = new_ulid()
        approvers = ", ".join(sorted(distinct))
        applied_note = (
            f"{row['note'] + ' ' if row['note'] else ''}"
            f"[maker-checker protection change {change_id}; approved by {approvers}]"
        )
        conn.execute(
            """
            INSERT INTO asset_label_protection
                (event_id, schema_version, asset_name, label, protected,
                 required_approvals, policy_ref, note, created_by, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_id,
                "0.1.0",
                asset_name,
                label,
                row["protected"],
                row["required_approvals"],
                row["policy_ref"],
                applied_note,
                row["proposed_by"],
                applied_at,
            ),
        )
        conn.execute(
            "UPDATE asset_label_protection_changes "
            "SET state = 'applied', applied_at = ?, applied_event_id = ? "
            "WHERE change_id = ?",
            (applied_at, event_id, change_id),
        )
        conn.commit()
        return _refreshed_change(conn, asset_name, change_id), "applied"
    finally:
        conn.close()


def _refreshed_change(
    conn: sqlite3.Connection, asset_name: str, change_id: str
) -> dict[str, Any]:
    row = _get_change_row(conn, asset_name, change_id)
    assert row is not None  # no_delete trigger guarantees the row remains
    return _change_record(conn, row)


def find_protection_change(
    asset_name: str, change_id: str, *, db_path: Path | None = None
) -> dict[str, Any] | None:
    """One protection-change record by id, or ``None`` if there is none."""
    conn = _open(db_path, read=True)
    try:
        row = _get_change_row(conn, asset_name, change_id)
        return None if row is None else _change_record(conn, row)
    finally:
        conn.close()


def list_protection_changes(
    asset_name: str,
    label: str | None = None,
    *,
    db_path: Path | None = None,
    conn: sqlite3.Connection | None = None,
    limit: RowLimit | None = None,
) -> list[dict[str, Any]]:
    """Protection-change records for an asset (newest first), optionally one label."""
    with reading(conn, lambda: _open(db_path, read=True)) as conn:
        which = "WHERE asset_name = ?"
        params = [asset_name]
        if label is not None:
            validate_label_name(label)
            which += " AND label = ?"
            params.append(label)
        which += " ORDER BY proposed_at DESC, rowid DESC"
        table = "asset_label_protection_changes"
        return _records(conn, table, which, params, limit, _change_record)


# ---------------------------------------------------------------------------
# Maker step (ADR-0114 D2.1)
# ---------------------------------------------------------------------------


def propose_move(
    asset_name: str,
    label: str,
    proposed_version: str,
    *,
    asset_type: str | None = None,
    reason: str | None = None,
    identity: str | None = None,
    expires_at: str | None = None,
    db_path: Path | None = None,
    trust_list: SignerTrustList | None = None,
) -> dict[str, Any]:
    """Propose a protected-label move (maker step) — the label does NOT move.

    Fail-closed: the target version must exist; the label must actually be
    protected (free labels use :func:`~novafabric.registry.labels.set_label`);
    at most one non-terminal pending move per ``(asset_name, label)``. The
    proposal is Ed25519-signed with the maker's **existing** keyring key and the
    signature must verify against the signer trust list for the ``proposer`` role
    (ADR-0312); the bound identity and fingerprint are what get stored.

    Raises:
        KeyNotFoundError: no keyring key exists for *identity* (none is created —
            ``nova promote keygen`` is the only creation route).
        SignerVerificationError: trust list missing/malformed, key unlisted or bound
            to another identity, ``proposer`` role missing (``party="proposer"``).
    """
    validate_label_name(label)
    if label == RESERVED_LABEL_LATEST:
        raise ReservedLabelError(
            "'latest' is auto-maintained by the registry and cannot be moved."
        )
    if expires_at is not None and _expiry_instant(expires_at) is None:
        raise ValueError(
            f"expires_at {expires_at!r} must be ISO 8601 with a UTC offset"
        )
    # Fail closed before touching the registry: no trust list, no maker-checker.
    trust = trust_list or load_signer_trust_list()
    conn = _open(db_path)
    try:
        _lock_for_write(conn)
        config_row = _protection_row(conn, asset_name, label)
        if config_row is None or not config_row["protected"]:
            raise NotProtectedError(
                f"Label '{label}' on '{asset_name}' is not protected — "
                "free labels move directly with 'nova label set' (ADR-0113)."
            )
        target = _labels._asset_version_row(
            conn, asset_name, proposed_version, asset_type
        )
        if target is None:
            raise LabelTargetNotFoundError(
                f"Asset '{asset_name}' has no version '{proposed_version}' "
                "in the registry (no move proposed)."
            )
        _expire_stale_moves(conn, asset_name, label)
        existing = conn.execute(
            "SELECT move_id FROM asset_label_pending_moves "
            "WHERE asset_name = ? AND label = ? AND state = 'pending'",
            (asset_name, label),
        ).fetchone()
        if existing is not None:
            raise PendingMoveExistsError(
                f"A pending move ({existing['move_id']}) already exists for "
                f"label '{label}' on '{asset_name}'. Approve, reject, or let "
                "it expire before proposing another."
            )
        current = _labels._current_pointer_row(conn, asset_name, label)
        from_version = current["target_version"] if current else None
        if from_version == proposed_version:
            raise LabelError(
                f"'{label}' already points at {proposed_version} — "
                "nothing to propose."
            )

        proposer = identity or getpass.getuser()
        private_key, key_fp = ensure_keypair(proposer, create=False)
        move_id = new_ulid()
        proposed_at = _now()
        payload = proposal_payload(
            move_id, asset_name, label, from_version, proposed_version, proposed_at,
            spec_sha256=spec_digest(target["spec_json"]),
        )
        sig = sign_payload(private_key, payload)
        maker = trust.verify(
            claimed_identity=proposer,
            key_fp=key_fp,
            role="proposer",
            payload=payload,
            signature=sig,
            party="proposer",
        )
        conn.execute(
            """
            INSERT INTO asset_label_pending_moves
                (move_id, schema_version, asset_name, label, from_version,
                 proposed_version, proposed_by, proposer_key_fp, proposer_sig,
                 proposed_at, reason, policy_ref, required_approvals, state,
                 expires_at, evidence_ref, applied_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?, NULL, NULL)
            """,
            (
                move_id,
                "0.1.0",
                asset_name,
                label,
                from_version,
                proposed_version,
                maker.identity,
                maker.fingerprint,
                sig,
                proposed_at,
                reason,
                config_row["policy_ref"],
                config_row["required_approvals"],
                expires_at,
            ),
        )
        conn.commit()
        row = _get_move_row(conn, asset_name, move_id)
        assert row is not None  # just inserted
        return _move_record(conn, row)
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Checker step + atomic apply (ADR-0114 D2.2–D2.3, D3)
# ---------------------------------------------------------------------------


def _get_move_row(
    conn: sqlite3.Connection, asset_name: str, move_id: str
) -> sqlite3.Row | None:
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM asset_label_pending_moves WHERE asset_name = ? AND move_id = ?",
        (asset_name, move_id),
    ).fetchone()
    return row


def _expire_stale_moves(
    conn: sqlite3.Connection, asset_name: str, label: str
) -> None:
    """Lazy transition: past ``expires_at`` a pending move becomes expired."""
    now = datetime.fromisoformat(_now())
    stored = conn.execute(
        "SELECT DISTINCT expires_at FROM asset_label_pending_moves "
        "WHERE asset_name = ? AND label = ? AND state = 'pending' "
        "AND expires_at IS NOT NULL",
        (asset_name, label),
    ).fetchall()
    for (expires_at,) in stored:
        end = _expiry_instant(expires_at)
        if end is None or end < now:
            conn.execute(
                "UPDATE asset_label_pending_moves SET state = 'expired' "
                "WHERE asset_name = ? AND label = ? AND state = 'pending' "
                "AND expires_at = ?",
                (asset_name, label, expires_at),
            )


def _expiry_instant(value: object) -> datetime | None:
    """*value* as an instant; ``None`` if it is unreadable or has no offset."""
    try:
        end = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return end if end.tzinfo is not None else None


#: Upper bound on a ``policy_ref`` Rego file. Policies are kilobytes; the bound
#: stops a path such as ``/dev/zero`` exhausting the approver's memory.
MAX_POLICY_BYTES = 1 << 20


def _read_policy_source(path: Path) -> str:
    """Read a ``policy_ref`` file: a regular file, at most :data:`MAX_POLICY_BYTES`, UTF-8.

    Opened ``O_NONBLOCK`` and checked with ``fstat`` on the open descriptor, so a
    FIFO neither blocks the approve step waiting for a writer nor is read. Raises
    ``OSError`` or ``ValueError`` (``UnicodeDecodeError`` included); the caller
    fails closed on either.
    """
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NONBLOCK", 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("not a regular file")
        chunks: list[bytes] = []
        size = 0
        while size <= MAX_POLICY_BYTES:
            chunk = os.read(fd, MAX_POLICY_BYTES + 1 - size)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
    finally:
        os.close(fd)
    if size > MAX_POLICY_BYTES:
        raise ValueError(f"larger than {MAX_POLICY_BYTES} bytes")
    try:
        return b"".join(chunks).decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"not UTF-8 text (byte {exc.start})") from without_document(exc)


def _gate_decision(allow: bool, reason: str) -> PolicyDecision:
    """A decision taken here, without an engine, with an id to audit it under."""
    return PolicyDecision(allow=allow, reason=reason, decision_id=str(uuid.uuid4()))


def _policy_gate(record: dict[str, Any], approver: str) -> PolicyDecision:
    """Evaluate the snapshotted Rego policy (ADR-0019) for a ready move.

    ``policy_ref`` absent → the built-in default protected-label policy,
    which is exactly the ADR-0003 distinctness invariants — already enforced
    in code before this gate runs, so the default allows. A named policy that
    cannot be read, or cannot be evaluated (no ``opa``), fails closed. So does a
    record stored with a blank ``policy_ref``, or with a relative one: it does
    not say which file was meant, and each checker would read their own.
    """
    policy_ref = record.get("policy_ref")
    if policy_ref is None:
        return _gate_decision(True, "built-in default policy (distinct-approver invariants)")
    if not policy_ref.strip() or not Path(policy_ref).is_absolute():
        kind = "a relative path" if policy_ref.strip() else "blank"
        return _gate_decision(
            False,
            f"the stored policy_ref {policy_ref!r} is {kind}, so it names no one file "
            "(fail-closed). Reject this move, run 'nova label protect' with the "
            "absolute path of the policy and --required-approvals "
            f"{record.get('required_approvals', '<the current number>')} (left out, it "
            "proposes 1; a protection change needs approval), and propose the move again",
        )
    try:
        source = _read_policy_source(Path(policy_ref))
    except (OSError, ValueError) as exc:
        return _gate_decision(
            False, f"policy_ref '{policy_ref}' unreadable (fail-closed): {exc}"
        )

    from novafabric.policy import (  # noqa: PLC0415 — lazy: only custom policies
        NoopEngine,
        OpaEngine,
        PolicyInput,
        PolicyResource,
        PolicySubject,
        get_policy_engine,
    )

    input_ = PolicyInput(
        action="label.protected_move",
        subject=PolicySubject(user=approver),
        resource=PolicyResource(
            kind="asset",
            ref=f"{record['asset_name']}@{record['proposed_version']}",
        ),
        context={"pending_move": record},
    )
    engine = get_policy_engine()
    if isinstance(engine, NoopEngine):
        # A named policy that cannot be evaluated refuses, exactly like one that
        # cannot be read: NoopEngine's "allow" means "nothing checked" (rlr-03).
        return _gate_decision(
            False,
            f"policy_ref '{policy_ref}' is set but no policy engine is available "
            "(opa not found) — fail-closed",
        )
    if isinstance(engine, OpaEngine):
        decision = engine.evaluate(input_, policy_source=source)
    else:
        decision = engine.evaluate(input_)
    return decision.model_copy(
        update={"reason": decision.reason or ("allowed" if decision.allow else "denied")}
    )


def _audit_gate_decision(
    decision: PolicyDecision, record: dict[str, Any], actor: str
) -> None:
    """Record *decision* in the audit log, where ``nova policy explain`` finds it.

    Written before the move is applied or the approval committed.

    Raises:
        PolicyAuditUnavailableError: the log cannot be written.
    """
    path = resolve_audit_log_path()
    try:
        AuditLog(path).append(
            event_type=(
                AuditEventType.POLICY_ALLOW if decision.allow else AuditEventType.POLICY_DENY
            ),
            actor=actor,
            resource_id=f"{record['asset_name']}@{record['proposed_version']}",
            details={
                "decision_id": decision.decision_id,
                "reason": decision.reason,
                "action": "label.protected_move",
                "label": record["label"],
                "move_id": record["move_id"],
            },
        )
    except OSError as exc:
        raise PolicyAuditUnavailableError(
            f"cannot record the policy decision in the audit log at {path}: {exc} — "
            "nothing was changed; fix the log and approve again"
        ) from exc


def _verify_maker(
    trust: SignerTrustList, row: sqlite3.Row, spec_sha256: str
) -> TrustedSigner:
    """Re-verify the stored maker signature against the trust list (``proposer`` role).

    The pre-image is rebuilt over *spec_sha256*, the proposed version's content as
    it is **now**, so content changed since proposing is refused. Also refuses a
    move whose row was edited after proposing, whose maker has since been removed
    from the list, or that was proposed before the trust-list binding (an
    unlisted, possibly auto-minted key).
    """
    try:
        return trust.verify(
            claimed_identity=str(row["proposed_by"]),
            key_fp=str(row["proposer_key_fp"]),
            role="proposer",
            payload=proposal_payload(
                row["move_id"],
                row["asset_name"],
                row["label"],
                row["from_version"],
                row["proposed_version"],
                row["proposed_at"],
                spec_sha256=spec_sha256,
            ),
            signature=str(row["proposer_sig"]),
            party="proposer",
        )
    except InvalidSignatureError as exc:
        raise InvalidSignatureError(
            f"{exc} — the move does not cover '{row['asset_name']}@"
            f"{row['proposed_version']}' as it is now: its content changed since it "
            "was proposed, the move row was edited, or it was signed before content "
            "binding (scheme v1). Reject it and propose again to review the current "
            "content.",
            party="proposer",
        ) from exc


def _verified_approvers(
    conn: sqlite3.Connection,
    trust: SignerTrustList,
    move_id: str,
    maker: TrustedSigner,
    spec_sha256: str,
) -> set[str]:
    """Bound identities of the stored ``approve`` decisions that verify today.

    An approval that does not verify against the current trust list and the
    target's current content *spec_sha256* (written before the binding, signed by a
    key since removed, edited, or made over different content) is kept in the
    append-only table but never counted; neither is one that resolves to the maker.
    """
    identities: set[str] = set()
    for a in conn.execute(
        "SELECT approver, approver_key_fp, approver_sig, approved_at "
        "FROM asset_label_move_approvals WHERE move_id = ? AND decision = 'approve'",
        (move_id,),
    ):
        try:
            signer = trust.verify(
                claimed_identity=str(a["approver"]),
                key_fp=str(a["approver_key_fp"]),
                role="approver",
                payload=approval_payload(
                    move_id, "approve", str(a["approver"]), str(a["approved_at"]),
                    spec_sha256=spec_sha256,
                ),
                signature=str(a["approver_sig"]),
                party="approver",
            )
        except SignerVerificationError as exc:
            logger.warning(
                "protected-label move %s: stored approval by %r not counted: %s",
                move_id, a["approver"], exc,
            )
            continue
        if signer.identity == maker.identity or signer.fingerprint == maker.fingerprint:
            continue
        identities.add(signer.identity)
    return identities


def approve_move(
    asset_name: str,
    label: str,
    move_id: str,
    *,
    identity: str | None = None,
    reject: bool = False,
    note: str | None = None,
    db_path: Path | None = None,
    trust_list: SignerTrustList | None = None,
) -> tuple[dict[str, Any], str]:
    """Record a checker decision; apply the move when the gate is satisfied.

    Returns ``(record, detail)`` where ``detail`` is a human-readable outcome
    ("applied", "rejected", "pending (…)").

    The checker signs with an **existing** keyring key (none is created here)
    that the signer trust list binds to *identity* with the ``approver`` role
    (ADR-0312). For an approval the stored maker signature is re-verified first,
    so an edited move or a maker removed from the list is refused. SoD compares
    the **bound** identities and key fingerprints (mirrors ``approve_promotion``).
    Only approvals that verify against the trust list count toward
    ``required_approvals``, once per bound identity. A rejection skips the maker
    re-verification — a trusted checker can always retire an unverifiable
    (pre-fix) move — but still needs a trusted, distinct checker.

    Apply is atomic: the ADR-0113 ``asset_label_history`` row (reusing this
    move's ULID) and the state transition commit together.

    Every decision of the policy gate, allow or deny, is written to the audit
    log; a deny names its ``decision_id`` in ``detail``.

    Raises:
        KeyNotFoundError: no keyring key exists for *identity*.
        SignerVerificationError: trust list missing/malformed, or a signature or
            binding fails (``exc.party`` names the side).
        SelfApprovalError: maker and checker share an identity or a key.
        PolicyAuditUnavailableError: the audit log cannot be written.
    """
    validate_label_name(label)
    trust = trust_list or load_signer_trust_list()
    conn = _open(db_path)
    try:
        row = _get_move_row(conn, asset_name, move_id)
        if row is None or row["label"] != label:
            raise PendingMoveNotFoundError(
                f"No move '{move_id}' found for label '{label}' on '{asset_name}'."
            )
        _lock_for_write(conn)
        _expire_stale_moves(conn, asset_name, label)
        conn.commit()  # an expiry stands even when this decision is refused below
        _lock_for_write(conn)
        row = _get_move_row(conn, asset_name, move_id)
        assert row is not None  # no_delete trigger guarantees the row remains
        if row["state"] in TERMINAL_MOVE_STATES:
            raise MoveStateError(
                f"Move '{move_id}' is '{row['state']}' (terminal) — "
                "propose a new move instead."
            )

        approver = identity or getpass.getuser()
        private_key, key_fp = ensure_keypair(approver, create=False)
        if key_fp == row["proposer_key_fp"]:
            raise SelfApprovalError(
                "Approver key fingerprint matches proposer key fingerprint — "
                "SoD violation: maker and checker must use distinct keypairs "
                "(ADR-0114 reusing ADR-0003/0058)."
            )
        if approver == row["proposed_by"]:
            raise SelfApprovalError(
                f"Approver identity '{approver}' matches proposer — "
                "SoD violation: maker and checker must be different identities."
            )

        # The proposed version's content as it is now: both sign-offs cover it.
        target = _labels._asset_version_row(conn, asset_name, row["proposed_version"])
        current_sha256 = spec_digest(target["spec_json"]) if target is not None else ""
        maker: TrustedSigner | None = None
        if not reject:
            if target is None:
                raise LabelTargetNotFoundError(
                    f"Version '{row['proposed_version']}' no longer exists in "
                    "the registry — move not applied; reject it instead."
                )
            maker = _verify_maker(trust, row, current_sha256)
            # The label can move while a move is pending (unprotected, set,
            # protected again); applying would silently undo that newer move.
            pointer = _labels._current_pointer_row(conn, asset_name, label)
            now_at = pointer["target_version"] if pointer else None
            if now_at not in (row["from_version"], row["proposed_version"]):
                raise MoveStateError(
                    f"Move '{move_id}' was proposed to move it from {row['from_version']} "
                    f"but '{label}' on '{asset_name}' now points at {now_at} — nothing "
                    "was applied; reject it and propose again."
                )

        decision = "reject" if reject else "approve"
        approved_at = _now()
        payload = approval_payload(
            move_id, decision, approver, approved_at, spec_sha256=current_sha256
        )
        sig = sign_payload(private_key, payload)
        checker = trust.verify(
            claimed_identity=approver,
            key_fp=key_fp,
            role="approver",
            payload=payload,
            signature=sig,
            party="approver",
        )
        if maker is not None and (
            checker.identity == maker.identity or checker.fingerprint == maker.fingerprint
        ):
            raise SelfApprovalError(
                f"SoD violation: maker and checker resolve to the same bound identity "
                f"{maker.identity!r} in the signer trust list — they must be different "
                "people with distinct keypairs."
            )
        conn.execute(
            """
            INSERT INTO asset_label_move_approvals
                (approval_id, move_id, approver, approver_key_fp, approver_sig,
                 decision, note, approved_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                new_ulid(), move_id, checker.identity, checker.fingerprint, sig,
                decision, note, approved_at,
            ),
        )

        if reject:
            conn.execute(
                "UPDATE asset_label_pending_moves SET state = 'rejected' "
                "WHERE move_id = ?",
                (move_id,),
            )
            conn.commit()
            return _refreshed(conn, asset_name, move_id), "rejected"

        assert maker is not None  # verified above for every non-reject decision
        distinct = _verified_approvers(conn, trust, move_id, maker, current_sha256)
        required: int = row["required_approvals"]
        if len(distinct) < required:
            conn.commit()
            detail = f"pending ({len(distinct)}/{required} distinct approvals)"
            return _refreshed(conn, asset_name, move_id), detail

        pending = _move_record(conn, row)
        decision_made = _policy_gate(pending, checker.identity)
        # On failure the open transaction is dropped: no apply, no approval.
        _audit_gate_decision(decision_made, pending, checker.identity)
        if not decision_made.allow:
            conn.commit()  # the approval itself is still recorded
            return _refreshed(conn, asset_name, move_id), (
                f"pending (policy denied: {decision_made.reason}; "
                f"decision_id={decision_made.decision_id})"
            )

        # ---- atomic apply: history row + state transition, one commit ----
        current = _labels._current_pointer_row(conn, asset_name, label)
        applied_at = _labels._now_not_before(current["moved_at"] if current else None)
        previous = current["target_version"] if current else None
        if previous != row["proposed_version"]:
            assert target is not None  # checked before the maker was verified
            conn.execute(
                """
                INSERT INTO asset_label_history
                    (move_id, schema_version, label, asset_name, asset_type,
                     target_version, previous_version, content_hash, reason,
                     moved_at, moved_by)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    move_id,
                    "0.1.0",
                    label,
                    asset_name,
                    target["asset_type"],
                    row["proposed_version"],
                    previous,
                    _labels._content_hash(target),
                    row["reason"],
                    applied_at,
                    row["proposed_by"],
                ),
            )
        conn.execute(
            "UPDATE asset_label_pending_moves "
            "SET state = 'applied', applied_at = ? WHERE move_id = ?",
            (applied_at, move_id),
        )
        conn.commit()
        return _refreshed(conn, asset_name, move_id), "applied"
    finally:
        conn.close()


def _refreshed(
    conn: sqlite3.Connection, asset_name: str, move_id: str
) -> dict[str, Any]:
    row = _get_move_row(conn, asset_name, move_id)
    assert row is not None  # no_delete trigger guarantees the row remains
    return _move_record(conn, row)


# ---------------------------------------------------------------------------
# Status / listing
# ---------------------------------------------------------------------------


def get_move(
    asset_name: str, move_id: str, *, db_path: Path | None = None
) -> dict[str, Any]:
    """One pending-move record by id."""
    conn = _open(db_path, read=True)
    try:
        row = _get_move_row(conn, asset_name, move_id)
        if row is None:
            raise PendingMoveNotFoundError(
                f"No move '{move_id}' found on '{asset_name}'."
            )
        return _move_record(conn, row)
    finally:
        conn.close()


def list_moves(
    asset_name: str,
    label: str | None = None,
    *,
    state: str | None = None,
    db_path: Path | None = None,
    conn: sqlite3.Connection | None = None,
    limit: RowLimit | None = None,
) -> list[dict[str, Any]]:
    """Pending-move records for an asset (newest first), optionally filtered."""
    with reading(conn, lambda: _open(db_path, read=True)) as conn:
        which = "WHERE asset_name = ?"
        params = [asset_name]
        if label is not None:
            validate_label_name(label)
            which += " AND label = ?"
            params.append(label)
        if state is not None:
            which += " AND state = ?"
            params.append(state)
        which += " ORDER BY proposed_at DESC, rowid DESC"
        return _records(
            conn, "asset_label_pending_moves", which, params, limit, _move_record
        )


def label_status(
    asset_name: str,
    label: str | None = None,
    *,
    db_path: Path | None = None,
    conn: sqlite3.Connection | None = None,
    limit: RowLimit | None = None,
) -> dict[str, Any]:
    """Protection config, current pointers, pending moves and protection changes.

    *limit* is for the rows of each of the four lists, and the size of them all.
    """
    with reading(conn, lambda: _open(db_path, read=True)) as conn:
        return {
            "asset_name": asset_name,
            "protections": list_protections(asset_name, label, conn=conn, limit=limit),
            "pointers": _labels.list_labels(asset_name, label, conn=conn, limit=limit),
            "pending_moves": list_moves(asset_name, label, conn=conn, limit=limit),
            "protection_changes": list_protection_changes(
                asset_name, label, conn=conn, limit=limit
            ),
        }
