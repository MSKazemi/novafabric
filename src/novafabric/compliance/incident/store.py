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
"""SQLite store for Incident records (ADR-0088).

Mirrors the self-contained storage pattern of the registry /
:class:`~novafabric.compliance.tool_permission.index.PermissionEventIndex`:
parameterised queries only, schema created on open, lives under
``NOVAFABRIC_HOME``.
"""

from __future__ import annotations

import os
import sqlite3
from datetime import datetime
from pathlib import Path
from typing import Any

from novafabric._paths import nova_home
from novafabric._sqlite_util import (
    connect_sqlite,
    database_is_absent,
    refuse_database_in_sealed_capsule,
)
from novafabric.compliance.incident.models import (
    Incident,
    IncidentNotFoundError,
    IncidentStaleError,
    IncidentStatus,
)

_DDL = """
CREATE TABLE IF NOT EXISTS incidents (
    id          TEXT PRIMARY KEY,
    title       TEXT NOT NULL,
    status      TEXT NOT NULL,
    severity    TEXT NOT NULL,
    occurred_at TEXT NOT NULL,
    aware_at    TEXT,
    raw_json    TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_incidents_status ON incidents (status);
"""


def incidents_db_path() -> Path:
    """Incident store path: ``$NOVAFABRIC_HOME/incidents.db``.

    Override with ``NOVAFABRIC_INCIDENTS_DB_PATH``.
    """
    env = os.environ.get("NOVAFABRIC_INCIDENTS_DB_PATH")
    return Path(env) if env else nova_home() / "incidents.db"


class IncidentStore:
    """Self-contained SQLite persistence for :class:`Incident` records."""

    def __init__(self, db_path: Path | None = None, *, read: bool = False) -> None:
        self._db_path = db_path if db_path is not None else incidents_db_path()
        self._absent_reads_empty = read
        self._conn: sqlite3.Connection | None = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def open(self) -> None:
        """Open the database and create the schema if needed.

        With ``read=True`` a database that does not exist reads as an empty one and is
        not created.
        """
        refuse_database_in_sealed_capsule(self._db_path)
        target = str(self._db_path)
        if self._absent_reads_empty and database_is_absent(self._db_path):
            target = ":memory:"
        else:
            self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = connect_sqlite(target, check_same_thread=False)
        self._conn.executescript(_DDL)
        self._conn.commit()

    def close(self) -> None:
        if self._conn is not None:
            self._conn.close()
            self._conn = None

    def __enter__(self) -> "IncidentStore":
        self.open()
        return self

    def __exit__(self, *_: Any) -> None:
        self.close()

    def _require_conn(self) -> sqlite3.Connection:
        if self._conn is None:
            raise RuntimeError("IncidentStore is not open; call open() first")
        return self._conn

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------

    def create(self, incident: Incident) -> Incident:
        """Persist a new incident; duplicate id raises ``ValueError``."""
        conn = self._require_conn()
        try:
            conn.execute(
                """
                INSERT INTO incidents
                    (id, title, status, severity, occurred_at, aware_at, raw_json)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                _row_of(incident),
            )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"incident id already exists: {incident.id}") from exc
        conn.commit()
        return incident

    def save(self, incident: Incident) -> Incident:
        """Update an existing incident (used after lifecycle transitions)."""
        conn = self._require_conn()
        cur = conn.execute(
            """
            UPDATE incidents
            SET title = ?, status = ?, severity = ?, occurred_at = ?,
                aware_at = ?, raw_json = ?
            WHERE id = ?
            """,
            (*_row_of(incident)[1:], incident.id),
        )
        if cur.rowcount == 0:
            raise IncidentNotFoundError(incident.id)
        conn.commit()
        return incident

    def transition(
        self,
        incident_id: str,
        new_status: IncidentStatus,
        at: datetime | None = None,
        *,
        expected: IncidentStatus | None = None,
        actor: str | None = None,
    ) -> Incident:
        """Apply a forward-only lifecycle transition and persist it.

        The write happens only if the stored record is still the one read here, and, when
        *expected* is given, only if its status is the one the caller saw. Otherwise
        :class:`IncidentStaleError` is raised and nothing is written.
        """
        current, read = self._read(incident_id)
        if expected is not None and current.status is not expected:
            raise IncidentStaleError(
                f"incident {incident_id} is {current.status.value}, not {expected.value}: "
                "read it again"
            )
        return self._replace(current.transitioned(new_status, at=at, actor=actor), read)

    def attach_attestation(
        self,
        incident_id: str,
        ref: str,
        at: datetime | None = None,
        *,
        actor: str | None = None,
    ) -> Incident:
        """Attach a ReperformanceAttestation reference (audited event)."""
        current, read = self._read(incident_id)
        return self._replace(current.with_attestation(ref, at=at, actor=actor), read)

    def _replace(self, updated: Incident, read: str) -> Incident:
        """Write *updated* only over the record it was derived from."""
        conn = self._require_conn()
        cur = conn.execute(
            """
            UPDATE incidents
            SET title = ?, status = ?, severity = ?, occurred_at = ?,
                aware_at = ?, raw_json = ?
            WHERE id = ? AND raw_json = ?
            """,
            (*_row_of(updated)[1:], updated.id, read),
        )
        if cur.rowcount == 0:
            conn.rollback()
            raise IncidentStaleError(
                f"incident {updated.id} was changed by someone else: read it again"
            )
        conn.commit()
        return updated

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    def get(self, incident_id: str) -> Incident:
        """Return the incident or raise :class:`IncidentNotFoundError`."""
        return self._read(incident_id)[0]

    def _read(self, incident_id: str) -> tuple[Incident, str]:
        """The incident and the stored text it was read from."""
        row = self._require_conn().execute(
            "SELECT raw_json FROM incidents WHERE id = ?", (incident_id,)
        ).fetchone()
        if row is None:
            raise IncidentNotFoundError(incident_id)
        return Incident.model_validate_json(row[0]), str(row[0])

    def list_all(self) -> list[Incident]:
        """All incidents, newest occurrence first."""
        rows = self._require_conn().execute(
            "SELECT raw_json FROM incidents ORDER BY occurred_at DESC"
        ).fetchall()
        return [Incident.model_validate_json(r[0]) for r in rows]

    def count(self) -> int:
        """Total number of incidents (cheap COUNT, no JSON parsing)."""
        row = self._require_conn().execute("SELECT COUNT(*) FROM incidents").fetchone()
        return int(row[0]) if row else 0

    def list_recent(self, limit: int) -> list[Incident]:
        """The *limit* newest incidents — bounds both the SQL fetch and the
        per-row JSON parsing so a large table cannot produce an unbounded read.
        """
        rows = self._require_conn().execute(
            "SELECT raw_json FROM incidents ORDER BY occurred_at DESC LIMIT ?",
            (max(0, limit),),
        ).fetchall()
        return [Incident.model_validate_json(r[0]) for r in rows]


def _row_of(incident: Incident) -> tuple[Any, ...]:
    return (
        incident.id,
        incident.title,
        incident.status.value,
        incident.severity.value,
        incident.occurred_at.isoformat(),
        incident.aware_at.isoformat() if incident.aware_at else None,
        incident.model_dump_json(),
    )
