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

"""Deployment-label registry operations (ADR-0113).

Extends the existing local SQLite registry with one **additive** table,
``asset_label_history`` — an append-only audit log of label moves. The
current pointer of a label is a projection (the newest row per
``(asset_name, label)``); it is always reconstructible from history alone.
SQLite triggers enforce append-only at the storage layer: ``UPDATE`` and
``DELETE`` on the table abort.

Invariants (ADR-0113 D1–D4; spec ``the private design/spec/asset-labels-v0.md``):

* **Append-only moves** — :func:`set_label` only ever inserts; prior rows
  are never mutated or deleted.
* **Fail-closed targets** — setting a label to a version that does not
  exist in the registry errors and writes no row.
* **Reserved ``latest``** — auto-maintained (always the highest registered
  version), never user-settable.
* **Resolution freeze** — :func:`resolve_asset_ref` resolves a
  ``<type>:<name>@<label-or-version>`` reference to the concrete immutable
  version + content hash and returns the capsule-ready
  :class:`~novafabric.spec.asset_labels.ResolvedAssetRef` record. Replay
  uses the frozen version, never the label.
"""

from __future__ import annotations

import getpass
import json
import re
import sqlite3
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from novafabric._command_line import gap, nova_command
from novafabric._sqlite_snapshot import NoWriteReader
from novafabric.capture._ulid import new_ulid
from novafabric.registry.read_only import RowLimit, reading, stored_rows
from novafabric.registry.store import get_connection, get_read_connection, init_schema
from novafabric.spec.asset_labels import (
    RESERVED_LABEL_LATEST,
    AssetLabelMove,
    ResolvedAssetRef,
    validate_label_name,
)


class LabelError(Exception):
    """Base class for deployment-label failures."""


class LabelNotFoundError(LabelError):
    """No label matches the requested ``(asset_name, label)``."""


class LabelTargetNotFoundError(LabelError):
    """The target version does not exist in the registry (fail-closed)."""


class ReservedLabelError(LabelError):
    """The label is registry-maintained and read-only to the user."""


class ProtectedLabelError(LabelError):
    """The label is protected (ADR-0114): direct set refused; use maker-checker."""


class UnresolvableRefError(LabelError):
    """An ``<asset_type>:<asset_name>@<selector>`` reference cannot resolve."""


