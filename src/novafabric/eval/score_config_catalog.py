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

"""Local score-configuration catalog (ADR-0117 D3) — SQLite-backed, local-first.

Stores :class:`~novafabric.eval.score_config.ScoreConfig` records in the registry's
own SQLite database (``registry.store.get_connection``), in a dedicated **additive**
``score_configs`` table — mirroring the eval-card registry's storage decision
(:mod:`novafabric.eval.registry`): no new storage backend, no change to the shared
``assets`` schema, no server, no internet.

The catalog is append-only in spirit (I1/C4): versions accumulate, none are mutated.
:func:`register_config` auto-bumps ``version`` per ``name`` and treats an identical
body as a no-op (C5). :func:`append_score_validated` is the opt-in D2 hook: it
resolves a config by the score's ``name`` and refuses the append on violation —
**no matching config means the score is appended unchanged** (free score, exactly
today's behavior).
"""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from novafabric.eval.score_config import (
    ScoreCategory,
    ScoreConfig,
    ScoreConfigError,
    ScoreRange,
    validate_score_against_config,
)
from novafabric.eval.scores import Score, ScoreValueType, append_score
from novafabric.registry.read_only import RowLimit, reading, stored_bytes, stored_rows
from novafabric.registry.store import get_connection, get_db_path, get_read_connection

__all__ = [
    "ScoreConfigImmutabilityError",
    "ScoreConfigNotFoundError",
    "append_score_validated",
    "config_record",
    "find_config_for_score",
    "get_config",
    "get_config_by_digest",
    "list_configs",
    "register_config",
    "register_config_record",
    "resolve_config_ref",
    "resolve_config_ref_readonly",
]


class ScoreConfigNotFoundError(ScoreConfigError):
    """Raised when a config cannot be resolved by name, ``name@version``, or digest."""


class ScoreConfigImmutabilityError(ScoreConfigError):
    """Raised when a write would redefine an existing ``(name, version)`` (I1/C4)."""


class ScoreConfigTooLargeError(ScoreConfigError):
    """Raised when a stored config is over the size the caller can take."""


