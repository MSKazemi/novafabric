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

"""Prompt-version registry operations (ADR-0112).

Extends the existing local SQLite registry (ADR-0001/0002) — **no schema
change**. A prompt version is stored as a generic row in the existing
``assets`` table (``name = prompt_id``, ``asset_type = 'prompt'``,
``version = str(int)``) whose ``spec_json`` holds the full
:class:`~novafabric.spec.prompt_asset.PromptAsset` record. The existing
``UNIQUE(name, version)`` constraint enforces the immutability key.

Invariants:

* **Append-only versions** — registering changed content writes
  ``version = max(existing) + 1``; existing rows are never mutated.
* **Idempotent register** — a canonical body whose ``content_hash`` already
  exists for the ``prompt_id`` returns the existing version, no new row.
* **Lifecycle status is row truth** — ``status`` may advance via the existing
  eval-gated ``nova promote`` (ADR-0003); the content fields stay frozen.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import sqlite3
import uuid
from collections.abc import Callable, Iterator
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from novafabric.capture.key_notice import Warn, credential_warning, log_warning
from novafabric.registry._version_text import version_identity
from novafabric.registry.read_only import reading, stored_bytes
from novafabric.registry.spec_diff import spec_field_diff
from novafabric.registry.store import (
    get_connection,
    get_read_connection,
    init_schema,
    record_status_change,
    spec_digest,
)
from novafabric.spec.prompt_asset import (
    CompositionRef,
    PromptAsset,
    PromptTemplate,
    _template_as_plain,
    compute_content_hash,
    validate_template,
)
from novafabric.spec.prompt_composition import has_composition_refs

# Bounded retry budget for the (rare) concurrent-register race on
# UNIQUE(name, version).
_REGISTER_RETRIES = 5

# Bounds on the search for the body a mismatched row was hashed from: at most this
# many bodies, and about this many bytes hashed in all, so it stays well under a
# second. A large row still gets the few bodies a genuine one needs.
_MAX_RESTORE_ATTEMPTS = 10_000
_MAX_RESTORE_BYTES = 8_000_000
_MIN_RESTORE_ATTEMPTS = 8
_NON_FINITE = (float("nan"), float("inf"), float("-inf"))


class PromptNotFoundError(Exception):
    """No prompt version matches the requested ``prompt_id[@version]``."""


class PromptTooLargeError(Exception):
    """A stored prompt version is over the size the caller can take."""


class PromptRegistrationError(Exception):
    """A new prompt version could not be written (retry budget exhausted)."""


class PromptIntegrityError(PromptNotFoundError):
    """A stored prompt version's content does not match its recorded hash.

    A subclass of :class:`PromptNotFoundError`: the version the hash names is not
    there, so every surface that refuses a missing version refuses this too.
    """


def _restore_keys(value: Any) -> Any:
    """Undo the string form ``spec_json`` gives integer and ``None`` mapping keys."""
    if isinstance(value, list):
        return [_restore_keys(item) for item in value]
    if not isinstance(value, dict):
        return value
    items = {key: _restore_keys(item) for key, item in value.items()}
    if list(items) == ["None"]:
        return {None: items["None"]}
    try:
        if items and all(str(int(key)) == key for key in items):
            return {int(key): item for key, item in items.items()}
    except ValueError:
        pass
    return items


def _null_paths(value: Any, path: tuple[Any, ...] = ()) -> Iterator[tuple[Any, ...]]:
    if value is None:
        yield path
    elif isinstance(value, (dict, list)):
        pairs = value.items() if isinstance(value, dict) else enumerate(value)
        for key, item in pairs:
            yield from _null_paths(item, (*path, key))


def _replaced(value: Any, path: tuple[Any, ...], new: float) -> Any:
    if not path:
        return new
    copy = value.copy()
    copy[path[0]] = _replaced(copy[path[0]], path[1:], new)
    return copy


def _all_replaced(value: Any, new: float) -> Any:
    """*value* with every ``null`` replaced, in one pass (one copy per container)."""
    if value is None:
        return new
    if isinstance(value, dict):
        return {key: _all_replaced(item, new) for key, item in value.items()}
    if isinstance(value, list):
        return [_all_replaced(item, new) for item in value]
    return value


def _configs_as_hashed(config: Any) -> Iterator[Any]:
    """The configs that could have been hashed and then stored as *config*.

    ``spec_json`` does not keep every hashed value: releases before 0.112.0
    accepted NaN and Infinity, which are stored as ``null``, and integer or
    ``None`` mapping keys (Python API) are stored as strings. The likeliest
    come first: nothing replaced, then every ``null`` as one same number, so
    that a large row, which gets only a few attempts, still finds them. After
    those, fewest replacements first.
    """
    # Values only: a top-level key is always a string (PromptAsset refuses others),
    # so restoring one would accept a lone key renamed "null" to "None".
    keyed = (
        {key: _restore_keys(item) for key, item in config.items()}
        if isinstance(config, dict)
        else config
    )
    variants = [config] if repr(keyed) == repr(config) else [config, keyed]
    nulls = [list(_null_paths(variant)) for variant in variants]
    yield from variants
    for number in _NON_FINITE:
        for variant, paths in zip(variants, nulls):
            if paths:
                yield _all_replaced(variant, number)
    for count in range(1, len(nulls[0]) + 1):
        for variant, paths in zip(variants, nulls):
            for chosen in itertools.combinations(paths, count):
                for numbers in itertools.product(_NON_FINITE, repeat=count):
                    candidate = variant
                    for path, number in zip(chosen, numbers):
                        candidate = _replaced(candidate, path, number)
                    yield candidate


def _was_registered_as(record: dict[str, Any]) -> bool:
    """Whether the recorded hash is that of this content before it was stored.

    Only a SHA-256 match counts, so an edited row still fails. The search is
    bounded by row size: a large row, or one with many nulls *and* several
    non-finite numbers, can exceed it.
    """
    try:
        template = _template_as_plain(record["template"])
        variables = sorted(record.get("variables") or [])
        configs = _configs_as_hashed(record.get("config") or {})
        limit = _MAX_RESTORE_ATTEMPTS
        tried = 0
        for config in configs:
            body = json.dumps(
                {"template": template, "variables": variables, "config": config},
                sort_keys=True, ensure_ascii=False, separators=(",", ":"),
            ).encode("utf-8")
            digest = hashlib.sha256(body).hexdigest()
            if record.get("content_hash") == f"sha256:{digest}":
                return True
            tried += 1
            limit = min(limit, max(_MIN_RESTORE_ATTEMPTS, _MAX_RESTORE_BYTES // len(body)))
            if tried >= limit:
                break
    except (KeyError, TypeError, ValueError, RecursionError):
        return False
    return False


def require_content_hash(record: dict[str, Any]) -> None:
    """Refuse a record whose ``content_hash`` is not the hash of its content.

    The hash is what a capsule pins, so it is recomputed before the content is
    handed out under it rather than trusted from the stored row.

    Raises:
        PromptIntegrityError: the content and the recorded hash differ, or the
            content cannot be hashed.
    """
    try:
        actual = compute_content_hash(
            record["template"], record.get("variables"), record.get("config")
        )
    except (KeyError, TypeError, ValueError, RecursionError) as exc:
        actual = f"not computable ({type(exc).__name__})"
    if actual != record.get("content_hash") and not _was_registered_as(record):
        raise PromptIntegrityError(
            f"Prompt '{record.get('prompt_id')}@{record.get('version')}' failed its "
            f"integrity check: the registry records {record.get('content_hash')} but "
            f"the stored content hashes to {actual}. The registry row was changed "
            "after it was registered."
        )


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _record_from_row(row: sqlite3.Row) -> dict[str, Any]:
    """Project a registry row into a PromptAsset record dict.

    Content fields come from the frozen ``spec_json``; the mutable lifecycle
    ``status`` comes from the row (promotion updates the row, never the
    frozen record).
    """
    try:
        record: dict[str, Any] = json.loads(row["spec_json"])
    except RecursionError:
        raise PromptIntegrityError(
            f"Prompt '{row['name']}@{row['version']}' failed its integrity check: the "
            "stored record is nested too deeply to read."
        ) from None
    if not isinstance(record, dict):
        raise PromptIntegrityError(
            f"Prompt '{row['name']}@{row['version']}' failed its integrity check: the "
            "stored record is not an object."
        )
    record["status"] = row["status"]
    return record


def _prompt_version_rows(
    conn: sqlite3.Connection, prompt_id: str
) -> list[tuple[int, sqlite3.Row]]:
    """All managed prompt-version rows for ``prompt_id``, version-ascending.

    Rows whose ``version`` is not a plain integer (e.g. a legacy SemVer
    ``prompt`` asset registered via ``nova register``) are not managed
    versions and are ignored.
    """
    rows = conn.execute(
        "SELECT * FROM assets WHERE name = ? AND asset_type = 'prompt'",
        (prompt_id,),
    ).fetchall()
    versioned: list[tuple[int, sqlite3.Row]] = []
    for row in rows:
        try:
            versioned.append((int(row["version"]), row))
        except (TypeError, ValueError):
            continue
    versioned.sort(key=lambda pair: pair[0])
    return versioned


def _next_prompt_version(
    conn: sqlite3.Connection,
    prompt_id: str,
    existing: list[tuple[int, sqlite3.Row]],
) -> int:
    """One past the highest version the registry has *ever* issued for ``prompt_id``.

    Counts the live rows **and** every ``asset_status_history`` row, so a version
    that was unregistered (its row deleted) is never handed to new content. Before
    review r6 this counted live rows only, and a retired production version number
    was reissued with different content. A number that another asset of this name
    spells differently (``1.0.0`` for ``1``) is skipped too.
    """
    issued = [version for version, _ in existing]
    taken = {
        version_identity(str(raw))
        for (raw,) in conn.execute(
            "SELECT version FROM assets WHERE name = ?", (prompt_id,)
        ).fetchall()
    }
    for (raw,) in conn.execute(
        "SELECT DISTINCT version FROM asset_status_history WHERE asset_name = ?",
        (prompt_id,),
    ).fetchall():
        taken.add(version_identity(str(raw)))
        try:
            issued.append(int(raw))
        except (TypeError, ValueError):
            continue  # a legacy SemVer prompt asset is not a managed version
    number = max(issued, default=0) + 1
    while version_identity(str(number)) in taken:
        number += 1
    return number


def register_prompt_version(
    prompt_id: str,
    template: PromptTemplate,
    variables: list[str] | None = None,
    config: dict[str, Any] | None = None,
    commit_message: str = "",
    db_path: Path | None = None,
    *,
    actor: str = "",
    warn: Warn = log_warning,
) -> tuple[dict[str, Any], bool]:
    """Register a new immutable prompt version (or return the existing one).

    Returns ``(record, created)`` where ``created`` is ``False`` when the
    canonical body already exists for this ``prompt_id`` (idempotent
    register — same content, same version; spec §Edge cases).

    A template carrying ``{{@prompt:...}}`` composition references
    (ADR-0115) is validated fail-closed **before** any row is written:
    unknown references, cycles, and over-depth trees raise a named
    ``CompositionError`` and the version never enters the registry. Each
    direct reference is snapshotted (version + content hash it resolved to
    now) into the frozen ``composition`` block.

    Version numbers are immutable (ADR-0312 Amendment 3, applied to prompts in
    review r6): the new number skips every version the status history ever
    recorded, a version that was in production is refused with
    :class:`~novafabric.registry.service.VersionReuseError`, and the insert writes
    a ``register`` history row bound to the new row id and spec digest, with
    *actor* as ``changed_by``, in the same transaction.

    The text is stored as written: the content hash covers it. When a new version
    looks like it holds a credential, *warn* gets a message naming the field.
    """
    from novafabric.registry.service import (  # noqa: PLC0415 — service is heavy
        REGISTRATION_STATUS,
        _require_unused_production_version,
    )

    template = validate_template(template)
    try:
        content_hash = compute_content_hash(template, variables, config)
    except RecursionError:
        raise ValueError("prompt config is nested too deeply to hash") from None
    conn = get_connection(db_path)
    init_schema(conn)
    def already_registered(
        rows: list[tuple[int, sqlite3.Row]],
    ) -> dict[str, Any] | None:
        records = (_record_from_row(row) for _, row in rows)
        found = next((r for r in records if r.get("content_hash") == content_hash), None)
        if found is not None:
            require_content_hash(found)
        return found

    try:
        if found := already_registered(_prompt_version_rows(conn, prompt_id)):
            return found, False

        composition: list[CompositionRef] = []
        if has_composition_refs(template):
            # Lazy import: registry.composition builds on this module.
            from novafabric.registry.composition import validate_composition

            # Before the lock: it reads through connections of its own.
            composition = validate_composition(template, db_path=db_path)

        # Lock, then look again: both this and the production-history check below
        # decide whether the insert may happen.
        conn.execute("BEGIN IMMEDIATE")
        existing = _prompt_version_rows(conn, prompt_id)
        if found := already_registered(existing):
            return found, False

        next_version = _next_prompt_version(conn, prompt_id, existing)
        for _ in range(_REGISTER_RETRIES):
            if not conn.in_transaction:  # a retry rolled the lock back
                conn.execute("BEGIN IMMEDIATE")
            _require_unused_production_version(conn, prompt_id, str(next_version))
            asset = PromptAsset(
                prompt_id=prompt_id,
                version=next_version,
                content_hash=content_hash,
                template=template,
                variables=sorted(variables or []),
                config=config or {},
                composition=composition,
                commit_message=commit_message,
                created_at=_now(),
                status=REGISTRATION_STATUS,
            )
            # A prompt with no references omits the block entirely (spec
            # §Data model) — the stored record is unchanged from ADR-0112.
            dump_exclude = None if composition else {"composition"}
            asset_id = str(uuid.uuid4())
            spec_json = asset.model_dump_json(exclude=dump_exclude)
            try:
                conn.execute(
                    """
                    INSERT INTO assets
                        (id, name, asset_type, version, status, spec_json,
                         git_commit_sha, created_at, forced_promotion)
                    VALUES (?, ?, 'prompt', ?, ?, ?, NULL, ?, 0)
                    """,
                    (
                        asset_id,
                        prompt_id,
                        str(asset.version),
                        asset.status.value,
                        spec_json,
                        asset.created_at,
                    ),
                )
            except sqlite3.IntegrityError:
                # Concurrent writer claimed this version — retry with the next.
                conn.rollback()
                next_version += 1
                continue
            record_status_change(
                conn,
                asset_name=prompt_id,
                version=str(asset.version),
                from_status=None,
                to_status=asset.status.value,
                changed_at=asset.created_at,
                changed_by=actor,
                via="register",
                asset_id=asset_id,
                spec_sha256=spec_digest(spec_json),
            )
            conn.commit()
            stored = asset.model_dump(mode="json", exclude=dump_exclude)
            if notice := credential_warning(
                stored, kept_in="the registry and every export of the prompt"
            ):
                warn(notice)
            return stored, True
        raise PromptRegistrationError(
            f"Could not register prompt '{prompt_id}' after "
            f"{_REGISTER_RETRIES} attempts (concurrent writers)."
        )
    finally:
        conn.close()


def _open_to_read(db_path: Path | None) -> sqlite3.Connection:
    conn = get_read_connection(db_path)
    init_schema(conn)
    return conn


def split_prompt_ref(ref: str, *, require_version: bool = False) -> tuple[str, int | None]:
    """Split ``<prompt_id>[@<version>]`` into ``(prompt_id, version)``.

    Raises:
        ValueError: the version is missing but required, or is not an integer.
    """
    if "@" not in ref:
        if require_version:
            raise ValueError(f"Invalid prompt ref {ref!r}: expected <prompt_id>@<version>")
        return ref, None
    prompt_id, _, raw_version = ref.rpartition("@")
    try:
        version = int(raw_version)
    except ValueError:
        raise ValueError(
            f"Invalid prompt version {raw_version!r}: expected an integer"
        ) from None
    return prompt_id, version


def _version_rowids(conn: sqlite3.Connection, prompt_id: str) -> list[tuple[int, int]]:
    """``(version, rowid)`` of each managed version, ascending, without its content.

    Raises:
        PromptNotFoundError: there is none.
    """
    found: list[tuple[int, int]] = []
    for rowid, version in conn.execute(
        "SELECT rowid, version FROM assets WHERE name = ? AND asset_type = 'prompt'",
        (prompt_id,),
    ):
        if (number := _managed_version(version)) is not None:
            found.append((number, rowid))
    if not found:
        raise PromptNotFoundError(f"Prompt '{prompt_id}' not found.")
    return sorted(found)


def _managed_version(version: Any) -> int | None:
    try:
        return int(version)
    except (TypeError, ValueError):
        return None  # not a managed version, as in _prompt_version_rows


#: What a summary takes from a stored record. Registration writes all of them.
_SUMMARY_FIELDS = ("version", "created_at", "content_hash")


def _complete(record: dict[str, Any], prompt_id: str, incomplete: Warn) -> bool:
    if all(field in record for field in _SUMMARY_FIELDS):
        return True
    incomplete(f"a record of prompt '{prompt_id}' is incomplete and is not listed")
    return False


def _read_version(conn: sqlite3.Connection, rowid: int) -> dict[str, Any] | None:
    """One version record; ``None`` when it was unregistered since it was listed."""
    row = conn.execute("SELECT * FROM assets WHERE rowid = ?", (rowid,)).fetchone()
    return None if row is None else _record_from_row(row)


def get_prompt_version(
    prompt_id: str,
    version: int | None = None,
    db_path: Path | None = None,
    *,
    conn: sqlite3.Connection | None = None,
    most_bytes: int | None = None,
) -> dict[str, Any]:
    """Fetch one prompt version record (latest when ``version`` is None).

    Raises:
        PromptTooLargeError: the stored record is over *most_bytes*. It is not read.
    """
    with reading(conn, lambda: _open_to_read(db_path)) as conn:
        for found, rowid in reversed(_version_rowids(conn, prompt_id)):
            if version is not None and found != version:
                continue
            if most_bytes is not None and stored_bytes(conn, "assets", rowid) > most_bytes:
                raise PromptTooLargeError(
                    f"Prompt '{prompt_id}@{found}' is over {most_bytes} bytes."
                )
            if (record := _read_version(conn, rowid)) is not None:
                require_content_hash(record)
                return record
        raise PromptNotFoundError(f"Prompt '{prompt_id}@{version}' not found.")


def list_prompt_versions(
    prompt_id: str,
    status: str | None = None,
    db_path: Path | None = None,
    *,
    conn: sqlite3.Connection | None = None,
) -> list[dict[str, Any]]:
    """All versions of one prompt, ascending; optional lifecycle filter."""
    with reading(conn, lambda: _open_to_read(db_path)) as conn:
        records = [
            record
            for _, rowid in _version_rowids(conn, prompt_id)
            if (record := _read_version(conn, rowid)) is not None
        ]
        if status:
            records = [r for r in records if r["status"] == status]
        return records


def first_prompt_versions(
    prompt_id: str, conn: sqlite3.Connection, *, most: int, most_bytes: int
) -> tuple[list[dict[str, Any]], bool]:
    """The first versions of one prompt, ascending, and whether there are more.

    At most *most* of them, and *most_bytes* of stored records together. No other
    record is read.
    """
    rowids = _version_rowids(conn, prompt_id)
    records: list[dict[str, Any]] = []
    for _, rowid in rowids[:most]:
        most_bytes -= stored_bytes(conn, "assets", rowid)
        if most_bytes < 0:
            break
        if (record := _read_version(conn, rowid)) is not None:
            records.append(record)
    return records, len(records) < len(rowids)


def prompt_body(record: dict[str, Any]) -> dict[str, Any]:
    """The content of a version record that a diff compares."""
    return {key: record[key] for key in ("template", "variables", "config")}


def prompt_diff_record(
    ref_a: str, ref_b: str, record_a: dict[str, Any], record_b: dict[str, Any]
) -> dict[str, Any]:
    """The field-level difference between two version records."""
    added, removed, changed = spec_field_diff(
        prompt_body(record_a), prompt_body(record_b), expand_lists=True
    )
    return {
        "ref_a": ref_a,
        "ref_b": ref_b,
        "identical": not (added or removed or changed),
        "added": added,
        "removed": removed,
        "changed": changed,
    }


def iter_prompt_summaries(
    conn: sqlite3.Connection,
    status: str | None = None,
    *,
    most_bytes: int | None = None,
    check: Callable[[], None] | None = None,
    incomplete: Warn = log_warning,
) -> Iterator[dict[str, Any] | None]:
    """One summary per managed prompt, by name: latest version, status, version count.

    Only the latest record of a prompt is read. ``None`` stands for a prompt whose
    latest record is over *most_bytes*, which is not read. *incomplete* is told of a
    prompt whose latest record lacks a field of the summary; it is left out. *check*
    is called for each prompt, listed or not, and may raise to stop.
    """
    # One query for all of them: one per name makes the planner read every prompt row
    # for every name.
    rows = conn.execute(
        "SELECT name, version, rowid, status FROM assets WHERE asset_type = 'prompt' "
        "ORDER BY name"
    )
    for name, group in itertools.groupby(rows, key=lambda row: row[0]):
        if check is not None:
            check()
        versions = [
            (number, rowid, state)
            for _, version, rowid, state in group
            if (number := _managed_version(version)) is not None
        ]
        if not versions:  # only legacy non-integer-version prompt rows
            continue
        _, rowid, state = max(versions, key=lambda item: item[:2])
        if status and state != status:
            continue
        if most_bytes is not None and stored_bytes(conn, "assets", rowid) > most_bytes:
            yield None
            continue
        latest = _read_version(conn, rowid)
        if latest is None or not _complete(latest, name, incomplete):
            continue
        yield {
            "prompt_id": name,
            "latest_version": latest["version"],
            "status": latest["status"],
            "content_hash": latest["content_hash"],
            "versions": len(versions),
            "created_at": latest["created_at"],
        }


def iter_prompt_version_summaries(
    conn: sqlite3.Connection,
    prompt_id: str,
    status: str | None = None,
    *,
    most_bytes: int | None = None,
    check: Callable[[], None] | None = None,
    incomplete: Warn = log_warning,
) -> Iterator[dict[str, Any] | None]:
    """The versions of one prompt, ascending, without their text.

    ``None`` stands for a version whose record is over *most_bytes*, which is not read.
    *incomplete* and *check* are as in :func:`iter_prompt_summaries`, per version.

    Raises:
        PromptNotFoundError: the prompt has no version.
    """
    for _, rowid in _version_rowids(conn, prompt_id):
        if check is not None:
            check()
        if most_bytes is not None and stored_bytes(conn, "assets", rowid) > most_bytes:
            yield None
            continue
        record = _read_version(conn, rowid)
        if record is None or (status and record["status"] != status):
            continue
        if not _complete(record, prompt_id, incomplete):
            continue
        yield {
            "prompt_id": prompt_id,
            "version": record["version"],
            "status": record["status"],
            "created_at": record["created_at"],
            "content_hash": record["content_hash"],
        }


def prompt_version_summaries(
    prompt_id: str, status: str | None = None, db_path: Path | None = None
) -> list[dict[str, Any]]:
    """What ``nova prompt list <prompt_id> --json`` prints.

    Raises:
        PromptNotFoundError: the prompt has no version.
    """
    with closing(_open_to_read(db_path)) as conn:
        found = iter_prompt_version_summaries(conn, prompt_id, status)
        return [v for v in found if v is not None]


def list_prompts(
    status: str | None = None,
    db_path: Path | None = None,
) -> list[dict[str, Any]]:
    """One summary per managed prompt: latest version, status, version count."""
    with closing(_open_to_read(db_path)) as conn:
        return [s for s in iter_prompt_summaries(conn, status) if s is not None]


def frozen_ref(record: dict[str, Any]) -> str:
    """The replay-verifiable reference for a record dict (ADR-0112 D2)."""
    return (
        f"prompt:{record['prompt_id']}@{record['version']}"
        f"+{record['content_hash']}"
    )