_LABEL_SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS asset_label_history (
    move_id          TEXT PRIMARY KEY,
    schema_version   TEXT NOT NULL,
    label            TEXT NOT NULL,
    asset_name       TEXT NOT NULL,
    asset_type       TEXT,
    target_version   TEXT NOT NULL,
    previous_version TEXT,
    content_hash     TEXT,
    reason           TEXT,
    moved_at         TEXT NOT NULL,
    moved_by         TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_asset_label_history_key
    ON asset_label_history(asset_name, label, moved_at DESC);
CREATE TRIGGER IF NOT EXISTS trg_asset_label_history_no_update
    BEFORE UPDATE ON asset_label_history
    BEGIN SELECT RAISE(ABORT, 'asset_label_history is append-only'); END;
CREATE TRIGGER IF NOT EXISTS trg_asset_label_history_no_delete
    BEFORE DELETE ON asset_label_history
    BEGIN SELECT RAISE(ABORT, 'asset_label_history is append-only'); END;
"""


def ensure_label_schema(conn: sqlite3.Connection) -> None:
    """Create the additive label-history table (idempotent, additive-only)."""
    conn.executescript(_LABEL_SCHEMA_SQL)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _now_not_before(previous: str | None) -> str:
    """Now, or *previous* when this clock is behind the row being replaced.

    The newest timestamp is the row in force, so a row written after the clock
    stepped back (or by a host whose clock is behind) would be reported as applied
    and never take effect. Equal timestamps are ordered by rowid.
    """
    now = _now()
    return max(now, previous) if previous else now


def _open(db_path: Path | None, *, read: bool = False) -> sqlite3.Connection:
    conn = get_read_connection(db_path) if read else get_connection(db_path)
    init_schema(conn)
    ensure_label_schema(conn)
    return conn


def _asset_version_row(
    conn: sqlite3.Connection,
    asset_name: str,
    version: str,
    asset_type: str | None = None,
    columns: str = "*",
) -> sqlite3.Row | None:
    query = f"SELECT {columns} FROM assets WHERE name = ? AND version = ?"
    params: list[str] = [asset_name, version]
    if asset_type:
        query += " AND asset_type = ?"
        params.append(asset_type)
    row: sqlite3.Row | None = conn.execute(query, params).fetchone()
    return row


#: The SemVer shape ``spec.models`` accepts for a registered asset version, with
#: groups for the parts that order it. ASCII digits only (``[0-9]``, not ``\d``):
#: the key below calls ``int()`` on them.
_SEMVER_PARTS_RE = re.compile(
    r"^v?([0-9]+)\.([0-9]+)(?:\.([0-9]+))?"
    r"(?:-([0-9A-Za-z.]+))?(?:\+[0-9A-Za-z.]+)?\Z"
)


def _semver_key(version: str) -> tuple[Any, ...] | None:
    """SemVer 2.0.0 precedence key for *version*, or ``None`` if it is not SemVer.

    Major, minor and patch compare numerically (a missing patch is 0, so ``1.2``
    equals ``1.2.0``). A pre-release sorts below its release; its dot-separated
    identifiers compare numerically when all-digit, lexically otherwise, a numeric
    identifier below an alphanumeric one, and a shorter list below a longer one
    it prefixes. Build metadata (``+…``) and a ``v`` prefix do not affect order.
    """
    match = _SEMVER_PARTS_RE.match(version)
    if match is None:
        return None
    major, minor, patch, pre = match.groups()
    core = (int(major), int(minor), int(patch or 0))
    if pre is None:
        return (*core, 1, ())
    identifiers = tuple(
        (0, int(part), "") if part.isdigit() else (1, 0, part)
        for part in pre.split(".")
    )
    return (*core, 0, identifiers)


def _latest_version_row(
    conn: sqlite3.Connection,
    asset_name: str,
    asset_type: str | None = None,
) -> sqlite3.Row | None:
    """The highest registered version of an asset (the ``latest`` target).

    Managed integer versions (ADR-0112 prompts) order numerically. Otherwise
    SemVer versions (every ``nova register`` asset) order by SemVer precedence,
    so a ``1.4.1`` hotfix registered after ``2.0.0`` does not become ``latest``.
    Versions of equal precedence (``1.2`` and ``1.2.0``, or two build-metadata
    variants) go to the newest ``created_at``. An asset with neither kind of
    version falls back to the newest ``created_at`` row.
    """
    # Not spec_json, which would hold every version at once.
    query = "SELECT rowid, version, created_at FROM assets WHERE name = ?"
    params: list[str] = [asset_name]
    if asset_type:
        query += " AND asset_type = ?"
        params.append(asset_type)
    rows: list[sqlite3.Row] = conn.execute(query, params).fetchall()
    if not rows:
        return None
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM assets WHERE rowid = ?", (_newest_version(rows)["rowid"],)
    ).fetchone()
    return row


def _newest_version(rows: list[sqlite3.Row]) -> sqlite3.Row:
    """The one of *rows*, of which there is at least one, that ``latest`` means."""
    integer_rows: list[tuple[int, sqlite3.Row]] = []
    for row in rows:
        try:
            integer_rows.append((int(row["version"]), row))
        except (TypeError, ValueError):
            continue
    if integer_rows:
        return max(integer_rows, key=lambda pair: pair[0])[1]
    semver_rows: list[tuple[tuple[Any, ...], str, sqlite3.Row]] = []
    for row in rows:
        key = _semver_key(str(row["version"]))
        if key is not None:
            semver_rows.append((key, str(row["created_at"]), row))
    if semver_rows:
        return max(semver_rows, key=lambda triple: (triple[0], triple[1]))[2]
    return max(rows, key=lambda r: str(r["created_at"]))


def _content_hash(row: sqlite3.Row) -> str | None:
    try:
        spec: Any = json.loads(row["spec_json"])
    except (TypeError, ValueError):
        return None
    value = spec.get("content_hash") if isinstance(spec, dict) else None
    return value if isinstance(value, str) else None


def _row_to_record(row: sqlite3.Row) -> dict[str, Any]:
    record = AssetLabelMove(
        schema_version="0.1.0",
        label=row["label"],
        asset_name=row["asset_name"],
        asset_type=row["asset_type"],
        target_version=row["target_version"],
        previous_version=row["previous_version"],
        content_hash=row["content_hash"],
        reason=row["reason"],
        moved_at=row["moved_at"],
        moved_by=row["moved_by"],
        move_id=row["move_id"],
    ).model_dump(mode="json")
    record["auto"] = False
    return record


def _latest_record(row: sqlite3.Row, asset_name: str) -> dict[str, Any]:
    """A projection record for the auto-maintained ``latest`` label."""
    return {
        "schema_version": "0.1.0",
        "label": RESERVED_LABEL_LATEST,
        "asset_name": asset_name,
        "asset_type": row["asset_type"],
        "target_version": row["version"],
        "previous_version": None,
        "content_hash": _content_hash(row),
        "reason": None,
        "moved_at": row["created_at"],
        "moved_by": "(auto)",
        "move_id": None,
        "auto": True,
        "target_status": row["status"],
    }


def _current_pointer_row(
    conn: sqlite3.Connection, asset_name: str, label: str
) -> sqlite3.Row | None:
    """Projection: the newest history row for ``(asset_name, label)``."""
    row: sqlite3.Row | None = conn.execute(
        "SELECT * FROM asset_label_history WHERE asset_name = ? AND label = ? "
        "ORDER BY moved_at DESC, rowid DESC LIMIT 1",
        (asset_name, label),
    ).fetchone()
    return row


def set_label(
    asset_name: str,
    label: str,
    target_version: str,
    *,
    asset_type: str | None = None,
    reason: str | None = None,
    moved_by: str | None = None,
    db_path: Path | None = None,
) -> tuple[dict[str, Any], bool]:
    """Point ``label`` at ``target_version``, appending an audit row.

    Returns ``(record, moved)``. A no-op set (the label already points at
    ``target_version``) is skipped by default (spec §Edge cases) and returns
    the current record with ``moved=False``. Fail-closed: a non-existent
    target version raises and writes no row; ``latest`` is never settable.
    A label may point at an archived version (:func:`version_status` tells).
    """
    validate_label_name(label)
    if label == RESERVED_LABEL_LATEST:
        raise ReservedLabelError(
            "'latest' is auto-maintained by the registry and cannot be set."
        )
    conn = _open(db_path)
    try:
        # ADR-0114: a protected label never moves via direct set. Lazy import
        # avoids a module cycle (protected_labels builds on this module).
        from novafabric.registry.protected_labels import (
            active_protection,
            ensure_protected_schema,
        )

        ensure_protected_schema(conn)  # DDL commits, so it runs before BEGIN
        # One writer from the first read to the insert, so ``previous_version``
        # is the pointer this move actually replaces. Closing without a commit
        # (refusal, no-op) rolls back.
        conn.execute("BEGIN IMMEDIATE")
        protection = active_protection(conn, asset_name, label)
        if protection is not None:
            propose = nova_command(
                "nova label propose-move", asset_name, label, options=[("--to", gap("version"))]
            )
            raise ProtectedLabelError(
                f"Label '{label}' on '{asset_name}' is protected (ADR-0114) — "
                "direct `nova label set` is refused. Propose the move with "
                f"`{propose}` and have a second principal approve it with "
                "`nova label approve-move`."
            )
        target = _asset_version_row(conn, asset_name, target_version, asset_type)
        if target is None:
            raise LabelTargetNotFoundError(
                f"Asset '{asset_name}' has no version '{target_version}' "
                "in the registry (no label row written)."
            )
        current = _current_pointer_row(conn, asset_name, label)
        if current is not None and current["target_version"] == target_version:
            return _row_to_record(current), False
        move = AssetLabelMove(
            schema_version="0.1.0",
            label=label,
            asset_name=asset_name,
            asset_type=target["asset_type"],
            target_version=target_version,
            previous_version=current["target_version"] if current else None,
            content_hash=_content_hash(target),
            reason=reason,
            moved_at=_now_not_before(current["moved_at"] if current else None),
            moved_by=moved_by or getpass.getuser(),
            move_id=new_ulid(),
        )
        conn.execute(
            """
            INSERT INTO asset_label_history
                (move_id, schema_version, label, asset_name, asset_type,
                 target_version, previous_version, content_hash, reason,
                 moved_at, moved_by)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                move.move_id,
                move.schema_version,
                move.label,
                move.asset_name,
                move.asset_type,
                move.target_version,
                move.previous_version,
                move.content_hash,
                move.reason,
                move.moved_at,
                move.moved_by,
            ),
        )
        conn.commit()
        record = move.model_dump(mode="json")
        record["auto"] = False
        return record, True
    finally:
        conn.close()


