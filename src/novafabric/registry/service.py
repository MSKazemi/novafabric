from __future__ import annotations

import hashlib
import json
import logging
import re
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from novafabric._capsule_fs import open_capsule_member_for_write
from novafabric._command_line import nova_command
from novafabric._numbers import finite_number
from novafabric._paths import default_capsule_dir
from novafabric._stored_record import (
    StoredRecordError,
    reading_stored_record,
    reading_stored_text,
    stored_json,
)
from novafabric.adapters.git import get_head_sha
from novafabric.audit import AuditEventType, AuditLog, resolve_audit_log_path
from novafabric.capture._line_append import append_line
from novafabric.capture.key_notice import Warn, credential_warning, log_warning
from novafabric.policy import (
    NoopEngine,
    PolicyInput,
    PolicyResource,
    PolicySubject,
    get_policy_engine,
)
from novafabric.policy._denial import public_denial
from novafabric.registry._version_text import other_spelling
from novafabric.registry.signers import (
    SIGNOFF_SCHEME,
    SignerTrustList,
    SignerVerificationError,
    TrustedSigner,
    UnverifiedProposalError,
    approval_payload,
    load_signer_trust_list,
    proposal_payload,
)
from novafabric.registry.store import (
    get_connection,
    get_read_connection,
    init_schema,
    record_status_change,
    spec_digest,
)
from novafabric.spec.models import AssetStatus, AssetType, BaseAssetSpec

_VALID_TRANSITIONS: dict[AssetStatus, set[AssetStatus]] = {
    AssetStatus.development: {
        AssetStatus.validated,
        AssetStatus.staging,
        AssetStatus.production,
        AssetStatus.archived,
    },
    AssetStatus.validated: {
        AssetStatus.pending_approval,
        AssetStatus.staging,
        AssetStatus.production,
        AssetStatus.archived,
    },
    AssetStatus.pending_approval: {
        AssetStatus.staging,
        AssetStatus.production,
        AssetStatus.archived,
    },
    AssetStatus.staging: {AssetStatus.production, AssetStatus.archived},
    AssetStatus.production: {AssetStatus.archived},
    AssetStatus.archived: set(),
}

_AGENT_GATE_STATUSES = {AssetStatus.staging, AssetStatus.production}

#: Stages a single actor may not enter through `nova promote direct` without an explicit
#: `promote_direct` policy allow (ADR-0312 D1). Maker-checker (propose + approve) is the
#: default way in. A NoopEngine "allow" (no OPA configured) is not an explicit allow.
PROTECTED_STAGES: frozenset[AssetStatus] = frozenset({AssetStatus.production})


def _stored_status(text: Any, name: str, version: str) -> AssetStatus:
    """The status a row holds. Raises ``StoredRecordError`` when it is not a known one."""
    with reading_stored_record("a stored asset", f"{name}@{version}"):
        return AssetStatus(text)


def _asset_row(
    conn: sqlite3.Connection, name: str, version: str, columns: str = "*"
) -> sqlite3.Row | None:
    """The row of *name@version*, or None. ``StoredRecordError`` when it is not UTF-8 text."""
    with reading_stored_text("a stored asset", f"{name}@{version}"):
        row: sqlite3.Row | None = conn.execute(
            f"SELECT {columns} FROM assets WHERE name = ? AND version = ?", (name, version)
        ).fetchone()
    return row


@contextmanager
def _any_text(conn: sqlite3.Connection) -> Iterator[None]:
    """Read text that is not UTF-8 too, with the bad bytes replaced.

    Only to take an asset away, which must work when its row is damaged. A replaced
    byte leaves a status unknown, so a damaged one still refuses.
    """
    conn.text_factory = lambda raw: raw.decode(errors="replace")
    try:
        yield
    finally:
        conn.text_factory = str


def _stored_spec_digest(conn: sqlite3.Connection, asset_id: str) -> str:
    """:func:`spec_digest` of what is stored, also when that is not UTF-8 text."""
    (raw,) = conn.execute(
        "SELECT CAST(spec_json AS BLOB) FROM assets WHERE id = ?", (asset_id,)
    ).fetchone()
    return hashlib.sha256(raw).hexdigest()


def asset_spec(asset: dict[str, Any]) -> dict[str, Any]:
    """The spec of an asset record. Raises ``StoredRecordError`` when it is not a JSON object."""
    key = f"{asset.get('name')}@{asset.get('version')}"
    with reading_stored_record("a stored asset spec", key):
        return stored_json(asset.get("spec_json") or "{}", dict)


#: The one lifecycle status a new registration may declare. Every other status is
#: reached through ``nova promote`` / maker-checker / rollback, which run the gates
#: and write ``asset_status_history`` (ADR-0312).
REGISTRATION_STATUS: AssetStatus = AssetStatus.development


class DuplicateAssetError(Exception):
    """The asset ``name@version`` is already registered."""


class VersionReuseError(DuplicateAssetError):
    """The name@version was in production before; its number can never be reused.

    A subclass of :class:`DuplicateAssetError` so every surface that already refuses a
    duplicate (exit 1, HTTP 409) refuses this the same way.
    """


class RegistrationStatusError(Exception):
    """A spec asks to be registered directly into a gated lifecycle status."""


class AssetNotFoundError(Exception):
    """No asset is registered under the requested ``name@version``."""


class PromotionBlockedError(Exception):
    """A promotion gate (policy, eval, significance) refused and was not forced.

    ``public_message`` is what an HTTP route answers with: the message itself, unless it
    quotes free text (a policy's reason), which only the CLI and the logs show.
    """

    def __init__(self, message: str, *, public_message: str | None = None) -> None:
        super().__init__(message)
        self.public_message = public_message or message


class InvalidLifecycleTransitionError(Exception):
    """The lifecycle state machine does not allow the requested transition."""


class ApprovalNoteTooLongError(ValueError):
    """An approval note is longer than :data:`MAX_NOTE_CHARS`; no approval was recorded."""


class DirectPromotionDeniedError(PromotionBlockedError):
    """Single-actor promotion into a protected stage lacks an explicit policy allow."""


class SoDViolationError(Exception):
    pass


class SelfApprovalError(SoDViolationError):
    """Maker and checker resolve to the same bound identity or key (ADR-0312)."""


class RollbackError(Exception):
    """A rollback was refused; nothing was written.

    When no version could be chosen automatically, *versions* lists those that can be
    named instead, latest in production first: ``version``, and ``archived_by_operator``
    (``None`` when the status history does not say how it left production).
    """

    def __init__(self, message: str, versions: list[dict[str, Any]] | None = None) -> None:
        super().__init__(message)
        self.versions = versions or []


class AmbiguousAssetTypeError(RollbackError):
    """The name has a production version in more than one asset type.

    *asset_types* lists them: the caller names one of them.
    """

    def __init__(self, message: str, asset_types: list[str]) -> None:
        super().__init__(message)
        self.asset_types = asset_types


class UnregisterBlockedError(Exception):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _row_to_dict(row: sqlite3.Row) -> dict[str, Any]:
    d: dict[str, Any] = {k: row[k] for k in row.keys()}
    d["forced_promotion"] = bool(d.get("forced_promotion"))
    return d


def _require_registration_status(spec: BaseAssetSpec) -> None:
    """Refuse a spec that declares any status other than :data:`REGISTRATION_STATUS`.

    Registration is not a promotion: it runs no ``promote`` / ``promote_direct``
    policy decision, no eval gate and no maker-checker. A spec declaring
    ``status: production`` used to be inserted as-is, so ``nova register`` and both
    HTTP registration routes put an unreviewed asset straight into production with
    no history row and no promotion audit entry. Refusing (rather than silently
    registering it as ``development``) keeps the author's intent visible.
    """
    if spec.status is REGISTRATION_STATUS:
        return
    raise RegistrationStatusError(
        f"Cannot register '{spec.name}@{spec.version}' with status "
        f"'{spec.status.value}': a new asset always enters the registry as "
        f"'{REGISTRATION_STATUS.value}'. Remove the `status:` field (or set it to "
        f"{REGISTRATION_STATUS.value}), register, then move it with `nova promote` "
        "(maker-checker or a gated direct promotion), which runs the promotion gates "
        "and records the change (ADR-0312)."
    )


def _require_unused_production_version(
    conn: sqlite3.Connection, name: str, version: str
) -> None:
    """Refuse to register a name@version that the status history shows in production.

    A production version number is a reference other systems pin; registering new
    content under it after an ``unregister`` would silently change what that pin
    means, and used to let the new content borrow the old row's rollback evidence.
    The same holds for another spelling of it (``1.0`` or ``v1.0.0`` for ``1.0.0``).
    """
    with _any_text(conn):  # a damaged text of another version must not block this one
        shipped = [
            str(row[0])
            for row in conn.execute(
                "SELECT DISTINCT version FROM asset_status_history "
                "WHERE asset_name = ? AND to_status = ?",
                (name, AssetStatus.production.value),
            )
        ]
    if version in shipped:
        was = f"Asset '{name}@{version}' was in production before"
    elif alike := other_spelling(version, shipped):
        was = (
            f"Asset '{name}@{version}' is another spelling of '{name}@{alike}', which "
            "was in production before"
        )
    else:
        return
    raise VersionReuseError(
        f"{was} (registry status history); a version that has been in production can "
        "never be registered again. Register the new content as a new version."
    )


def _require_no_other_spelling(
    conn: sqlite3.Connection, name: str, version: str
) -> None:
    """Refuse a version that is registered already under another spelling.

    ``name@1.0`` finds ``1.0.0`` until ``1.0`` is registered too, and then silently
    means the new content. Rows stored that way before stay as they are, each found
    by its exact text.
    """
    with _any_text(conn):
        registered = [
            str(row[0])
            for row in conn.execute("SELECT version FROM assets WHERE name = ?", (name,))
        ]
    if alike := other_spelling(version, registered):
        raise DuplicateAssetError(
            f"Asset '{name}@{version}' is another spelling of '{name}@{alike}', which is "
            "already registered. Register the new content as a new version."
        )


def _ensure_label_protection_schema(conn: sqlite3.Connection) -> None:
    """Create the label tables. Call before BEGIN: the DDL commits."""
    from novafabric.registry.labels import ensure_label_schema
    from novafabric.registry.protected_labels import ensure_protected_schema

    ensure_label_schema(conn)
    ensure_protected_schema(conn)


def _protected_labels_on(conn: sqlite3.Connection, name: str, version: str) -> str:
    """The protected labels pointing at name@version, quoted, or ``""``."""
    from novafabric.registry.protected_labels import protected_labels_pointing_at

    return ", ".join(
        f"'{label}'" for label in protected_labels_pointing_at(conn, name, version)
    )


@dataclass(frozen=True)
class PreparedRegistration:
    """A spec that may be registered, with what takes long to work out from it."""

    spec: BaseAssetSpec
    spec_json: str
    notice: str | None
    git_sha: str | None


def prepare_registration(
    spec: BaseAssetSpec, *, from_checkout: bool = True
) -> PreparedRegistration:
    """The part of :func:`register_asset` before the registry is opened.

    It takes no database lock, so an HTTP server can run it in a worker thread.

    With *from_checkout* the commit of the working directory is recorded. ``nova
    server`` turns it off: its directory says nothing about the caller's spec.

    Raises:
        RegistrationStatusError: the spec declares a status other than development.
    """
    _require_registration_status(spec)
    return PreparedRegistration(
        spec=spec,
        spec_json=spec.model_dump_json(),
        notice=credential_warning(
            spec.model_dump(mode="json"), kept_in="the registry and every export of the asset"
        ),
        git_sha=get_head_sha() if from_checkout else None,
    )


def register_asset(
    spec: BaseAssetSpec,
    spec_path: Path,
    db_path: Path | None = None,
    *,
    actor: str = "",
    warn: Warn = log_warning,
) -> dict[str, Any]:
    """Register *spec* as a new asset version, always in ``development``.

    Writes the assets row, a ``register`` row in ``asset_status_history`` bound to
    the new asset id and spec digest, and one ``depends_on`` lineage edge per declared
    dependency, in one transaction. *actor* is recorded as the history row's
    ``changed_by``.

    The spec is stored as written. When a field looks like it holds a credential,
    *warn* gets one message naming the field and the kind, never the value.

    Raises:
        RegistrationStatusError: the spec declares a status other than development.
        VersionReuseError: name@version was in production before, or a protected
            label still points at it although it is no longer registered.
        DuplicateAssetError: name@version is already registered.
            Either also applies to another spelling of the version (``1.0`` or
            ``v1.0.0`` for ``1.0.0``), except for the protected label.
    """
    return write_registration(prepare_registration(spec), db_path, actor=actor, warn=warn)