def _ensure_table(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS score_configs (
            config_id       TEXT PRIMARY KEY,
            name            TEXT NOT NULL,
            version         INTEGER NOT NULL,
            value_type      TEXT NOT NULL,
            content_digest  TEXT NOT NULL UNIQUE,
            config_json     TEXT NOT NULL,
            created_at      TEXT NOT NULL,
            UNIQUE(name, version)
        );
        CREATE INDEX IF NOT EXISTS idx_score_configs_name ON score_configs(name);
        """
    )
    conn.commit()


def _row_to_config(row: sqlite3.Row) -> ScoreConfig:
    return ScoreConfig.model_validate_json(row["config_json"])


def _latest(conn: sqlite3.Connection, name: str) -> ScoreConfig | None:
    row = conn.execute(
        "SELECT config_json FROM score_configs WHERE name = ? "
        "ORDER BY version DESC LIMIT 1",
        (name,),
    ).fetchone()
    return None if row is None else _row_to_config(row)


def _insert(conn: sqlite3.Connection, config: ScoreConfig) -> None:
    conn.execute(
        """
        INSERT INTO score_configs
            (config_id, name, version, value_type, content_digest, config_json, created_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
        """,
        (
            config.config_id,
            config.name,
            config.version,
            config.value_type.value,
            config.content_digest,
            config.model_dump_json(exclude_none=True),
            config.created_at,
        ),
    )
    conn.commit()


def register_config(
    name: str,
    value_type: ScoreValueType,
    description: str,
    categories: list[ScoreCategory] | None = None,
    range_: ScoreRange | None = None,
    labels: list[str] | None = None,
    db_path: Path | None = None,
) -> ScoreConfig:
    """Register a score definition under *name*; return the stored record.

    Versioning per I1/C5: a first registration is ``version=1``; a changed definition
    body bumps to ``latest+1`` (never edits in place); an **identical** body is a
    no-op returning the already-stored record.
    """
    def _candidate(version: int) -> ScoreConfig:
        return ScoreConfig(
            name=name,
            value_type=value_type,
            description=description,
            categories=categories,
            range=range_,
            labels=labels,
            version=version,
        )

    conn = get_connection(db_path)
    try:
        _ensure_table(conn)
        # Take the write lock before reading: two writers that both read the same
        # latest version would insert the same (name, version).
        conn.execute("BEGIN IMMEDIATE")
        latest = _latest(conn, name)
        if latest is None:
            candidate = _candidate(version=1)
        else:
            if _candidate(version=latest.version).content_digest == latest.content_digest:
                return latest  # C5: identical body ⇒ no-op
            candidate = _candidate(version=latest.version + 1)
        _insert(conn, candidate)
        return candidate
    finally:
        conn.close()


def register_config_record(config: ScoreConfig, db_path: Path | None = None) -> ScoreConfig:
    """Register a fully-formed record at its own ``(name, version)`` (import path).

    Enforces I1: an existing ``(name, version)`` with a **different** body is refused
    (:class:`ScoreConfigImmutabilityError`); an identical body is a no-op returning
    the stored record.
    """
    conn = get_connection(db_path)
    try:
        _ensure_table(conn)
        conn.execute("BEGIN IMMEDIATE")  # read and insert as one writer, as above
        row = conn.execute(
            "SELECT config_json FROM score_configs WHERE name = ? AND version = ?",
            (config.name, config.version),
        ).fetchone()
        if row is not None:
            existing = _row_to_config(row)
            if existing.content_digest == config.content_digest:
                return existing  # identical body ⇒ no-op
            raise ScoreConfigImmutabilityError(
                f"score config {config.name}@{config.version} already exists with a "
                f"different body ({existing.content_digest}); a redefinition must bump "
                f"the version (I1)"
            )
        _insert(conn, config)
        return config
    finally:
        conn.close()


def _one_config(
    conn: sqlite3.Connection,
    which: str,
    values: tuple[object, ...],
    missing: str,
    most_bytes: int | None,
) -> ScoreConfig:
    """The config of the first row that *which* selects; *missing* names none of them."""
    found = conn.execute(f"SELECT rowid FROM score_configs {which} LIMIT 1", values).fetchone()
    if found is None:
        raise ScoreConfigNotFoundError(missing)
    if most_bytes is not None and stored_bytes(conn, "score_configs", found[0]) > most_bytes:
        raise ScoreConfigTooLargeError(f"the stored score config is over {most_bytes} bytes")
    row = conn.execute(
        "SELECT config_json FROM score_configs WHERE rowid = ?", (found[0],)
    ).fetchone()
    return _row_to_config(row)


def get_config(
    name: str,
    version: int | None = None,
    db_path: Path | None = None,
    *,
    conn: sqlite3.Connection | None = None,
    most_bytes: int | None = None,
) -> ScoreConfig:
    """Load a config by *name*; latest version when *version* is ``None``."""
    with reading(conn, lambda: _open_to_read(db_path)) as conn:
        if version is None:
            which = "WHERE name = ? ORDER BY version DESC"
            missing = f"no score config registered for {name!r}"
            return _one_config(conn, which, (name,), missing, most_bytes)
        missing = f"no score config registered for {name}@{version}"
        which = "WHERE name = ? AND version = ?"
        return _one_config(conn, which, (name, version), missing, most_bytes)


def get_config_by_digest(
    digest: str,
    db_path: Path | None = None,
    *,
    conn: sqlite3.Connection | None = None,
    most_bytes: int | None = None,
) -> ScoreConfig:
    """Load a config by its ``sha256:`` content digest (reproducibility-stable ref)."""
    with reading(conn, lambda: _open_to_read(db_path)) as conn:
        missing = f"no score config registered with digest {digest}"
        return _one_config(conn, "WHERE content_digest = ?", (digest,), missing, most_bytes)


def resolve_config_ref(
    ref: str,
    db_path: Path | None = None,
    *,
    conn: sqlite3.Connection | None = None,
    most_bytes: int | None = None,
) -> ScoreConfig:
    """Resolve ``name``, ``name@version``, or ``sha256:<hex>`` to one config.

    A bare ``name`` resolves to the latest version (spec §Reference / resolution).
    """
    if ref.startswith("sha256:"):
        return get_config_by_digest(ref, db_path=db_path, conn=conn, most_bytes=most_bytes)
    name, version = ref, None
    if "@" in ref:
        name, _, suffix = ref.rpartition("@")
        if not suffix.isdigit():
            raise ValueError(
                f"invalid config ref {ref!r}: version must be an integer (name@version)"
            )
        version = int(suffix)
    return get_config(name, version, db_path, conn=conn, most_bytes=most_bytes)


def _split_ref(ref: str) -> tuple[str, int | None]:
    """Split ``name`` / ``name@version`` into ``(name, version-or-None)``."""
    if "@" not in ref:
        return ref, None
    name, _, suffix = ref.rpartition("@")
    if not name or not suffix.isdigit():
        raise ValueError(
            f"invalid config ref {ref!r}: expected name, name@<int version>, or sha256:<hex>"
        )
    return name, int(suffix)


def resolve_config_ref_readonly(ref: str, db_path: Path | None = None) -> ScoreConfig:
    """Resolve *ref* like :func:`resolve_config_ref`, but **strictly read-only**.

    Opens the registry with SQLite's ``mode=ro`` URI, so resolution never creates
    the database file, the ``score_configs`` table, or a WAL — a missing registry
    or table is simply "not found" (ADR-0117 P4: pinning an aggregate must not
    mutate the catalog it pins against). A stored row whose body no longer matches
    its digest fails to parse (C5) and is reported as an error, never trusted.
    """
    path = (db_path or get_db_path()).resolve()
    if not path.is_file():
        raise ScoreConfigNotFoundError(
            f"no score config {ref!r}: registry database {path} does not exist"
        )
    by_digest = ref.startswith("sha256:")
    name, version = (ref, None) if by_digest else _split_ref(ref)
    try:
        conn = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
    except sqlite3.Error as exc:  # pragma: no cover - platform-specific open failure
        raise ScoreConfigError(f"cannot open registry {path} read-only: {exc}") from exc
    conn.row_factory = sqlite3.Row
    try:
        if by_digest:
            sql = "SELECT config_json FROM score_configs WHERE content_digest = ?"
            params: tuple[object, ...] = (ref,)
        elif version is None:
            sql = (
                "SELECT config_json FROM score_configs WHERE name = ? "
                "ORDER BY version DESC LIMIT 1"
            )
            params = (name,)
        else:
            sql = "SELECT config_json FROM score_configs WHERE name = ? AND version = ?"
            params = (name, version)
        try:
            row = conn.execute(sql, params).fetchone()
        except sqlite3.Error as exc:
            if "no such table" not in str(exc):
                raise ScoreConfigError(f"cannot read score configs from {path}: {exc}") from exc
            row = None
    finally:
        conn.close()
    if row is None:
        raise ScoreConfigNotFoundError(f"no score config registered for {ref!r}")
    try:
        return _row_to_config(row)
    except ValueError as exc:
        raise ScoreConfigError(
            f"stored score config for {ref!r} is corrupt or tampered: {exc}"
        ) from exc


def _open_to_read(db_path: Path | None) -> sqlite3.Connection:
    conn = get_read_connection(db_path)
    _ensure_table(conn)
    return conn


def config_record(config: ScoreConfig) -> dict[str, Any]:
    """*config* as a JSON record, without the fields it does not set."""
    record: dict[str, Any] = json.loads(config.model_dump_json(exclude_none=True))
    return record


def list_configs(
    all_versions: bool = False,
    db_path: Path | None = None,
    *,
    conn: sqlite3.Connection | None = None,
    limit: RowLimit | None = None,
) -> list[ScoreConfig]:
    """List configs — latest version per ``name`` by default; every version with
    ``all_versions=True``. Ordered by ``name`` then descending ``version``. *limit*
    gives the first ones."""
    with reading(conn, lambda: _open_to_read(db_path)) as conn:
        newest = (
            "WHERE version = (SELECT MAX(version) FROM score_configs AS other "
            "WHERE other.name = score_configs.name) "
        )
        which = f"{'' if all_versions else newest}ORDER BY name, version DESC"
        rows = stored_rows(conn, "score_configs", which, (), limit)
        return [_row_to_config(r) for r in rows]


def config_history(
    name: str,
    db_path: Path | None = None,
    *,
    conn: sqlite3.Connection | None = None,
    limit: RowLimit | None = None,
) -> list[dict[str, Any]]:
    """The record of every version of *name*, newest first. *limit* gives the first ones.

    Raises:
        ScoreConfigNotFoundError: there is none.
    """
    with reading(conn, lambda: _open_to_read(db_path)) as conn:
        which = "WHERE name = ? ORDER BY version DESC"
        rows = stored_rows(conn, "score_configs", which, (name,), limit)
        records = [config_record(_row_to_config(r)) for r in rows]
    if not records and not (limit is not None and limit.cut):
        raise ScoreConfigNotFoundError(f"no score config registered for {name!r}")
    return records


def find_config_for_score(name: str, db_path: Path | None = None) -> ScoreConfig | None:
    """Latest config governing metric *name*, or ``None`` (free score — D2 lookup)."""
    conn = get_read_connection(db_path)
    try:
        _ensure_table(conn)
        return _latest(conn, name)
    finally:
        conn.close()


def append_score_validated(
    path: str | Path, score: Score, db_path: Path | None = None
) -> ScoreConfig | None:
    """Append *score* after validating it against its governing config, if any (D2).

    Returns the config the score was validated against, so callers can pin its
    ``content_digest`` (D4) — or ``None`` when no config governs ``score.name``
    (the score is then appended unchanged, exactly today's behavior). On a
    :class:`~novafabric.eval.score_config.ScoreConfigViolation` nothing is appended.
    """
    config = find_config_for_score(score.name, db_path=db_path)
    if config is not None:
        validate_score_against_config(score, config)
    append_score(path, score)
    return config