def _pointer_matches_type(
    conn: sqlite3.Connection, row: sqlite3.Row, asset_type: str | None
) -> bool:
    """Whether a label pointer targets a version of *asset_type* (``None``: any type).

    Labels are keyed by asset name, but a name is not unique across types
    (``UNIQUE(name, version)`` only), so ``production`` on ``triage`` may point at
    a ``prompt`` version while ``dataset:triage@production`` is what was asked
    for. The type recorded on the move decides; a row without one is checked
    against the registry, and a target that no longer exists there does not match.
    """
    if not asset_type:
        return True
    recorded = row["asset_type"]
    if recorded:
        return bool(recorded == asset_type)
    name, version = row["asset_name"], row["target_version"]
    return _asset_version_row(conn, name, version, asset_type, "status") is not None


def get_label(
    asset_name: str,
    label: str,
    *,
    asset_type: str | None = None,
    db_path: Path | None = None,
    conn: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Resolve ``label`` to its current target version + content hash.

    With *asset_type*, a label whose current target is a version of another type
    does not resolve (:class:`LabelNotFoundError`): the type in
    ``<type>:<name>@<label>`` is checked on the label path exactly as it is for an
    explicit version, instead of being ignored.

    ``target_status`` is the target's lifecycle status: a label, ``latest``
    included, may point at an ``archived`` version.
    """
    validate_label_name(label)
    with reading(conn, lambda: _open(db_path, read=True)) as conn:
        return _label_target(conn, asset_name, label, asset_type)


def _label_target(
    conn: sqlite3.Connection,
    asset_name: str,
    label: str,
    asset_type: str | None,
) -> dict[str, Any]:
    validate_label_name(label)
    if label == RESERVED_LABEL_LATEST:
        row = _latest_version_row(conn, asset_name, asset_type)
        if row is None:
            raise LabelNotFoundError(
                f"Asset '{asset_name}' has no registered versions, "
                "so 'latest' does not resolve."
            )
        return _latest_record(row, asset_name)
    current = _current_pointer_row(conn, asset_name, label)
    if current is None:
        raise LabelNotFoundError(
            f"Label '{label}' has never been set on asset '{asset_name}'."
        )
    if not _pointer_matches_type(conn, current, asset_type):
        raise LabelNotFoundError(
            f"Label '{label}' on '{asset_name}' points at version "
            f"'{current['target_version']}', which is a "
            f"{current['asset_type'] or 'different'} asset, not a "
            f"{asset_type} asset."
        )
    target = _asset_version_row(
        conn, asset_name, current["target_version"], asset_type, "status"
    )
    if target is None:
        # History is append-only, so a pointer outlives `nova unregister`.
        raise LabelNotFoundError(
            f"Label '{label}' on '{asset_name}' points at version "
            f"'{current['target_version']}', which is no longer registered."
        )
    return {**_row_to_record(current), "target_status": target["status"]}


def version_status(
    asset_name: str, version: str, *, db_path: Path | None = None
) -> str | None:
    """The lifecycle status of a registered version; ``None`` if not registered."""
    conn = _open(db_path, read=True)
    try:
        row = _asset_version_row(conn, asset_name, version)
        return str(row["status"]) if row is not None else None
    finally:
        conn.close()


def list_labels(
    asset_name: str,
    label: str | None = None,
    *,
    asset_type: str | None = None,
    db_path: Path | None = None,
    conn: sqlite3.Connection | None = None,
    limit: RowLimit | None = None,
) -> list[dict[str, Any]]:
    """All labels on an asset: auto ``latest`` first, then explicit labels.

    *label* gives that one only, and *limit* the first ones.

    With *asset_type*, explicit labels whose current target is a version of
    another type are left out, as ``latest`` already only counts that type.
    Each record says whether its target is still ``registered``: history is
    append-only, so a pointer outlives ``nova unregister``. ``target_status`` is
    the target's lifecycle status, ``None`` when it is not registered.
    """
    with reading(conn, lambda: _open(db_path, read=True)) as conn:
        records: list[dict[str, Any]] = []
        latest_row = (
            _latest_version_row(conn, asset_name, asset_type)
            if label in (None, RESERVED_LABEL_LATEST)
            else None
        )
        if latest_row is not None:
            records.append({**_latest_record(latest_row, asset_name), "registered": True})
        names = [
            r["label"]
            for r in conn.execute(
                "SELECT DISTINCT label FROM asset_label_history "
                "WHERE asset_name = ? AND label = COALESCE(?, label) ORDER BY label",
                (asset_name, label),
            ).fetchall()
        ]
        for name in names:
            newest = stored_rows(
                conn,
                "asset_label_history",
                "WHERE rowid = (SELECT rowid FROM asset_label_history WHERE asset_name = ? "
                "AND label = ? ORDER BY moved_at DESC, rowid DESC LIMIT 1)",
                (asset_name, name),
                limit,
                every_row=True,
            )
            row = next(newest, None)
            if row is None:
                break  # over the limit: DISTINCT guarantees at least one row
            if _pointer_matches_type(conn, row, asset_type):
                if limit is not None and len(records) >= limit.rows:
                    limit.cut = True
                    break
                target = _asset_version_row(
                    conn, asset_name, row["target_version"], asset_type, "status"
                )
                records.append(
                    {
                        **_row_to_record(row),
                        "registered": target is not None,
                        "target_status": target["status"] if target is not None else None,
                    }
                )
        return records


def label_history(
    asset_name: str,
    label: str | None = None,
    *,
    db_path: Path | None = None,
    conn: sqlite3.Connection | None = None,
    limit: RowLimit | None = None,
) -> list[dict[str, Any]]:
    """The append-only move log (newest first), optionally for one label.

    *limit* gives the newest ones.
    """
    with reading(conn, lambda: _open(db_path, read=True)) as conn:
        which = "WHERE asset_name = ?"
        params = [asset_name]
        if label is not None:
            validate_label_name(label)
            which += " AND label = ?"
            params.append(label)
        which += " ORDER BY moved_at DESC, rowid DESC"
        rows = stored_rows(conn, "asset_label_history", which, tuple(params), limit)
        return [_row_to_record(row) for row in rows]


def split_asset(asset: str) -> tuple[str | None, str]:
    """Split ``[<asset_type>:]<asset_name>`` into ``(asset_type, asset_name)``.

    Raises:
        ValueError: a ``:`` with nothing on one side of it.
    """
    if ":" not in asset:
        return None, asset
    asset_type, _, asset_name = asset.partition(":")
    if not asset_type or not asset_name:
        raise ValueError(f"Invalid asset {asset!r}: expected [<asset_type>:]<asset_name>")
    return asset_type, asset_name


def parse_asset_ref(ref: str) -> tuple[str, str, str]:
    """Split ``<asset_type>:<asset_name>@<selector>`` into its three parts."""
    head, sep, selector = ref.rpartition("@")
    if not sep or not selector:
        raise UnresolvableRefError(
            f"Invalid asset reference {ref!r}: expected "
            "<asset_type>:<asset_name>@<label-or-version>"
        )
    asset_type, sep, asset_name = head.partition(":")
    if not sep or not asset_type or not asset_name:
        raise UnresolvableRefError(
            f"Invalid asset reference {ref!r}: expected "
            "<asset_type>:<asset_name>@<label-or-version>"
        )
    return asset_type, asset_name, selector


def resolve_asset_ref(
    ref: str,
    *,
    db_path: Path | None = None,
) -> dict[str, Any]:
    """Resolve a reference and freeze it into a capsule-ready record.

    The returned dict is a validated
    :class:`~novafabric.spec.asset_labels.ResolvedAssetRef` (ADR-0113 D3):
    the concrete immutable ``resolved_version`` + ``resolved_content_hash``
    the reference named at resolution time. An explicit version that exists
    in the registry takes precedence over a label of the same spelling;
    otherwise the selector is resolved through the label layer
    (fail-closed when neither resolves).
    """
    conn = _open(db_path, read=True)
    try:
        return _resolve(conn, ref)
    finally:
        conn.close()


def resolve_asset_ref_read_only(
    ref: str,
    *,
    db_path: Path,
) -> tuple[dict[str, Any], str]:
    """:func:`resolve_asset_ref` plus the version's status, writing no file.

    For use inside a captured workload: no schema init or migration, and no
    ``-wal``/``-shm`` created beside the registry.

    Raises:
        UnresolvableRefError: *ref* does not resolve.
        OSError, sqlite3.Error: the registry cannot be read this way.
    """
    resolution, status, _ = resolve_asset_text_read_only(ref, db_path=db_path)
    return resolution, status


def resolve_asset_text_read_only(
    ref: str,
    *,
    db_path: Path,
) -> tuple[dict[str, Any], str, str | None]:
    """:func:`resolve_asset_ref_read_only` plus the version's text template.

    The third item is ``None`` for a version without one (not a text-form
    prompt). It is the content the resolved hash was recomputed from.
    """
    asset_type, asset_name, _ = parse_asset_ref(ref)
    reader = NoWriteReader(db_path)

    def query(conn: sqlite3.Connection) -> tuple[dict[str, Any], str, str | None]:
        conn.row_factory = sqlite3.Row
        resolution = _resolve(conn, ref)
        row = _asset_version_row(
            conn, asset_name, resolution["resolved_version"], asset_type
        )
        if row is None:
            raise UnresolvableRefError(f"Reference {ref!r} names a missing version.")
        template = json.loads(row["spec_json"]).get("template")
        text = template if isinstance(template, str) else None
        return resolution, str(row["status"]), text

    try:
        return reader.read(query)
    finally:
        reader.close()


def _require_content_match(row: sqlite3.Row, ref: str) -> None:
    """Recompute a managed prompt's ``content_hash`` before a capsule pins it."""
    # Lazy import: prompts pulls in the composition spec, which labels do not need.
    from novafabric.registry.prompts import (  # noqa: PLC0415
        PromptIntegrityError,
        require_content_hash,
    )

    spec: dict[str, Any] = json.loads(row["spec_json"])
    if "template" not in spec:
        return  # not an ADR-0112 prompt: there is no canonical body to hash
    try:
        require_content_hash(spec)
    except PromptIntegrityError as exc:
        raise UnresolvableRefError(f"Reference {ref!r} does not resolve: {exc}") from exc


def _resolve(conn: sqlite3.Connection, ref: str) -> dict[str, Any]:
    asset_type, asset_name, selector = parse_asset_ref(ref)
    resolved_at = _now()
    version_row = _asset_version_row(conn, asset_name, selector, asset_type)
    if version_row is not None:
        content_hash = _content_hash(version_row)
        if content_hash is None:
            raise UnresolvableRefError(
                f"Asset '{asset_name}@{selector}' has no content_hash; "
                "the capsule freeze requires a content-addressed asset."
            )
        _require_content_match(version_row, ref)
        return ResolvedAssetRef(
            schema_version="0.1.0",
            asset_type=asset_type,
            asset_name=asset_name,
            requested_ref=ref,
            resolved_via="explicit-version",
            resolved_label=None,
            resolved_version=selector,
            resolved_content_hash=content_hash,
            resolved_at=resolved_at,
        ).model_dump(mode="json")

    try:
        pointer = _label_target(conn, asset_name, selector, asset_type)
    except (LabelNotFoundError, ValueError) as exc:
        raise UnresolvableRefError(
            f"Reference {ref!r} does not resolve: '{selector}' is neither an "
            f"existing version nor a set label of '{asset_type}:{asset_name}' "
            f"({exc})"
        ) from exc
    if pointer["content_hash"] is None:
        raise UnresolvableRefError(
            f"Label '{selector}' on '{asset_name}' points at version "
            f"'{pointer['target_version']}' which has no content_hash; "
            "the capsule freeze requires a content-addressed asset."
        )
    target = _asset_version_row(conn, asset_name, pointer["target_version"], asset_type)
    assert target is not None  # _label_target refuses a missing target
    if _content_hash(target) != pointer["content_hash"]:
        raise UnresolvableRefError(
            f"Label '{selector}' on '{asset_name}' was moved to content "
            f"{pointer['content_hash']}, but version '{pointer['target_version']}' "
            f"now records {_content_hash(target)}."
        )
    _require_content_match(target, ref)
    return ResolvedAssetRef(
        schema_version="0.1.0",
        asset_type=asset_type,
        asset_name=asset_name,
        requested_ref=ref,
        resolved_via="label",
        resolved_label=selector,
        resolved_version=pointer["target_version"],
        resolved_content_hash=pointer["content_hash"],
        resolved_at=_now(),
        label_move_id=pointer["move_id"],
        label_moved_at=pointer["moved_at"],
    ).model_dump(mode="json")