def write_registration(
    prepared: PreparedRegistration,
    db_path: Path | None = None,
    *,
    actor: str = "",
    warn: Warn = log_warning,
) -> dict[str, Any]:
    """The transaction of :func:`register_asset`.

    Raises:
        VersionReuseError, DuplicateAssetError: as :func:`register_asset`.
    """
    from novafabric.lineage._store import LineageStore

    spec = prepared.spec
    conn = get_connection(db_path)
    init_schema(conn)
    try:
        if spec.dependencies:
            LineageStore.ensure_schema(conn)  # DDL commits, so it runs before the writes
        _ensure_label_protection_schema(conn)
        # Lock before the checks, or another writer can take (or ship and remove)
        # this name@version between them and the insert.
        conn.execute("BEGIN IMMEDIATE")
        existing = conn.execute(
            "SELECT id FROM assets WHERE name = ? AND version = ?",
            (spec.name, spec.version),
        ).fetchone()
        if existing:
            raise DuplicateAssetError(
                f"Asset '{spec.name}@{spec.version}' is already registered."
            )
        _require_unused_production_version(conn, spec.name, spec.version)
        _require_no_other_spelling(conn, spec.name, spec.version)
        held = _protected_labels_on(conn, spec.name, spec.version)
        if held:
            raise VersionReuseError(
                f"Asset '{spec.name}@{spec.version}' cannot be registered: protected "
                f"label {held} points at this version, so new content under it would be "
                "served without approval. Register it as a new version and move the "
                "label with 'nova label propose-move'."
            )

        asset_id = str(uuid.uuid4())
        spec_json = prepared.spec_json
        created_at = _now()

        conn.execute(
            """
            INSERT INTO assets
                (id, name, asset_type, version, status, spec_json,
                 git_commit_sha, created_at, forced_promotion)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)
            """,
            (
                asset_id,
                spec.name,
                spec.asset_type.value,
                spec.version,
                REGISTRATION_STATUS.value,
                spec_json,
                prepared.git_sha,
                created_at,
            ),
        )
        record_status_change(
            conn,
            asset_name=spec.name,
            version=spec.version,
            from_status=None,
            to_status=REGISTRATION_STATUS.value,
            changed_at=created_at,
            changed_by=actor,
            via="register",
            asset_id=asset_id,
            spec_sha256=spec_digest(spec_json),
        )
        # C-1.3 — record declared dependency lineage edges
        ignored = _record_declared_deps(conn, spec.name, spec.version, spec.dependencies)
        conn.commit()
        if prepared.notice:
            warn(prepared.notice)
        if ignored:
            warn(f"{ignored} empty dependency name(s) of {spec.name}@{spec.version} ignored.")
        row = conn.execute(
            "SELECT * FROM assets WHERE id = ?", (asset_id,)
        ).fetchone()
        return _row_to_dict(row)
    finally:
        conn.close()


def _record_declared_deps(
    conn: sqlite3.Connection,
    asset_name: str,
    asset_version: str,
    dependencies: list[str],
) -> int:
    """Write DEPENDS_ON lineage edges for every declared dependency.

    Each edge runs: asset(name@version) --[depends_on]--> asset(dep_ref).
    Edges use confidence=``declared`` and a synthetic capsule_run_id so
    ``blast_radius`` traversal works without a real run being present.
    The caller commits. Returns how many empty names were left out.
    """
    from novafabric.lineage._store import LineageStore
    from novafabric.lineage._types import LineageEdge

    asset_ref = f"{asset_name}@{asset_version}"
    # Synthetic capsule_run_id encodes the registration event so it is
    # stable but recognisable as non-run provenance.
    synthetic_run_id = f"reg:{asset_ref}"

    ignored = 0
    for dep_ref in dependencies:
        if not dep_ref:
            ignored += 1  # names no asset, so there is nothing to depend on
            continue
        edge = LineageEdge(
            edge_type="depends_on",
            source={
                "kind": "asset",
                "asset_ref": asset_ref,
                "registry": "local",
            },
            target={
                "kind": "asset",
                "asset_ref": dep_ref,
                "registry": "local",
            },
            confidence="declared",
            capsule_run_id=synthetic_run_id,
            facets={"dependency_kind": "declared"},
        )
        LineageStore.insert_edge_uncommitted(conn, edge)
    return ignored


def record_asset_consumption(
    asset_ref: str,
    status_at_consumption: str,
    capsule_dir: Path,
    registry: str = "local",
) -> None:
    """Append an asset consumption record to the capsule's assets.jsonl.

    The ``status_at_consumption`` field captures the lifecycle status of
    the asset *at the time the run used it*, enabling blast-radius and
    provenance queries to answer "was this asset promoted when it was
    consumed?".

    Args:
        asset_ref: Asset reference string in ``name@version`` form.
        status_at_consumption: The asset's lifecycle status value (e.g.
            ``"production"``, ``"staging"``, ``"development"``).
        capsule_dir: Path to the active capsule directory.
        registry: Registry identifier (default: ``"local"``).

    Raises:
        CapsuleLinkError: ``assets.jsonl`` is a symlink. It is never appended
            through: a link planted in the capsule must not redirect the write.
        SealedCapsuleError: *capsule_dir* is sealed and the seal covers
            ``assets.jsonl``. Nothing is written.
    """
    record = {
        "asset_ref": asset_ref,
        "registry": registry,
        "status_at_consumption": status_at_consumption,
    }
    line = json.dumps(record, separators=(",", ":")) + "\n"
    from novafabric.capsule._manifest_write import refuse_covered_write  # noqa: PLC0415

    refuse_covered_write(capsule_dir / "assets.jsonl")
    from novafabric.capsule._manifest_write import say_uncovered  # noqa: PLC0415

    say_uncovered(capsule_dir / "assets.jsonl")
    from novafabric.capsule._relist import relisted  # noqa: PLC0415

    with (
        relisted(capsule_dir / "assets.jsonl"),
        open_capsule_member_for_write(
            capsule_dir / "assets.jsonl", mode="a", operation="recording asset consumption"
        ) as fh,
    ):
        # Locked like the capture writers' appends; a failed write leaves no partial line.
        append_line(fh, line.encode("utf-8"))


def list_assets(
    asset_type: str | None,
    status: str | None,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Every registered asset, newest first, optionally filtered.

    *asset_type* and *status* have no default; pass ``None`` to leave a filter off.
    """
    conn = get_read_connection(db_path)
    init_schema(conn)
    try:
        query = "SELECT * FROM assets WHERE 1=1"
        params: list[str] = []
        if asset_type:
            query += " AND asset_type = ?"
            params.append(asset_type)
        if status:
            query += " AND status = ?"
            params.append(status)
        query += " ORDER BY created_at DESC"
        rows = conn.execute(query, params).fetchall()
        return [_row_to_dict(r) for r in rows]
    finally:
        conn.close()


def list_assets_paginated(
    asset_type: str | None,
    status: str | None,
    limit: int = 100,
    offset: int = 0,
    db_path: Path | None = None,
) -> tuple[list[dict[str, Any]], int]:
    """Return ``(page, total)`` from the assets table using SQL pagination.

    Unlike :func:`list_assets` (which fetches every row and returns full specs),
    this selects only the columns the dashboard list view needs — notably
    *omitting* the verbose ``spec_json`` blob — and applies ``LIMIT``/``OFFSET``
    at the SQL layer.  ``total`` is a ``COUNT(*)`` over the same WHERE clause so
    callers can compute ``has_more`` without reading all rows.  Each row also
    carries ``eval_results_total``, so a list view need not read any detail.

    Args:
        asset_type: Optional asset-type filter.
        status: Optional lifecycle-status filter.
        limit: Maximum rows to return in the page.
        offset: Row offset for the page.
        db_path: Registry database path (default: resolved by ``get_read_connection``).

    Returns:
        A tuple ``(rows, total)`` where ``rows`` is the requested page of
        list-view dicts and ``total`` is the full filtered row count.

    Raises:
        StoredRecordError: a row of the page holds text that is not UTF-8.
    """
    conn = get_read_connection(db_path)
    init_schema(conn)
    try:
        where = "WHERE 1=1"
        params: list[Any] = []
        if asset_type:
            where += " AND asset_type = ?"
            params.append(asset_type)
        if status:
            where += " AND status = ?"
            params.append(status)
        total = int(
            conn.execute(
                f"SELECT COUNT(*) FROM assets {where}", params
            ).fetchone()[0]
        )
        with reading_stored_text("a stored asset"):
            rows = conn.execute(
                "SELECT id, name, version, asset_type, status, created_at, "
                "promoted_at, git_commit_sha, "
                "(SELECT COUNT(*) FROM eval_results WHERE asset_id = assets.id) "
                f"AS eval_results_total FROM assets {where} "
                f"ORDER BY {ASSET_KEYSET_ORDER} LIMIT ? OFFSET ?",
                # SQLite takes no larger number, and no table has that many rows.
                [*params, limit, min(offset, 2**63 - 1)],
            ).fetchall()
        page = [{k: r[k] for k in r.keys()} for r in rows]
        return page, total
    finally:
        conn.close()


#: ADR-0206 P2: total order for keyset paging of assets. ``id`` (the primary
#: key) breaks ``created_at`` ties, so equal timestamps page deterministically.
ASSET_KEYSET_ORDER = "created_at DESC, id DESC"


def list_assets_keyset(
    asset_type: str | None,
    status: str | None,
    *,
    limit: int,
    after: tuple[str | None, str] | None = None,
    with_total: bool = False,
    db_path: Path | None = None,
) -> tuple[list[dict[str, Any]], int | None]:
    """Return ``(rows, total)`` — one keyset page of list-view asset rows.

    ADR-0206 P2 (experimental). Rows are ordered ``created_at DESC, id DESC``
    and, when ``after = (created_at, id)`` names the last row of the previous
    page, only rows strictly after it are read — O(page), and stable when
    assets are registered or removed between pages. ``created_at`` is
    ``NOT NULL`` in the schema, so a ``None`` key admits nothing.

    At most ``limit`` rows are returned; callers ask for ``page + 1`` to learn
    whether another page exists. ``total`` is a ``COUNT(*)`` over the same
    filters only when ``with_total`` (the first page), else ``None``.
    ``spec_json`` is not selected. A row of the page with text that is not UTF-8
    raises ``StoredRecordError``.
    """
    conn = get_read_connection(db_path)
    init_schema(conn)
    try:
        where = "WHERE 1=1"
        params: list[Any] = []
        if asset_type:
            where += " AND asset_type = ?"
            params.append(asset_type)
        if status:
            where += " AND status = ?"
            params.append(status)
        total: int | None = None
        if with_total:
            total = int(
                conn.execute(f"SELECT COUNT(*) FROM assets {where}", params).fetchone()[0]
            )
        seek = ""
        seek_params: list[Any] = []
        if after is not None:
            created_at, asset_id = after
            if created_at is None:
                return [], total
            seek = " AND (created_at < ? OR (created_at = ? AND id < ?))"
            seek_params = [created_at, created_at, asset_id]
        with reading_stored_text("a stored asset"):
            rows = conn.execute(
                "SELECT id, name, version, asset_type, status, created_at, "
                f"promoted_at, git_commit_sha FROM assets {where}{seek} "
                f"ORDER BY {ASSET_KEYSET_ORDER} LIMIT ?",
                [*params, *seek_params, max(1, limit)],
            ).fetchall()
        return [{k: r[k] for k in r.keys()} for r in rows], total
    finally:
        conn.close()


def _normalize_version(version: str) -> str:
    """Normalize a semver string: v1 → v1.0.0, 1.0 → 1.0.0."""
    prefix = "v" if version.startswith("v") else ""
    bare = version.lstrip("v")
    parts = bare.split(".")
    while len(parts) < 3:
        parts.append("0")
    return f"{prefix}{'.'.join(parts)}"


def _lookup_forms(version: str) -> tuple[str, ...]:
    """The texts to look a version up by, in order.

    :func:`_normalize_version` pads a pre-release or build part as if it were part of
    the number (``1.0-rc1`` → ``1.0-rc1.0``). It stays first, so a reference keeps
    naming what it named before; the number alone is padded after it
    (``1.0.0-rc1``).
    """
    number = re.split(r"[-+]", version, maxsplit=1)[0]
    number_padded = _normalize_version(number) + version[len(number) :]
    return tuple(dict.fromkeys((version, _normalize_version(version), number_padded)))


def get_asset(
    name: str,
    version: str | None,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """The asset record for ``name@version``.

    *version* ``None`` or ``"latest"`` selects the newest registration. An exact
    version that is not registered is retried in normalised semver form
    (``1.0`` -> ``1.0.0``).

    Raises:
        AssetNotFoundError: no such asset.
        StoredRecordError: its row holds text that is not UTF-8.
    """
    conn = get_read_connection(db_path)
    init_schema(conn)
    try:
        # "latest" and None both mean newest.
        effective_version = version if version and version != "latest" else None
        if effective_version:
            # The exact text first, then as normalized semver (e.g. v1 → v1.0.0).
            row = None
            for form in _lookup_forms(effective_version):
                if row := _asset_row(conn, name, form):
                    break
        else:
            with reading_stored_text("a stored asset", f"{name}@latest"):
                row = conn.execute(
                    f"SELECT * FROM assets WHERE name = ? ORDER BY {ASSET_KEYSET_ORDER} LIMIT 1",
                    (name,),
                ).fetchone()
        if not row:
            raise AssetNotFoundError(f"Asset '{name}@{version or 'latest'}' not found.")
        return _row_to_dict(row)
    finally:
        conn.close()


def latest_selector_note(
    name: str,
    version: str | None,
    resolved_version: str,
    db_path: Path | None = None,
) -> str | None:
    """What to tell a caller whose ``latest`` may not be the version they expect.

    :func:`get_asset` takes ``latest`` (or no version) as the newest
    registration; the label is the highest version. They differ after a hotfix
    of an older line. Either may also be archived, which the note says. ``None``
    when *version* is exact, or the two agree on a version that is not archived.
    The label is over every version, so one that cannot be read is said, not raised:
    the version that was asked for could be read.
    """
    if version and version != "latest":
        return None
    # Lazy import: most callers of this module never touch labels.
    from novafabric.registry.labels import (  # noqa: PLC0415
        LabelError,
        get_label,
        version_status,
    )

    archived = AssetStatus.archived.value
    try:
        with reading_stored_text("a stored asset"):
            label = get_label(name, "latest", db_path=db_path)
            resolved_archived = (
                version_status(name, resolved_version, db_path=db_path) == archived
            )
    except StoredRecordError:
        return (
            f"'{name}@latest' here is the newest registration, {resolved_version}; "
            f"the 'latest' label is not known, because a stored version of '{name}' "
            "cannot be read. Name a version to be exact."
        )
    except (LabelError, ValueError):
        return None
    labelled = label["target_version"]
    if labelled == resolved_version:
        if not resolved_archived:
            return None
        return (
            f"'{name}@latest' is {resolved_version}, which is archived. "
            "Name a version to be exact."
        )
    here = f"{resolved_version} (archived)" if resolved_archived else resolved_version
    if label["target_status"] == archived:
        labelled = f"{labelled} (archived)"
    return (
        f"'{name}@latest' here is the newest registration, {here}; "
        f"the 'latest' label is {labelled}, the highest version. "
        "Name a version to be exact."
    )


def eval_verdict_sha256(asset_id: str, db_path: Path | None = None) -> str | None:
    """Hex sha256 of the asset's recorded eval results — the evidence the promote gate reads.

    Canonical JSON over every ``eval_results`` row of *asset_id* (id, suite, pass flag,
    score, run time), oldest first. ``None`` when the asset has no recorded eval: there
    is no verdict to bind, and none is invented (review cli-b-13).
    """
    conn = get_read_connection(db_path)
    try:
        init_schema(conn)
        rows = conn.execute(
            "SELECT id, suite_name, passed, score_json, run_at FROM eval_results "
            "WHERE asset_id = ? ORDER BY run_at, id",
            (asset_id,),
        ).fetchall()
    finally:
        conn.close()
    if not rows:
        return None
    canonical = json.dumps(
        [
            {"id": r[0], "suite_name": r[1], "passed": bool(r[2]),
             "score_json": r[3], "run_at": r[4]}
            for r in rows
        ],
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def stored_spec_sha256(asset_id: str, db_path: Path | None = None) -> str:
    """SHA-256 (hex) of the spec stored for a registered asset, whatever it holds."""
    conn = get_read_connection(db_path)
    init_schema(conn)
    try:
        return _stored_spec_digest(conn, asset_id)
    finally:
        conn.close()


def _latest_result_per_suite(conn: sqlite3.Connection, asset_id: str) -> list[sqlite3.Row]:
    """The newest ``eval_results`` row of each suite the asset has been evaluated by.

    An eval run writes one row per declared suite, so the newest row alone is only
    the last suite: a later passing suite would hide an earlier failing one.
    """
    latest: dict[str, sqlite3.Row] = {}
    for row in conn.execute(
        "SELECT suite_name, passed, score_json FROM eval_results WHERE asset_id = ? "
        "ORDER BY run_at DESC, rowid DESC",
        (asset_id,),
    ):
        latest.setdefault(row["suite_name"], row)
    return list(latest.values())


def _has_passing_eval(
    conn: sqlite3.Connection, asset_id: str, *, latest_only: bool = False
) -> bool:
    """Whether the agent has a passing eval for the promote gate.

    ``latest_only`` requires the MOST RECENT result of EVERY suite to be a pass.
    Without it any historical pass counts, so an agent that passed once and then
    failed its last ten evals still cleared the gate (review
    replay-lineage-registry-13).
    """
    if latest_only:
        rows = _latest_result_per_suite(conn, asset_id)
        return bool(rows) and all(row["passed"] for row in rows)
    row = conn.execute(
        "SELECT id FROM eval_results WHERE asset_id = ? AND passed = 1 LIMIT 1",
        (asset_id,),
    ).fetchone()
    return row is not None


def _dataset_version(score_json: str | None) -> str | None:
    """The dataset version a stored result was measured on; None when none is recorded."""
    try:
        parsed = json.loads(score_json or "")
    except (json.JSONDecodeError, TypeError):
        return None
    value = parsed.get("dataset_version") if isinstance(parsed, dict) else None
    return None if value is None else str(value)


def _comparable_results(conn: sqlite3.Connection, asset_id: str) -> list[sqlite3.Row]:
    """Newest first: each suite's results on the dataset version of its newest one.

    Pass rates on different datasets are not one sample, so the significance gate
    must not let passes on one outweigh a failure on another.
    """
    current: dict[str, str | None] = {}
    rows: list[sqlite3.Row] = []
    for row in conn.execute(
        "SELECT suite_name, passed, score_json FROM eval_results WHERE asset_id = ? "
        "ORDER BY run_at DESC, rowid DESC",
        (asset_id,),
    ):
        version = _dataset_version(row["score_json"])
        if current.setdefault(row["suite_name"], version) == version:
            rows.append(row)
    return rows


def _unexplained_failures(
    conn: sqlite3.Connection,
    asset_id: str,
    *,
    p0: float,
    p1: float,
    alpha: float,
    beta: float,
) -> list[str]:
    """Suites whose latest result failed and that the SPRT cannot call noise.

    Only ``ACCEPT_H0`` over that suite's own results, newest first, outweighs a
    newer failure; ``CONTINUE`` is not evidence for the older pass. Judged per
    suite so another suite's passes cannot dilute the failing one.
    """
    from novafabric.eval.significance import SprtVerdict, sprt_bernoulli  # noqa: PLC0415

    failing: list[str] = []
    comparable = _comparable_results(conn, asset_id)
    for latest in _latest_result_per_suite(conn, asset_id):
        if latest["passed"]:
            continue
        newest_first = [
            1 if row["passed"] else 0
            for row in comparable
            if row["suite_name"] == latest["suite_name"]
        ]
        verdict, _ = sprt_bernoulli(newest_first, p0=p0, p1=p1, alpha=alpha, beta=beta)
        if verdict is not SprtVerdict.ACCEPT_H0:
            failing.append(latest["suite_name"])
    return sorted(failing)


def _result_score(row: sqlite3.Row) -> float:
    """The numeric score of one result, else 1.0/0.0 from its pass flag.

    The pass flag stands in only where no score is recorded. A recorded one that is not a
    finite number, or a record that cannot be read, is 0.0: it never meets a threshold.
    """
    flag = 1.0 if row["passed"] else 0.0
    if not row["score_json"]:
        return flag
    try:
        parsed = json.loads(row["score_json"])
    except (ValueError, TypeError, RecursionError):
        return 0.0
    score = parsed.get("score") if isinstance(parsed, dict) else parsed
    if score is None:
        return flag
    number = finite_number(score)
    return 0.0 if number is None else number


def _latest_eval_score(conn: sqlite3.Connection, asset_id: str) -> float | None:
    """The lowest score among each suite's most recent result, for the OPA promote gate.

    A suite that failed without a numeric score counts as 0.0. None when the asset
    has never been evaluated.
    """
    rows = _latest_result_per_suite(conn, asset_id)
    return min((_result_score(row) for row in rows), default=None)


# Default SPRT hypotheses / error budgets for the opt-in significance gate
# (ADR-0080). p0 = acceptable pass-rate (H0), p1 = regression-threshold pass-rate
# (H1, p1 < p0). alpha/beta = false-positive / false-negative budgets.
_SIG_DEFAULT_P0 = 0.9
_SIG_DEFAULT_P1 = 0.7
_SIG_DEFAULT_ALPHA = 0.05
_SIG_DEFAULT_BETA = 0.05


def _recent_eval_sequence(
    conn: sqlite3.Connection, asset_id: str, limit: int = 200
) -> list[int]:
    """Chronological pass/fail (1/0) sequence for an asset's recent evals.

    Returns up to ``limit`` most-recent :func:`_comparable_results` ordered
    oldest→newest so a sequential test sees them in arrival order. Empty when never
    evaluated.
    """
    rows = _comparable_results(conn, asset_id)[:limit]
    # rows are newest-first; reverse to chronological for the sequential test.
    return [1 if r["passed"] else 0 for r in reversed(rows)]


def _significant_regression(
    conn: sqlite3.Connection,
    asset_id: str,
    p0: float = _SIG_DEFAULT_P0,
    p1: float = _SIG_DEFAULT_P1,
    alpha: float = _SIG_DEFAULT_ALPHA,
    beta: float = _SIG_DEFAULT_BETA,
    observations: list[int] | None = None,
) -> tuple[bool, str]:
    """Decide whether the recent eval sequence shows a *significant* regression.

    Runs the Wald SPRT (ADR-0080) over the recent pass/fail sequence, **newest
    first**: the test stops at its first boundary, so reading oldest first let a
    run of old passes decide before any later failure was seen. Returns
    ``(blocked, reason)``: ``blocked`` is True only for ``ACCEPT_H1`` (a
    statistically significant regression). ``ACCEPT_H0`` (no regression) and
    ``CONTINUE`` (inconclusive — defer) never block, so a noisy single-run dip
    cannot fire the gate.
    """
    from novafabric.eval.significance import SprtVerdict, sprt_bernoulli  # noqa: PLC0415

    # Default source is the shipped eval_results sequence; callers may override with an
    # evidence-grade Score sequence read from a capsule's scores.jsonl (NF-007).
    if observations is None:
        observations = _recent_eval_sequence(conn, asset_id)
    verdict, llr = sprt_bernoulli(
        observations[::-1], p0=p0, p1=p1, alpha=alpha, beta=beta
    )
    if verdict is SprtVerdict.ACCEPT_H1:
        return True, (
            f"statistically significant regression: SPRT verdict={verdict.value} "
            f"(llr={llr:.3f}, n={len(observations)}, p0={p0}, p1={p1}, "
            f"alpha={alpha}, beta={beta})"
        )
    return False, verdict.value


def _recorded_unsafe_skips(
    name: str, version: str, db_path: Path | None
) -> tuple[int | None, str]:
    """``(count, "")`` over the capsules recorded as consuming ``name@version``.

    ``(None, why)`` when the count cannot be determined: no consuming capsule is
    recorded, one is not in the capsule directory, or its redaction proof cannot
    be read. Never 0 for lack of evidence.
    """
    from novafabric.compliance.export._redaction_gate import (  # noqa: PLC0415
        count_unsafe_skips,
    )
    from novafabric.lineage._store import LineageStore  # noqa: PLC0415

    try:
        with LineageStore(db_path, read=True) as store:
            run_ids = [
                str(r[0])
                for r in store._conn.execute(
                    "SELECT DISTINCT capsule_run_id FROM lineage_edges "
                    "WHERE edge_type = 'consumed' "
                    "AND json_extract(payload, '$.target.asset_ref') = ? "
                    "ORDER BY capsule_run_id",
                    (f"{name}@{version}",),
                )
            ]
        if not run_ids:
            return None, "no capsule is recorded as consuming this asset version"
        base = default_capsule_dir()
        return sum(count_unsafe_skips(base / run_id) for run_id in run_ids), ""
    except Exception as exc:  # any failure to read the evidence is "unknown"
        return None, str(exc)


def _eval_evidence(conn: sqlite3.Connection, asset_id: str) -> list[tuple[Any, ...]]:
    """The stored evaluations the promotion gates judge, to compare before writing."""
    return [
        tuple(r)
        for r in conn.execute(
            "SELECT * FROM eval_results WHERE asset_id = ? ORDER BY rowid", (asset_id,)
        )
    ]


def promote_asset(
    name: str,
    version: str,
    to_status: AssetStatus,
    actor: str,
    force: bool = False,
    db_path: Path | None = None,
    significance_gate: bool = False,
    sig_p0: float = _SIG_DEFAULT_P0,
    sig_p1: float = _SIG_DEFAULT_P1,
    sig_alpha: float = _SIG_DEFAULT_ALPHA,
    sig_beta: float = _SIG_DEFAULT_BETA,
    sig_scores_path: Path | None = None,
    sig_scores_metric: str = "task_pass",
    expected_asset_id: str | None = None,
) -> dict[str, Any]:
    """Move ``name@version`` to *to_status* and return the updated asset record.

    The ungated core: it runs the lifecycle, ``promote`` policy, agent eval and
    opt-in significance checks (``significance_gate`` and the ``sig_*``
    parameters, ADR-0080), but not the protected-stage gate of
    :func:`promote_asset_direct`, which single-actor routes must use. *force*
    overrides the policy and eval gates, not the lifecycle check. Promotion is
    governance metadata only; nothing is deployed. *expected_asset_id* refuses the
    move when name@version is no longer the registration the caller reviewed.
    Archiving works for an asset whose spec cannot be read.

    Raises:
        AssetNotFoundError: no such asset.
        StoredRecordError: its status or type, or its spec when *to_status* is not
            ``archived``, cannot be read.
        InvalidLifecycleTransitionError: *to_status* is not reachable, or the asset
            changed while it was being promoted.
        PromotionBlockedError: a gate refused and *force* is False.
    """
    conn = get_connection(db_path)
    init_schema(conn)
    reading = _any_text(conn) if to_status == AssetStatus.archived else nullcontext()
    try:
        with reading:
            row = _asset_row(conn, name, version)
        # The policy can judge by type, so a type with replaced characters is refused.
        _asset_row(conn, name, version, "asset_type")
        if not row:
            raise AssetNotFoundError(f"Asset '{name}@{version}' not found.")
        if expected_asset_id is not None and row["id"] != expected_asset_id:
            raise InvalidLifecycleTransitionError(
                f"'{name}@{version}' was replaced by a new registration; nothing was "
                "written. Propose the new content for promotion."
            )

        evidence = _eval_evidence(conn, row["id"])
        policy_overridden = _check_promote_gates(
            conn,
            row,
            to_status,
            actor=actor,
            force=force,
            db_path=db_path,
            significance_gate=significance_gate,
            sig_p0=sig_p0,
            sig_p1=sig_p1,
            sig_alpha=sig_alpha,
            sig_beta=sig_beta,
            sig_scores_path=sig_scores_path,
            sig_scores_metric=sig_scores_metric,
        )

        forced = int(
            force and (policy_overridden or row["asset_type"] == AssetType.agent.value)
        )
        promoted_at = _now()
        # The gates ran unlocked (they call the policy engine). Lock, then write only
        # if what they judged still holds: an evaluation recorded meanwhile, or a
        # concurrent status change, would otherwise be silently overridden.
        conn.execute("BEGIN IMMEDIATE")
        if _eval_evidence(conn, row["id"]) != evidence:
            conn.rollback()
            raise InvalidLifecycleTransitionError(
                f"The evaluations of '{name}@{version}' changed while it was being "
                "promoted; nothing was written. Retry."
            )
        cur = conn.execute(
            """
            UPDATE assets
            SET status = ?,
                promoted_at = ?,
                promoted_by = ?,
                forced_promotion = ?
            WHERE id = ? AND status = ?
            """,
            (to_status.value, promoted_at, actor, forced, row["id"], row["status"]),
        )
        if cur.rowcount != 1:
            conn.rollback()
            raise InvalidLifecycleTransitionError(
                f"'{name}@{version}' changed while it was being promoted to "
                f"{to_status.value}; nothing was written. Check its status and retry."
            )
        stored_spec = _stored_spec_digest(conn, row["id"])
        # The history says what was approved, so it may not name a spec the gates never saw.
        if to_status != AssetStatus.archived and stored_spec != spec_digest(row["spec_json"]):
            conn.rollback()
            raise InvalidLifecycleTransitionError(
                f"The spec of '{name}@{version}' changed while it was being promoted; "
                "nothing was written. Retry."
            )
        record_status_change(
            conn,
            asset_name=name,
            version=version,
            from_status=row["status"],
            to_status=to_status.value,
            changed_at=promoted_at,
            changed_by=actor,
            via="promote",
            asset_id=row["id"],
            spec_sha256=stored_spec,
        )
        conn.commit()
        return {
            **_row_to_dict(row),
            "status": to_status.value,
            "promoted_at": promoted_at,
            "promoted_by": actor,
            "forced_promotion": bool(forced),
        }
    finally:
        conn.close()


def _check_promote_gates(
    conn: sqlite3.Connection,
    row: sqlite3.Row,
    to_status: AssetStatus,
    *,
    actor: str,
    force: bool,
    db_path: Path | None = None,
    significance_gate: bool = False,
    sig_p0: float = _SIG_DEFAULT_P0,
    sig_p1: float = _SIG_DEFAULT_P1,
    sig_alpha: float = _SIG_DEFAULT_ALPHA,
    sig_beta: float = _SIG_DEFAULT_BETA,
    sig_scores_path: Path | None = None,
    sig_scores_metric: str = "task_pass",
) -> bool:
    """Every check :func:`promote_asset` runs before it changes a status.

    Lifecycle transition, the ``promote`` policy gate (audited), the agent eval gate
    and the opt-in significance gate. Shared with :func:`rollback_asset`, which runs
    the same checks for a target that was never in production. Mutates nothing.
    Returns whether the policy denied and *force* overrode it.

    Raises:
        InvalidLifecycleTransitionError: *to_status* is not reachable from the row's status.
        StoredRecordError: the status of the row, or its spec when *to_status* is not
            ``archived``, cannot be read.
        PromotionBlockedError: a gate refused and *force* does not override it.
    """
    name, version = row["name"], row["version"]
    current_status = _stored_status(row["status"], name, version)
    if to_status not in _VALID_TRANSITIONS[current_status]:
        raise InvalidLifecycleTransitionError(
            f"Cannot transition '{name}@{version}' from "
            f"{current_status.value} to {to_status.value}."
        )
    # Not even *force* passes this: nobody can say what such a promotion approves.
    # Archiving approves nothing, and is the only step out of production.
    if to_status != AssetStatus.archived:
        with reading_stored_record("a stored asset spec", f"{name}@{version}"):
            stored_json(row["spec_json"], dict)

    # Policy gate — evaluated before the eval-score gate so that OPA
    # decisions are always logged regardless of the eval state.
    engine = get_policy_engine()
    unsafe_skips, unknown_why = _recorded_unsafe_skips(name, version, db_path)
    inp = PolicyInput(
        action="promote",
        subject=PolicySubject(user=actor),
        resource=PolicyResource(
            kind="asset",
            ref=f"{name}@{version}",
            asset_type=row["asset_type"],
            eval_score=_latest_eval_score(conn, row["id"]),
            unsafe_skips=unsafe_skips,
        ),
    )
    decision = engine.evaluate(inp)
    AuditLog(resolve_audit_log_path()).append(
        event_type=(
            AuditEventType.POLICY_ALLOW if decision.allow else AuditEventType.POLICY_DENY
        ),
        actor=actor,
        resource_id=f"{name}@{version}",
        details={
            "decision_id": decision.decision_id,
            "reason": decision.reason,
            "action": "promote",
        },
    )
    if not decision.allow:
        # ADR-0192 wired source. Emitted on the deny itself, not on the
        # raise, so a --force override is still alerted: an operator
        # bypassing a gate is precisely what someone should learn about.
        from novafabric.events.sources import (  # noqa: PLC0415
            emit_policy_violation_alert,
        )

        emit_policy_violation_alert(
            asset_id=f"{name}@{version}",
            decision_reason=decision.reason,
            stage="promote" if not force else "promote (forced)",
            source="nova promote",
        )

        # ADR-0137 lifecycle event, same placement rationale as the alert
        # above: emitted on the DENY, so a --force override is still
        # visible to downstream consumers. `forced` distinguishes them.
        from novafabric.events.lifecycle_sources import (  # noqa: PLC0415
            emit_policy_failed,
        )

        emit_policy_failed(
            asset_id=f"{name}@{version}",
            reason=decision.reason,
            decision_id=decision.decision_id,
            forced=bool(force),
        )
    if not decision.allow and not force:
        raise PromotionBlockedError(
            f"Policy denied promotion of '{name}@{version}': "
            f"{decision.reason} (decision_id={decision.decision_id})"
            + (f"; unsafe_skips unknown: {unknown_why}" if unsafe_skips is None else ""),
            public_message=(
                f"Policy denied promotion of '{name}@{version}' "
                f"{public_denial(decision.reason, what='promotion')} "
                f"(decision_id={decision.decision_id})"
                + ("; unsafe_skips unknown" if unsafe_skips is None else "")
            ),
        )

    def refused(gate: str, reason: str) -> PromotionBlockedError:
        # The policy entry above may be an allow: without this one the audit log
        # would show an allowed promotion and no refusal.
        AuditLog(resolve_audit_log_path()).append(
            event_type=AuditEventType.PROMOTE_REFUSED,
            actor=actor,
            resource_id=f"{name}@{version}",
            details={
                "decision_id": decision.decision_id,
                "gate": gate,
                "to_status": AssetStatus(to_status).value,
                "reason": reason,
            },
        )
        return PromotionBlockedError(reason)

    if (
        row["asset_type"] == AssetType.agent.value
        and to_status in _AGENT_GATE_STATUSES
        and not force
        # The opt-in significance gate judges a newer failure statistically (below);
        # without it, each suite's latest result is the evidence and every one must pass.
        and not _has_passing_eval(conn, row["id"], latest_only=not significance_gate)
    ):
        raise refused(
            "eval",
            f"Agent '{name}@{version}' has no passing evaluation"
            + (
                ""
                if significance_gate
                else " (its most recent evaluation must pass, in every suite)"
            )
            + f". Run `{nova_command('nova eval agent', f'{name}@{version}')}` first, "
            "or use --force to override.",
        )

    # Opt-in statistical-significance gate (ADR-0080, gap-004). Only blocks on
    # a *statistically significant* regression over the recent eval sequence;
    # noise (ACCEPT_H0) and inconclusive evidence (CONTINUE) never block.
    if (
        significance_gate
        and row["asset_type"] == AssetType.agent.value
        and to_status in _AGENT_GATE_STATUSES
        and not force
    ):
        # Optionally source the sequence from an evidence-grade scores.jsonl
        # (NF-007). When no path is given the shipped eval_results path is used —
        # default behavior is byte-for-byte unchanged.
        observations: list[int] | None = None
        if sig_scores_path is not None:
            from novafabric.eval.score_store import scores_at  # noqa: PLC0415
            from novafabric.eval.scores import boolean_metric_outcomes  # noqa: PLC0415

            observations = boolean_metric_outcomes(
                scores_at(sig_scores_path), sig_scores_metric
            )
        failing = _unexplained_failures(
            conn, row["id"], p0=sig_p0, p1=sig_p1, alpha=sig_alpha, beta=sig_beta
        )
        blocked, sig_reason = _significant_regression(
            conn,
            row["id"],
            p0=sig_p0,
            p1=sig_p1,
            alpha=sig_alpha,
            beta=sig_beta,
            observations=observations,
        )
        if blocked:
            raise refused(
                "significance",
                f"Agent '{name}@{version}' blocked by significance gate: "
                f"{sig_reason}. Use --force to override.",
            )
        if failing:
            raise refused(
                "significance",
                f"Agent '{name}@{version}' blocked by significance gate: a newer "
                f"evaluation failed (suite {', '.join(failing)}) and there are too few "
                "passing results on the same dataset version to call it noise. Evaluate "
                "it again, or use --force to override.",
            )
    return not decision.allow


def promote_asset_direct(
    name: str,
    version: str,
    to_status: AssetStatus,
    actor: str,
    force: bool = False,
    db_path: Path | None = None,
    *,
    policy_subject: str | None = None,
    **gate_kwargs: Any,
) -> dict[str, Any]:
    """Single-actor promotion, gated for protected stages (ADR-0312 D1).

    This is the one gate for every single-actor route into a protected stage:
    ``nova promote direct``, ``nova prompt promote``, the ``nova serve`` promote
    endpoints and the ``nova server`` route ``PUT /v0/assets/{id}/promote`` all call
    it, so they refuse and allow exactly the same promotions. :func:`rollback_asset`
    applies the same gate to any target without production history.

    For a target in :data:`PROTECTED_STAGES` the ``promote_direct`` policy action must
    return an explicit allow before :func:`promote_asset` runs. ``force`` does not bypass
    this gate (it only overrides the eval gates), and a :class:`NoopEngine` decision (no
    OPA configured) is not an explicit allow. Other stages are unchanged (ADR-0312 D1).

    *policy_subject* is the ``subject.user`` the policy sees, and defaults to *actor*.
    A caller that has an authenticated identity, such as the HTTP server's credential
    fingerprint, passes it here so an allow rule cannot be satisfied by a
    caller-chosen *actor* label. *actor* is still what ``promoted_by`` records.

    Raises:
        DirectPromotionDeniedError: protected target without an explicit policy allow.
        AssetNotFoundError / InvalidLifecycleTransitionError / PromotionBlockedError:
            as :func:`promote_asset`.
    """
    if to_status in PROTECTED_STAGES:
        conn = get_connection(db_path)
        init_schema(conn)
        try:
            row = _asset_row(conn, name, version, "id, asset_type, status")
        finally:
            conn.close()
        if not row:
            raise AssetNotFoundError(f"Asset '{name}@{version}' not found.")
        current_status = _stored_status(row["status"], name, version)
        if to_status not in _VALID_TRANSITIONS[current_status]:
            # An impossible move is reported as such, not as a policy refusal.
            raise InvalidLifecycleTransitionError(
                f"Cannot transition '{name}@{version}' from "
                f"{current_status.value} to {to_status.value}."
            )
        _require_direct_allow(
            name,
            version,
            to_status,
            asset_type=row["asset_type"],
            actor=actor,
            force=force,
            policy_subject=policy_subject,
        )
        # The allow above was for this registration, not for one that replaces it.
        gate_kwargs.setdefault("expected_asset_id", row["id"])
    return promote_asset(
        name, version, to_status, actor=actor, force=force, db_path=db_path, **gate_kwargs
    )


def _require_direct_allow(
    name: str,
    version: str,
    to_status: AssetStatus,
    *,
    asset_type: str,
    actor: str,
    force: bool,
    policy_subject: str | None,
    via: str = "promote_direct",
) -> None:
    """The ADR-0312 D1 gate: an explicit ``promote_direct`` allow, or refuse.

    Evaluated for every single-actor move into a protected stage — ``nova promote
    direct``, the HTTP promote routes, ``nova prompt promote`` and a rollback whose
    target was never in production. A :class:`NoopEngine` result is not an allow,
    and *force* never bypasses it. Every decision is audited.

    Raises:
        DirectPromotionDeniedError: no explicit allow.
    """
    subject = policy_subject or actor
    engine = get_policy_engine()
    decision = engine.evaluate(
        PolicyInput(
            action="promote_direct",
            subject=PolicySubject(user=subject),
            resource=PolicyResource(
                kind="asset",
                ref=f"{name}@{version}",
                asset_type=asset_type,
                to_status=to_status.value,
            ),
            context={"protected_stage": True, "via": via},
        )
    )
    explicit_allow = decision.allow and not isinstance(engine, NoopEngine)
    details: dict[str, Any] = {
        "decision_id": decision.decision_id,
        "reason": decision.reason,
        "action": "promote_direct",
        "to_status": to_status.value,
        "forced": bool(force),
        "via": via,
    }
    if policy_subject:
        details["actor_label"] = actor
    AuditLog(resolve_audit_log_path()).append(
        event_type=(
            AuditEventType.POLICY_ALLOW if explicit_allow else AuditEventType.POLICY_DENY
        ),
        actor=subject,
        resource_id=f"{name}@{version}",
        details=details,
    )
    if not explicit_allow:
        if isinstance(engine, NoopEngine):
            why = public_why = (
                "no policy engine is configured (opa not on PATH), so there is no "
                "explicit allow"
            )
        else:
            ref = f"(decision_id={decision.decision_id})"
            why = f"policy denied: {decision.reason} {ref}"
            public_why = f"policy denied {public_denial(decision.reason, what='promotion')} {ref}"
        head = (
            f"Direct (single-actor) promotion of '{name}@{version}' into protected "
            f"stage '{to_status.value}' refused: "
        )
        tail = (
            ". Use `nova promote propose` + "
            "`nova promote approve` (maker-checker), or load a policy that allows "
            "action 'promote_direct' (ADR-0312). --force does not bypass this gate."
        )
        raise DirectPromotionDeniedError(head + why + tail, public_message=head + public_why + tail)


#: The longest approval note, in characters. As long as a legal-hold reason may be.
MAX_NOTE_CHARS = 4_000


def approve_asset(
    name: str,
    version: str,
    approver: str,
    note: str = "",
    db_path: Path | None = None,
    *,
    authenticated_as: str | None = None,
    warn: Warn = log_warning,
) -> dict[str, Any]:
    """Record an approval sign-off for an asset pending approval.

    *approver* is stored in the approvals table as given. When the caller is an
    authenticated surface whose *approver* is only a caller-chosen label (``nova
    serve``: a shared token), pass *authenticated_as* (``serve:<token fp>``): the
    hash-chained APPROVE entry is then attributed to it and records *approver* as
    ``approver_label`` — a claim, not an identity (review serve-07).

    *note* is stored as written; *warn* gets a message when it looks like it holds a
    credential.

    Returns a dict with keys: asset_name, asset_version, approver,
    approved_at, approval_id.
    Raises AssetNotFoundError if the asset doesn't exist, and ApprovalNoteTooLongError
    for a *note* over MAX_NOTE_CHARS characters.
    """
    if len(note) > MAX_NOTE_CHARS:
        raise ApprovalNoteTooLongError(
            f"an approval note may be at most {MAX_NOTE_CHARS:,} characters, not "
            f"{len(note):,}; no approval was recorded. Keep a longer text elsewhere and name "
            "it here"
        )
    notice = credential_warning(
        {"note": note}, kept_in="the registry and the audit log"
    )
    conn = get_connection(db_path)
    init_schema(conn)
    try:
        # Held until the insert: an unregister in between would leave a sign-off
        # that the next registration of this name@version inherits.
        conn.execute("BEGIN IMMEDIATE")
        row = _asset_row(conn, name, version, "id, status")
        if not row:
            raise AssetNotFoundError(f"Asset '{name}@{version}' not found.")

        if row["status"] != AssetStatus.pending_approval.value:
            raise InvalidLifecycleTransitionError(
                f"Cannot approve '{name}@{version}': asset must be in pending_approval status "
                f"(current: {row['status']})"
            )

        approval_id = str(uuid.uuid4())
        approved_at = _now()

        conn.execute(
            """
            INSERT INTO approvals
                (approval_id, asset_name, asset_version, approver, approved_at, note)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (approval_id, name, version, approver, approved_at, note),
        )
        conn.commit()
    finally:
        conn.close()

    # Audit write follows the committed DB record; an IO failure here leaves the DB authoritative.
    details: dict[str, Any] = {"approval_id": approval_id, "note": note}
    if authenticated_as is not None:
        details["approver_label"] = approver
    AuditLog(resolve_audit_log_path()).append(
        event_type=AuditEventType.APPROVE,
        actor=authenticated_as or approver,
        resource_id=f"{name}@{version}",
        details=details,
    )
    if notice:
        warn(notice)

    return {
        "asset_name": name,
        "asset_version": version,
        "approver": approver,
        "approved_at": approved_at,
        "approval_id": approval_id,
    }


# ---------------------------------------------------------------------------
# C-1.4 — rollback_asset
# ---------------------------------------------------------------------------


def production_history_versions(
    name: str, db_path: Path | None = None
) -> list[str]:
    """Registered versions of *name* with production history of their own, newest first.

    Read from the append-only ``asset_status_history`` table (each version once).
    Only a history row bound to the version's *current* registration counts (see
    :func:`_history_binds`), so a version number that was unregistered and
    registered again with new content is not listed. This is the evidence
    :func:`rollback_asset` needs to restore a version without the ADR-0312
    ``promote_direct`` gate.
    """
    conn = get_read_connection(db_path)
    init_schema(conn)
    try:
        versions, unreadable = _production_history(conn, name)
        return [v for v in versions if v not in unreadable]
    finally:
        conn.close()


def _parse_utc(ts: str) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(ts)
    except (TypeError, ValueError):
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _history_binds(history: sqlite3.Row, asset: sqlite3.Row) -> bool:
    """Whether a status-history row is evidence about this exact registration.

    A bound row must name the asset row's id **and** the SHA-256 of its current
    ``spec_json``: name@version alone is reusable (unregister, register again), and
    keying evidence by it let new content borrow the old version's production
    history. A legacy row (written before the binding columns, ``asset_id`` NULL)
    counts only if it was written no earlier than this registration: name@version is
    unique in ``assets``, so such a row cannot be about an earlier, since-deleted row.
    An unparseable timestamp is not evidence.
    """
    if history["asset_id"] is not None:
        return bool(
            history["asset_id"] == asset["id"]
            and history["spec_sha256"] == spec_digest(asset["spec_json"])
        )
    changed = _parse_utc(str(history["changed_at"]))
    created = _parse_utc(str(asset["created_at"]))
    return changed is not None and created is not None and changed >= created


@contextmanager
def _unnameable_registration() -> Iterator[None]:
    """Say in a ``StoredRecordError`` of the block what can be done about the record.

    Every command finds a registration by name and version, so none can remove or
    archive one whose name or version is damaged.
    """
    try:
        yield
    except StoredRecordError as exc:
        exc.add_note(
            "no command can repair its name or version: restore the registry from a backup "
            "set with 'nova restore', or correct the row in the registry database"
        )
        raise


def _unreadable_type(asset_type: str) -> bool:
    """Whether :func:`_any_text` had to replace bytes of a stored asset type."""
    return "\ufffd" in asset_type


def _refuse_unknown_newer_status(
    conn: sqlite3.Connection, name: str, current_version: str, asset_type: str
) -> None:
    """Refuse when a version that entered production after *current_version* has a status
    that cannot be read: it may be the one in production, and so the one to withdraw.

    Its content is not compared with the history, unlike for a restore: this only refuses.

    Raises:
        StoredRecordError: there is such a version.
    """
    with _any_text(conn):  # a replaced byte leaves a status unknown
        entered = conn.execute(
            "SELECT a.version, a.status, a.asset_type "
            "FROM asset_status_history h JOIN assets a "
            "ON a.name = h.asset_name AND a.version = h.version "
            "AND (h.asset_id IS NULL OR h.asset_id = a.id) "
            "WHERE h.asset_name = ? AND h.to_status = ? ORDER BY h.id DESC",
            (name, AssetStatus.production.value),
        ).fetchall()
    for row in entered:
        if row["version"] == current_version:
            return
        other = str(row["asset_type"])
        if other == asset_type or _unreadable_type(other):
            _stored_status(row["status"], name, str(row["version"]))


def _production_history(
    conn: sqlite3.Connection, name: str
) -> tuple[list[str], dict[str, StoredRecordError]]:
    """``(versions, unreadable)``: the versions with production history, newest first.

    *unreadable* holds the error of each one whose row is not UTF-8 text. Its content
    cannot be compared with what the history names, so it is no evidence for a restore,
    but it keeps its place: it can be the version that is in production now.

    Raises:
        StoredRecordError: a version text of *name* cannot be read, or a registration that
            was in production is not stored under the name and version its history gives.
            It may be the version in production now, or the one to come back to.
    """
    assets: dict[str, sqlite3.Row | None] = {}
    unreadable: dict[str, StoredRecordError] = {}
    versions: list[str] = []
    for h in conn.execute(
        "SELECT version, asset_id, spec_sha256, changed_at FROM asset_status_history "
        "WHERE asset_name = ? AND to_status = ? ORDER BY id DESC",
        (name, AssetStatus.production.value),
    ):
        version = str(h["version"])
        if h["asset_id"] is not None:
            with _any_text(conn):
                now = conn.execute(
                    "SELECT name, version FROM assets WHERE id = ?", (h["asset_id"],)
                ).fetchone()
            # No row: it was unregistered.
            if now is not None and tuple(now) != (name, version):
                with (
                    _unnameable_registration(),
                    reading_stored_record("a stored asset", f"{name}@{version}"),
                ):
                    raise ValueError("it is not stored under this name and version")
        if version not in assets:
            columns = "id, spec_json, created_at"
            try:
                assets[version] = _asset_row(conn, name, version, columns)
            except StoredRecordError as exc:
                unreadable[version] = exc
                with _any_text(conn):
                    assets[version] = _asset_row(conn, name, version, columns)
        asset = assets[version]
        if version in versions or asset is None:
            continue
        if version in unreadable:
            binds = h["asset_id"] in (None, asset["id"])
        else:
            binds = _history_binds(h, asset)
        if binds:
            versions.append(version)
    # One the history does not lead to: never in production, or before the history had ids.
    with _unnameable_registration(), reading_stored_text("a stored asset", name):
        conn.execute("SELECT version FROM assets WHERE name = ?", (name,)).fetchall()
    return versions, unreadable


def _withdrawn_versions(
    conn: sqlite3.Connection, name: str
) -> tuple[set[str], set[str], set[str]]:
    """``(withdrawn, archived, unclear)``: what a rollback of *name* must not pick by itself.

    *archived* holds the versions an operator archived while they were in
    production, until they enter it again.

    A rollback withdraws the version it archives, until that version enters
    production again. The exception is an undo: a rollback to a version that is
    itself withdrawn says the earlier rollback was the mistake, so the version
    that rollback had put in its place is archived but not withdrawn. Only that
    stand-in is excused (directly, or as the last of several rollbacks in a row).
    A version promoted since the earlier rollback is withdrawn like any other,
    even when the rollback that archives it restores a withdrawn version.

    *unclear* holds archived versions whose history does not say how they left
    production: a rollback row without the restore row written with it, or no
    row at all because another release or tool changed the status.
    """
    stand_in: dict[str, str] = {}  # withdrawn version -> the version restored instead
    entered_via: dict[str, str] = {}
    last_status: dict[str, str] = {}
    archived: set[str] = set()  # by an operator, not by a rollback
    unclear: set[str] = set()
    archiving: sqlite3.Row | None = None  # a rollback's first row, until its second
    for h in conn.execute(
        "SELECT version, from_status, to_status, via, changed_at FROM asset_status_history "
        "WHERE asset_name = ? ORDER BY id",
        (name,),
    ):
        version, via = str(h["version"]), str(h["via"])
        last_status[version] = str(h["to_status"])
        restoring = h["to_status"] == AssetStatus.production.value
        if archiving is not None:
            left = str(archiving["version"])
            if (
                restoring
                and via.startswith("rollback")
                and h["changed_at"] == archiving["changed_at"]
            ):
                undone = stand_in.get(version)
                while undone is not None and undone != left:
                    undone = stand_in.get(undone)
                if undone is None or not entered_via.get(left, "").startswith("rollback"):
                    stand_in[left] = version
            else:
                unclear.add(left)
            archiving = None
        if restoring:
            stand_in.pop(version, None)
            unclear.discard(version)
            archived.discard(version)
            entered_via[version] = via
        elif h["to_status"] == AssetStatus.archived.value:
            if via == "rollback":
                archiving = h
            elif h["from_status"] == AssetStatus.production.value:
                archived.add(version)
    if archiving is not None:
        unclear.add(str(archiving["version"]))
    for a in conn.execute(
        "SELECT version FROM assets WHERE name = ? AND status = ?",
        (name, AssetStatus.archived.value),
    ):
        if last_status.get(str(a["version"])) != AssetStatus.archived.value:
            unclear.add(str(a["version"]))
    return set(stand_in), archived, unclear


def _production_refs(name: str, rows: list[sqlite3.Row]) -> str:
    return ", ".join(
        sorted(f"{row['asset_type']} {name}@{row['version']}" for row in rows)
    )


def _choose_rollback(
    conn: sqlite3.Connection,
    name: str,
    target_version: str | None,
    asset_type: str | None,
) -> tuple[sqlite3.Row, sqlite3.Row, bool]:
    """What :func:`rollback_asset` would do now: ``(withdraw, restore, was_in_production)``.

    Both rows are of one asset type: *asset_type*, else that of *target_version*,
    else the only one with a version of *name* in production.

    Raises:
        AssetNotFoundError, RollbackError, StoredRecordError: as :func:`rollback_asset`
            documents.
    """
    with _any_text(conn):  # one of these is withdrawn
        in_production = {
            str(r["version"]): r
            for r in conn.execute(
                "SELECT * FROM assets WHERE name = ? AND status = ?",
                (name, AssetStatus.production.value),
            )
        }
    if not in_production:
        of_type = f"{asset_type} " if asset_type else "asset "
        raise RollbackError(
            f"No current production version found for {of_type}'{name}'. "
            "Use 'nova list --status production' to check the registry."
        )
    previously_production, unreadable = _production_history(conn, name)
    with _any_text(conn):
        types = {
            str(r["version"]): str(r["asset_type"])
            for r in conn.execute(
                "SELECT version, asset_type FROM assets WHERE name = ?", (name,)
            )
        }

    target_row = None
    if target_version:
        target_row = _asset_row(conn, name, target_version)
        if not target_row:
            raise AssetNotFoundError(
                f"Asset '{name}@{target_version}' not found in the registry."
            )
        target_type = str(target_row["asset_type"])
        if asset_type is not None and asset_type != target_type:
            raise RollbackError(
                f"'{name}@{target_version}' is of type {target_type}, not {asset_type}; "
                "nothing was written. A rollback changes one asset type only."
            )
        asset_type = target_type
    elif asset_type is None:
        live = sorted(
            {
                str(r["asset_type"])
                for r in in_production.values()
                if not _unreadable_type(str(r["asset_type"]))
            }
        )
        if len(live) > 1:
            named = " or ".join(f"--type {t}" for t in live)
            raise AmbiguousAssetTypeError(
                f"'{name}' has a version in production in more than one asset type "
                f"({_production_refs(name, list(in_production.values()))}), so nothing "
                f"was written: a rollback changes one type only. Name it with {named} "
                "(`asset_type` in an HTTP request).",
                live,
            )
        # None readable: the damaged row is all there is to withdraw.
        asset_type = live[0] if live else str(next(iter(in_production.values()))["asset_type"])

    def same_type(stored: str) -> bool:
        # A damaged type may be this one, so it keeps its place as before.
        return stored == asset_type or _unreadable_type(stored)

    candidates = {
        v: r for v, r in in_production.items() if same_type(str(r["asset_type"]))
    }
    if not candidates:
        raise RollbackError(
            f"No current production version found for {asset_type} '{name}'. In "
            "production under this name: "
            f"{_production_refs(name, list(in_production.values()))}; a rollback never "
            "changes an asset of another type."
        )
    previously_production = [
        v for v in previously_production if same_type(types.get(v, ""))
    ]
    # `promote` does not archive the version already in production, so there
    # can be several: the one to withdraw is the latest to enter it.
    current_version = next(
        (v for v in previously_production if v in candidates),
        next(iter(candidates)),
    )
    _refuse_unknown_newer_status(conn, name, current_version, asset_type)

    if target_row is not None:
        if target_version == current_version:
            raise RollbackError(
                f"'{name}@{target_version}' is already the current production version."
            )
    else:
        withdrawn, archived, unclear = _withdrawn_versions(conn, name)
        nameable: list[dict[str, Any]] = [
            {"version": v, "archived_by_operator": None if v in unclear else v in archived}
            for v in previously_production
            if v != current_version and v not in unreadable
        ]
        for v in previously_production:
            if v == current_version or v in withdrawn or v in archived:
                continue
            if v in unreadable:  # an older version is not chosen in its place unsaid
                raise unreadable[v]
            if v in unclear:
                raise RollbackError(
                    f"The status history of '{name}@{v}' does not say whether it was "
                    "withdrawn, so it is not chosen automatically; nothing was written. "
                    "Name the version to restore with --to <version>.",
                    nameable,
                )
            target_row = _asset_row(conn, name, v)
            if target_row is not None:
                break
        if target_row is None:
            raise RollbackError(
                f"No previous production version found for asset '{name}' (type "
                f"{asset_type}) in the registry's status history (a version an earlier "
                "rollback withdrew, or an operator archived while it was in production, "
                "is not chosen automatically). Specify an explicit target with "
                "--to <version>; a version that was never in production needs a "
                "'promote_direct' policy allow (ADR-0312) or maker-checker.",
                nameable,
            )
    # Production history does not make a damaged record fit to restore.
    restored = str(target_row["version"])
    _stored_status(target_row["status"], name, restored)
    with reading_stored_record("a stored asset spec", f"{name}@{restored}"):
        stored_json(target_row["spec_json"], dict)
    return (
        candidates[current_version],
        target_row,
        restored in previously_production,
    )


def rollback_asset(
    name: str,
    target_version: str | None,
    actor: str,
    db_path: Path | None = None,
    *,
    policy_subject: str | None = None,
    asset_type: str | None = None,
) -> dict[str, Any]:
    """Roll back an asset to a version that was previously in production.

    Archives the current production version and puts the target in production in a
    single atomic DB transaction. Both are of one asset type: a name registered
    under several types is never archived in one and restored in another.

    **Gate (ADR-0312 D1).** A rollback restores, without a policy decision, only a
    version the registry's status history (``asset_status_history``) shows was in
    ``production`` before — that is what a rollback is for. Any other explicit
    target is a single-actor move into a protected stage: it must pass the same
    ``promote_direct`` gate as ``nova promote direct`` (an explicit policy allow; a
    NoopEngine is not one) and every check :func:`promote_asset` runs, including the
    lifecycle rules. Without this, ``promote --to staging`` followed by a rollback
    put an unreviewed version into production.

    Args:
        name: Asset name.
        target_version: Explicit version to restore. If ``None``, the most recent
            version with production history, other than the current one, is used;
            no other version is ever chosen automatically. A version an earlier
            rollback withdrew is skipped: only naming it restores it, and the
            version that rollback had restored stays eligible. A version whose last
            exit from production was an operator's archive is skipped too. A version whose
            history does not say whether it was withdrawn is refused.
        actor: Operator identity written to the audit trail and ``promoted_by``.
        db_path: Override the registry DB path.
        policy_subject: The authenticated identity the policy sees for a gated
            target (``serve:<fingerprint>`` over HTTP). Defaults to *actor*.
        asset_type: The asset type to roll back. If ``None``: the type of
            *target_version*, else the only type with a version of *name* in
            production.

    Returns:
        dict with keys: asset_type, archived_version, restored_version, rollback_id,
        skipped_archived, gate (``previously_production`` or ``promote_direct``).
        ``skipped_archived`` is True when the restored version was archived until this
        rollback. The name is historical: no version was skipped.

    Raises:
        AssetNotFoundError: *target_version* doesn't exist.
        RollbackError: No current production version; no previous production
            version (``versions`` lists those that can be named); the target is
            already the current production version; the target or the production
            versions are of another type than *asset_type*; or the versions changed
            while the rollback ran (nothing is written).
        AmbiguousAssetTypeError: a ``RollbackError``. Neither *asset_type* nor
            *target_version* is given, and more than one type has a version of
            *name* in production.
        StoredRecordError: the status or spec of the version to restore, or the version
            text of any registration of *name*, or the status of a version that entered
            production after the one to withdraw, cannot be read. Other damage to another
            version, the one to withdraw included, does not block an explicit target.
        DirectPromotionDeniedError: a target with no production history lacks an
            explicit ``promote_direct`` allow.
        InvalidLifecycleTransitionError / PromotionBlockedError: a target with no
            production history fails the lifecycle or promote gates.
    """
    import logging as _logging
    _log = _logging.getLogger(__name__)

    conn = get_connection(db_path)
    init_schema(conn)
    try:
        # ------------------------------------------------------------------ #
        # 1. Choose the version to withdraw and the one to restore.          #
        # ------------------------------------------------------------------ #
        requested = target_version
        prod_row, target_row, was_in_production = _choose_rollback(
            conn, name, requested, asset_type
        )
        rolled_type = str(target_row["asset_type"])
        current_version = str(prod_row["version"])
        target_version = str(target_row["version"])

        skipped_archived = target_row["status"] == AssetStatus.archived.value

        # ------------------------------------------------------------------ #
        # 2. Gate: restore ungated only with production history (ADR-0312). #
        # ------------------------------------------------------------------ #
        if was_in_production:
            gate = "previously_production"
            if skipped_archived:
                _log.info(
                    "rollback: target version %s@%s is currently archived; "
                    "it will be promoted back to production",
                    name, target_version,
                )
        else:
            gate = "promote_direct"
            evidence = _eval_evidence(conn, target_row["id"])
            _require_direct_allow(
                name,
                target_version,
                AssetStatus.production,
                asset_type=target_row["asset_type"],
                actor=actor,
                force=False,
                policy_subject=policy_subject,
                via="rollback",
            )
            _check_promote_gates(
                conn,
                target_row,
                AssetStatus.production,
                actor=actor,
                force=False,
                db_path=db_path,
            )

        # ------------------------------------------------------------------ #
        # 3. Atomic transaction: archive current, promote target.             #
        # ------------------------------------------------------------------ #
        rollback_id = str(uuid.uuid4())
        rolled_back_at = _now()

        conn.execute("BEGIN EXCLUSIVE")
        try:
            if gate == "promote_direct" and _eval_evidence(conn, target_row["id"]) != evidence:
                raise RollbackError(
                    f"The evaluations of '{name}@{target_version}' changed during the "
                    "rollback; nothing was written. Retry."
                )
            # The versions were chosen before the lock, because the gates call the policy
            # engine. A version promoted since is now the current one: archiving the
            # older one would leave the newest in production and report a rollback.
            try:
                prod_now, target_now, ungated = _choose_rollback(
                    conn, name, requested, asset_type
                )
                changed = (tuple(prod_now), tuple(target_now), ungated) != (
                    tuple(prod_row),
                    tuple(target_row),
                    was_in_production,
                )
            except (AssetNotFoundError, RollbackError):
                changed = True
            if changed:
                raise RollbackError(
                    f"The versions of '{name}' changed during the rollback; nothing was "
                    "written. Check their status and retry."
                )
            # Both rows were read before the transaction. If either has changed,
            # archiving one without restoring the other would leave no production
            # version, so both writes must land or neither.
            archived = conn.execute(
                """
                UPDATE assets
                SET status = ?,
                    promoted_at = ?,
                    promoted_by = ?
                WHERE id = ? AND status = ?
                """,
                (
                    AssetStatus.archived.value,
                    rolled_back_at,
                    actor,
                    prod_row["id"],
                    prod_row["status"],
                ),
            )
            restored = conn.execute(
                """
                UPDATE assets
                SET status = ?,
                    promoted_at = ?,
                    promoted_by = ?,
                    forced_promotion = 0
                WHERE id = ? AND status = ?
                """,
                (
                    AssetStatus.production.value,
                    rolled_back_at,
                    actor,
                    target_row["id"],
                    target_row["status"],
                ),
            )
            if archived.rowcount != 1 or restored.rowcount != 1:
                raise RollbackError(
                    f"'{name}@{current_version}' or '{name}@{target_version}' changed "
                    "during the rollback; nothing was written. Check their status and retry."
                )
            record_status_change(
                conn,
                asset_name=name,
                version=current_version,
                from_status=AssetStatus.production.value,
                to_status=AssetStatus.archived.value,
                changed_at=rolled_back_at,
                changed_by=actor,
                via="rollback",
                asset_id=prod_row["id"],
                spec_sha256=_stored_spec_digest(conn, prod_row["id"]),
            )
            record_status_change(
                conn,
                asset_name=name,
                version=target_version,
                from_status=target_row["status"],
                to_status=AssetStatus.production.value,
                changed_at=rolled_back_at,
                changed_by=actor,
                via=f"rollback:{gate}",
                asset_id=target_row["id"],
                spec_sha256=spec_digest(target_row["spec_json"]),
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise

    finally:
        conn.close()

    # ------------------------------------------------------------------ #
    # 4. Audit entry (outside the DB transaction; DB row is authoritative).#
    # ------------------------------------------------------------------ #
    AuditLog(resolve_audit_log_path()).append(
        event_type=AuditEventType.ROLLBACK,
        actor=actor,
        resource_id=f"{name}@{target_version}",
        details={
            "rollback_id": rollback_id,
            "asset_type": rolled_type,
            "archived_version": current_version,
            "restored_version": target_version,
            "rollback_reason": "manual-rollback",
            "skipped_archived": skipped_archived,
            "gate": gate,
        },
    )

    return {
        "asset_type": rolled_type,
        "archived_version": current_version,
        "restored_version": target_version,
        "rollback_id": rollback_id,
        "skipped_archived": skipped_archived,
        "gate": gate,
    }


# ---------------------------------------------------------------------------
# C-1.7 — unregister_asset
# ---------------------------------------------------------------------------

_UNREGISTER_BLOCKED_STATUSES = {
    AssetStatus.staging,
    AssetStatus.production,
    AssetStatus.pending_approval,
}


def registered_dependents(name: str, version: str, db_path: Path | None = None) -> list[str]:
    """The registered assets whose spec declares *name@version* as a dependency, sorted.

    Empty when *name@version* itself is not registered. Read from the ``depends_on``
    edges each registration wrote, so a dependency declared without a version is not
    counted: it does not name this one.
    """
    conn = get_connection(db_path)
    try:
        init_schema(conn)
        if not conn.execute(
            "SELECT 1 FROM sqlite_master WHERE name = 'lineage_edges'"
        ).fetchone():
            return []
        rows = conn.execute(
            "SELECT DISTINCT a.name || '@' || a.version FROM lineage_edges e "
            "JOIN lineage_nodes t ON t.node_id = e.target_id "
            "JOIN assets a ON e.capsule_run_id = 'reg:' || a.name || '@' || a.version "
            "WHERE e.edge_type = 'depends_on' AND t.kind = 'asset' AND t.ref = :node "
            "AND a.name || '@' || a.version != :ref "
            "AND EXISTS (SELECT 1 FROM assets WHERE name = :name AND version = :version) "
            "ORDER BY 1",
            {
                "node": f"local:{name}@{version}",
                "ref": f"{name}@{version}",
                "name": name,
                "version": version,
            },
        ).fetchall()
    finally:
        conn.close()
    return [str(row[0]) for row in rows]


def unregister_asset(
    name: str,
    version: str,
    actor: str,
    force: bool = False,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Hard-delete an asset from the registry.

    Allowed without ``force``: development, validated, archived.
    Blocked without ``force``: staging, production, pending_approval.
    Blocked even with ``force``: a version a protected label points at, since
    registering that number again would change what the label serves.

    Deletes the assets row, eval_results rows (by asset_id), approvals rows
    (by name+version), and the synthetic ``reg:<name>@<version>`` lineage edges
    written by :func:`_record_declared_deps`.  Real consumed/depends_on edges
    are preserved — they record what actually happened in captured runs.

    The ``UNREGISTER`` audit entry is appended before the delete commits, so a
    delete never happens without one: if the entry cannot be written, the delete
    is rolled back and the error propagates. (If the commit itself then fails,
    the log holds an entry for a delete that did not happen.)

    Returns a snapshot of the deleted asset row.
    """
    conn = get_connection(db_path)
    init_schema(conn)
    try:
        _ensure_label_protection_schema(conn)
        # Locked before the status is read: a promotion landing between the check
        # and the delete would otherwise be deleted without --force.
        conn.execute("BEGIN EXCLUSIVE")
        try:
            # Removing an asset is how a damaged one is repaired, so its spec may hold anything,
            # text that is not UTF-8 too. A damaged status still refuses: it may be production.
            with _any_text(conn):
                row = _asset_row(conn, name, version)
            if not row:
                raise AssetNotFoundError(f"Asset '{name}@{version}' not found.")

            current_status = _stored_status(row["status"], name, version)
            if current_status in _UNREGISTER_BLOCKED_STATUSES and not force:
                raise UnregisterBlockedError(
                    f"Cannot unregister '{name}@{version}': asset is in "
                    f"{current_status.value} status. Archive it first, or use --force."
                )
            held = _protected_labels_on(conn, name, version)
            if held:
                raise UnregisterBlockedError(
                    f"Cannot unregister '{name}@{version}': protected label {held} "
                    "points at it (--force does not override). First move the label to "
                    "another version with 'nova label propose-move' and 'nova label "
                    "approve-move'."
                )

            asset_id = row["id"]
            snapshot = _row_to_dict(row)

            conn.execute("DELETE FROM eval_results WHERE asset_id = ?", (asset_id,))
            conn.execute(
                "DELETE FROM approvals WHERE asset_name = ? AND asset_version = ?",
                (name, version),
            )
            conn.execute("DELETE FROM assets WHERE id = ?", (asset_id,))
            _delete_synthetic_lineage_edges(conn, name, version)
            # rlr-04: an open proposal reviewed the content just removed; it must not
            # carry over to whatever is registered under this version next.
            conn.execute(
                "UPDATE promotion_proposals SET state = 'superseded' "
                "WHERE asset_name = ? AND asset_version = ? AND state = 'open'",
                (name, version),
            )
            AuditLog(resolve_audit_log_path()).append(
                event_type=AuditEventType.UNREGISTER,
                actor=actor,
                resource_id=f"{name}@{version}",
                details={
                    "asset_id": asset_id,
                    "status_at_deletion": current_status.value,
                    "forced": force,
                },
            )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
    finally:
        conn.close()

    return snapshot


def _delete_synthetic_lineage_edges(
    conn: sqlite3.Connection, name: str, version: str
) -> None:
    """Remove the synthetic reg: lineage edges written at registration time.

    The caller commits. A registry that never recorded a dependency has no
    lineage table, so there is nothing to remove.
    """
    if not conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'lineage_edges'"
    ).fetchone():
        return
    conn.execute(
        "DELETE FROM lineage_edges WHERE capsule_run_id = ?",
        (f"reg:{name}@{version}",),
    )


# ---------------------------------------------------------------------------
# C-1.6 — list_stale_assets
# ---------------------------------------------------------------------------


def list_stale_assets(
    stale_days: int = 30,
    asset_type: str | None = None,
    status: str | None = None,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    """Return assets that have had no activity in the last *stale_days* days.

    "Activity" is defined as the most recent of:
    - ``promoted_at`` (last lifecycle promotion)
    - ``last_consumed_at`` from ``assets.jsonl`` records indexed in the
      lineage store (C-1.1); ``None`` if not recorded.
    - ``run_at`` from ``eval_results`` rows.

    Assets where ``last_activity_at < now - stale_days`` are considered stale.
    """
    from datetime import datetime, timedelta, timezone

    conn = get_read_connection(db_path)
    init_schema(conn)
    try:
        query = "SELECT * FROM assets WHERE 1=1"
        params: list[str] = []
        if asset_type:
            query += " AND asset_type = ?"
            params.append(asset_type)
        if status:
            query += " AND status = ?"
            params.append(status)
        query += " ORDER BY created_at DESC"
        rows = conn.execute(query, params).fetchall()
        assets = [_row_to_dict(r) for r in rows]

        # Fetch the most recent eval_run_at per asset from eval_results.
        eval_run_map: dict[str, str] = {}
        eval_rows = conn.execute(
            "SELECT asset_id, MAX(run_at) AS last_eval FROM eval_results GROUP BY asset_id"
        ).fetchall()
        for r in eval_rows:
            eval_run_map[r["asset_id"]] = r["last_eval"]
    finally:
        conn.close()

    # Try to get last_consumed_at from the lineage store (C-1.1).
    # This is best-effort: if the lineage store is unavailable, we skip it.
    last_consumed_map: dict[str, str] = {}
    try:
        from novafabric.lineage._store import LineageStore

        lineage_store = LineageStore(db_path, read=True)
        lconn = lineage_store._conn
        consumed_rows = lconn.execute(
            """
            SELECT payload FROM lineage_edges
            WHERE edge_type = 'consumed'
            ORDER BY created_at DESC
            """
        ).fetchall()
        import json as _json

        for row in consumed_rows:
            try:
                payload = _json.loads(row["payload"])
                # source is the run node; target carries the asset_ref
                target = payload.get("target", {})
                asset_ref = target.get("asset_ref", "")
                if not asset_ref:
                    continue
                # asset_ref is "name@version"; extract name+version
                if "@" not in asset_ref:
                    continue
                name_part, ver_part = asset_ref.rsplit("@", 1)
                key = f"{name_part}@{ver_part}"
                created_at = payload.get("created_at", "")
                if created_at and key not in last_consumed_map:
                    last_consumed_map[key] = created_at
            except Exception:
                continue
    except Exception:
        pass

    cutoff = datetime.now(timezone.utc) - timedelta(days=stale_days)
    stale: list[dict[str, Any]] = []

    for a in assets:
        # Gather candidate activity timestamps
        candidates: list[datetime] = []
        for ts_str in [a.get("promoted_at"), a.get("created_at")]:
            if ts_str:
                try:
                    dt = datetime.fromisoformat(ts_str.replace("Z", "+00:00"))
                    if dt.tzinfo is None:
                        dt = dt.replace(tzinfo=timezone.utc)
                    candidates.append(dt)
                except ValueError:
                    pass

        # eval last run
        eval_ts = eval_run_map.get(a["id"])
        if eval_ts:
            try:
                dt = datetime.fromisoformat(eval_ts.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                candidates.append(dt)
            except ValueError:
                pass

        # last consumed (C-1.1 lineage)
        asset_key = f"{a['name']}@{a['version']}"
        consumed_ts = last_consumed_map.get(asset_key)
        if consumed_ts:
            try:
                dt = datetime.fromisoformat(consumed_ts.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                candidates.append(dt)
            except ValueError:
                pass

        if not candidates:
            continue

        last_activity = max(candidates)
        if last_activity < cutoff:
            days_stale = (datetime.now(timezone.utc) - last_activity).days
            row_out = dict(a)
            row_out["last_activity_at"] = last_activity.isoformat()
            row_out["days_stale"] = days_stale
            stale.append(row_out)

    return stale


# ---------------------------------------------------------------------------
# D-5 — Maker-checker dual-approval (ADR-0058)
# ---------------------------------------------------------------------------


def new_proposal_id() -> str:
    """A fresh proposal id. The maker signs over it, so the client chooses it (ADR-0312)."""
    return str(uuid.uuid4())


def _require_proposal_id(proposal_id: str) -> None:
    try:
        canonical = str(uuid.UUID(proposal_id))
    except (ValueError, TypeError, AttributeError):
        canonical = ""
    if canonical != proposal_id:
        raise ValueError(f"proposal_id must be a canonical UUID string, got {proposal_id!r}")


def proposal_verification(row: sqlite3.Row | dict[str, Any]) -> str:
    """``"verified"`` for a row written under ADR-0312, else ``"unverified"`` (legacy)."""
    keys = row.keys()
    scheme = row["signoff_scheme"] if "signoff_scheme" in keys else None
    return "verified" if scheme else "unverified"


def get_open_proposal(
    name: str, version: str, db_path: Path | None = None
) -> dict[str, Any] | None:
    """Return the open promotion proposal for ``name@version``, or ``None``.

    The dict carries every stored column plus ``verification`` (``"verified"`` /
    ``"unverified"``); a legacy row stored before ADR-0312 reads as ``"unverified"``.
    The approver needs ``proposal_id``, ``to_status`` and ``proposer_sig`` to build the
    payload it signs (:func:`novafabric.registry.signers.approval_payload`).
    """
    conn = get_read_connection(db_path)
    init_schema(conn)
    try:
        row = conn.execute(
            "SELECT * FROM promotion_proposals "
            "WHERE asset_name = ? AND asset_version = ? AND state = 'open'",
            (name, version),
        ).fetchone()
    finally:
        conn.close()
    if row is None:
        return None
    result: dict[str, Any] = {k: row[k] for k in row.keys()}
    result["verification"] = proposal_verification(row)
    return result


def asset_spec_sha256(name: str, version: str, db_path: Path | None = None) -> str:
    """``spec_digest`` of the registered asset's ``spec_json`` — what a maker-checker
    proposal and approval sign (review replay-lineage-registry-04)."""
    conn = get_read_connection(db_path)
    init_schema(conn)
    try:
        row = conn.execute(
            "SELECT spec_json FROM assets WHERE name = ? AND version = ?", (name, version)
        ).fetchone()
    finally:
        conn.close()
    if not row:
        raise AssetNotFoundError(f"Asset '{name}@{version}' not found.")
    return spec_digest(row["spec_json"])


def propose_promotion(
    name: str,
    version: str,
    to_status: AssetStatus,
    proposer: str,
    proposer_key_fp: str,
    proposer_sig: str,
    db_path: Path | None = None,
    *,
    proposal_id: str,
    trust_list: SignerTrustList | None = None,
) -> dict[str, Any]:
    """Create a promotion proposal (maker step), verifying the maker's signature.

    The signature must verify over
    :func:`~novafabric.registry.signers.proposal_payload` for *proposal_id* with the
    public key the signer trust list binds to *proposer*, and that identity must hold the
    ``proposer`` role (ADR-0312). An open proposal stored before ADR-0312 (unverified)
    is superseded rather than blocking the asset forever.

    Raises:
        AssetNotFoundError: asset does not exist.
        InvalidLifecycleTransitionError: transition not allowed from current status.
        SignerVerificationError: trust list missing/malformed, key unbound or bound to
            another identity, role missing, or signature invalid.
        SoDViolationError: a verified open proposal already exists, or the id was used.
        ValueError: *proposal_id* is not a canonical UUID.
    """
    _require_proposal_id(proposal_id)
    trust = trust_list or load_signer_trust_list()
    conn = get_connection(db_path)
    init_schema(conn)
    superseded: str | None = None
    superseded_reason = ""
    try:
        # One writer from the first read to the insert, or two makers both find no
        # open proposal and both open one. Closing without a commit rolls back.
        conn.execute("BEGIN IMMEDIATE")
        row = _asset_row(conn, name, version)
        if not row:
            raise AssetNotFoundError(f"Asset '{name}@{version}' not found.")

        current_status = _stored_status(row["status"], name, version)
        if to_status not in _VALID_TRANSITIONS[current_status]:
            raise InvalidLifecycleTransitionError(
                f"Cannot transition '{name}@{version}' from "
                f"{current_status.value} to {to_status.value}."
            )

        maker: TrustedSigner = trust.verify(
            claimed_identity=proposer,
            key_fp=proposer_key_fp,
            role="proposer",
            payload=proposal_payload(
                proposal_id=proposal_id, name=name, version=version,
                to_status=to_status.value, spec_sha256=spec_digest(row["spec_json"]),
            ),
            signature=proposer_sig,
            party="proposer",
        )

        existing = conn.execute(
            "SELECT * FROM promotion_proposals "
            "WHERE asset_name = ? AND asset_version = ? AND state = 'open'",
            (name, version),
        ).fetchone()
        if existing:
            # An unverified (legacy) proposal, or one whose target the status has
            # since passed, can never be approved (approve_promotion refuses it), so
            # leaving it open would block the asset forever.
            if proposal_verification(existing) != "verified":
                superseded_reason = "unverified"
            elif (
                _stored_status(existing["to_status"], name, version)
                not in _VALID_TRANSITIONS[current_status]
            ):
                superseded_reason = "unreachable"
            else:
                raise SoDViolationError(
                    f"An open proposal ({existing['proposal_id']}) already exists for "
                    f"'{name}@{version}'. Approve it before opening a new one."
                )
            superseded = str(existing["proposal_id"])
            conn.execute(
                "UPDATE promotion_proposals SET state = 'superseded' "
                "WHERE proposal_id = ? AND state = 'open'",
                (superseded,),
            )

        proposed_at = _now()
        try:
            conn.execute(
                """
                INSERT INTO promotion_proposals
                    (proposal_id, asset_name, asset_version, to_status,
                     proposer, proposer_key_fp, proposer_sig, proposed_at, state,
                     signoff_scheme)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'open', ?)
                """,
                (proposal_id, name, version, to_status.value,
                 maker.identity, maker.fingerprint, proposer_sig, proposed_at,
                 SIGNOFF_SCHEME),
            )
        except sqlite3.IntegrityError as exc:
            conn.rollback()
            raise SoDViolationError(
                f"Proposal id {proposal_id} has already been used; sign a new proposal."
            ) from exc
        conn.commit()
    finally:
        conn.close()

    details: dict[str, Any] = {
        "proposal_id": proposal_id,
        "to_status": to_status.value,
        "proposer_key_fp": maker.fingerprint,
        "signoff_scheme": SIGNOFF_SCHEME,
    }
    if superseded:
        details[f"superseded_{superseded_reason}_proposal"] = superseded
    AuditLog(resolve_audit_log_path()).append(
        event_type=AuditEventType.PROMOTE_PROPOSE,
        actor=maker.identity,
        resource_id=f"{name}@{version}",
        details=details,
    )
    return {
        "proposal_id": proposal_id,
        "asset_name": name,
        "asset_version": version,
        "to_status": to_status.value,
        "proposer": maker.identity,
        "proposer_key_fp": maker.fingerprint,
        "proposed_at": proposed_at,
        "state": "open",
        "verification": "verified",
        "superseded": superseded,
        "superseded_reason": superseded_reason,
    }


def _revert_approval(db_path: Path | None, proposal_id: str, asset_id: str) -> None:
    """Return an approved-but-unexecuted proposal to ``open`` (clears the approval).

    It is ``superseded`` instead when the registration it was approved for is gone
    (an open proposal there could never be approved and would block a new one), or
    when a newer proposal was opened meanwhile: there is one open proposal per version.
    """
    conn = get_connection(db_path)
    init_schema(conn)
    try:
        conn.execute(
            "UPDATE promotion_proposals SET state = CASE WHEN EXISTS "
            "(SELECT 1 FROM assets WHERE id = ?) AND NOT EXISTS "
            "(SELECT 1 FROM promotion_proposals AS newer WHERE newer.state = 'open' "
            "AND newer.asset_name = promotion_proposals.asset_name "
            "AND newer.asset_version = promotion_proposals.asset_version) "
            "THEN 'open' ELSE 'superseded' END, "
            "approver = NULL, approver_key_fp = NULL, approver_sig = NULL, "
            "approved_at = NULL WHERE proposal_id = ? AND state = 'approved'",
            (asset_id, proposal_id),
        )
        conn.commit()
    finally:
        conn.close()


def _reopen_unexecuted_approval(
    db_path: Path | None,
    proposal_id: str,
    asset_id: str,
    *,
    to_status: str,
    actor: str,
    resource_id: str,
    cause: BaseException,
) -> None:
    """After a failed execution, reopen the proposal unless the asset did move.

    Never raises: the caller is already propagating *cause*.
    """
    try:
        conn = get_connection(db_path)
        try:
            row = conn.execute(
                "SELECT status FROM assets WHERE id = ?", (asset_id,)
            ).fetchone()
        finally:
            conn.close()
        if row is not None and row["status"] == to_status:
            return  # the failure came after the write: the approval took effect
        _revert_approval(db_path, proposal_id, asset_id)
        AuditLog(resolve_audit_log_path()).append(
            event_type=AuditEventType.PROMOTE_APPROVE_REVERTED,
            actor=actor,
            resource_id=resource_id,
            details={
                "proposal_id": proposal_id,
                "to_status": to_status,
                "reason": f"{type(cause).__name__}: {cause}"[:500],
            },
        )
    except Exception:
        logging.getLogger(__name__).error(
            "could not reopen or record proposal %s after a failed promotion of %s; "
            "it may still read 'approved'",
            proposal_id,
            resource_id,
            exc_info=True,
        )


def approve_promotion(
    name: str,
    version: str,
    approver: str,
    approver_key_fp: str,
    approver_sig: str,
    db_path: Path | None = None,
    *,
    trust_list: SignerTrustList | None = None,
) -> dict[str, Any]:
    """Counter-sign an open promotion proposal (checker step) and execute the transition.

    Both signatures are verified against the signer trust list (ADR-0312): the stored
    maker signature is re-verified (so an edited proposal, or a maker since removed from
    the list, is refused) and the checker's signature must verify over
    :func:`~novafabric.registry.signers.approval_payload` for this exact proposal. SoD
    compares the identities the trust list binds the two keys to.

    Raises:
        AssetNotFoundError: no open proposal for this asset.
        UnverifiedProposalError: the open proposal predates ADR-0312.
        SignerVerificationError: either signature or binding fails (``exc.party`` says
            which side).
        SelfApprovalError: maker and checker are the same bound identity or key.
        SoDViolationError: the proposal stopped being open while approving.
    """
    trust = trust_list or load_signer_trust_list()
    conn = get_connection(db_path)
    init_schema(conn)
    try:
        proposal = conn.execute(
            "SELECT * FROM promotion_proposals "
            "WHERE asset_name = ? AND asset_version = ? AND state = 'open'",
            (name, version),
        ).fetchone()
        if not proposal:
            raise AssetNotFoundError(
                f"No open promotion proposal found for '{name}@{version}'."
            )
        proposal_id = str(proposal["proposal_id"])
        to_status = str(proposal["to_status"])
        if proposal_verification(proposal) != "verified":
            raise UnverifiedProposalError(
                f"Open proposal {proposal_id} for '{name}@{version}' is unverified: it was "
                "stored before maker-checker signatures were verified (ADR-0312) and cannot "
                "be approved. Open a new one with `nova promote propose` (it supersedes "
                "the unverified proposal).",
                party="proposer",
            )

        asset_row = conn.execute(
            "SELECT id, spec_json FROM assets WHERE name = ? AND version = ?", (name, version)
        ).fetchone()
        if not asset_row:
            raise AssetNotFoundError(f"Asset '{name}@{version}' not found.")
        # Review replay-lineage-registry-04: the maker signed the content's digest, so
        # re-verifying over the *current* content refuses a swap made since.
        current_sha256 = spec_digest(asset_row["spec_json"])
        try:
            maker = trust.verify(
                claimed_identity=str(proposal["proposer"]),
                key_fp=str(proposal["proposer_key_fp"]),
                role="proposer",
                payload=proposal_payload(
                    proposal_id=proposal_id, name=name, version=version,
                    to_status=to_status, spec_sha256=current_sha256,
                ),
                signature=str(proposal["proposer_sig"]),
                party="proposer",
            )
        except SignerVerificationError as exc:
            raise SignerVerificationError(
                f"{exc} — the proposal does not cover '{name}@{version}' as it is now: its "
                "content changed since it was proposed, or the proposal was signed before "
                "content binding (scheme v1). Re-propose to review the current content.",
                party="proposer",
            ) from exc
        checker = trust.verify(
            claimed_identity=approver,
            key_fp=approver_key_fp,
            role="approver",
            payload=approval_payload(
                proposal_id=proposal_id, name=name, version=version, to_status=to_status,
                proposer_sig=str(proposal["proposer_sig"]), spec_sha256=current_sha256,
            ),
            signature=approver_sig,
            party="approver",
        )
        if checker.identity == maker.identity or checker.fingerprint == maker.fingerprint:
            raise SelfApprovalError(
                f"SoD violation: maker and checker resolve to the same bound identity "
                f"{maker.identity!r} — they must be different people with distinct "
                "keypairs bound in the signer trust list."
            )

        approved_at = _now()
        cur = conn.execute(
            """
            UPDATE promotion_proposals
            SET state = 'approved', approver = ?, approver_key_fp = ?,
                approver_sig = ?, approved_at = ?
            WHERE proposal_id = ? AND state = 'open'
            """,
            (checker.identity, checker.fingerprint, approver_sig, approved_at, proposal_id),
        )
        if cur.rowcount != 1:
            conn.rollback()
            raise SoDViolationError(
                f"Proposal {proposal_id} is no longer open; nothing was approved."
            )
        conn.commit()
    finally:
        conn.close()

    try:
        AuditLog(resolve_audit_log_path()).append(
            event_type=AuditEventType.PROMOTE_APPROVE,
            actor=checker.identity,
            resource_id=f"{name}@{version}",
            details={
                "proposal_id": proposal_id,
                "to_status": to_status,
                "approver_key_fp": checker.fingerprint,
                "proposer": maker.identity,
                "proposer_key_fp": maker.fingerprint,
                "signoff_scheme": SIGNOFF_SCHEME,
            },
        )
        result = promote_asset(
            name,
            version,
            AssetStatus(to_status),
            actor=checker.identity,
            db_path=db_path,
            expected_asset_id=asset_row["id"],
        )
    except BaseException as exc:
        # A gate refusal, or anything unexpected (policy engine, disk, lock,
        # interrupt), after the approval was recorded: unless the asset moved, the
        # proposal returns to open so it can be approved again, and the log records
        # that the approval took no effect (review replay-lineage-registry-17).
        _reopen_unexecuted_approval(
            db_path,
            proposal_id,
            asset_row["id"],
            to_status=to_status,
            actor=checker.identity,
            resource_id=f"{name}@{version}",
            cause=exc,
        )
        raise
    result["proposal_id"] = proposal_id
    result["approver"] = checker.identity
    result["approved_at"] = approved_at
    result["verification"] = "verified"
    return result
