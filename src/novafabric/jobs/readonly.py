"""Read-only access to ``jobs.db`` for ``nova jobs`` (ADR-0242 D6, experimental).

:class:`novafabric.jobs.store.JobStore` creates the file and its schema on
construction and runs every read inside a write-capable connection. A listing
must not do either: on a home that never ran a background job it would leave an
empty ``jobs.db`` behind, which then reads as "no jobs ever" to the next tool.
These readers open the file with SQLite ``mode=ro`` and never create it.

An existing file that cannot be read raises :class:`JobsDbUnreadable`; it is
never answered with an empty list.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from novafabric.jobs.models import Job, JobState
from novafabric.jobs.store import JobStoreError, _row_to_job
from novafabric.registry.read_only import RowLimit, stored_rows

__all__ = [
    "MAX_LIST_LIMIT",
    "JobsDbUnreadable",
    "job_record",
    "jobs_record",
    "read_job",
    "read_jobs",
]

#: The cap :meth:`JobStore.list_jobs` applies too.
MAX_LIST_LIMIT = 1000


class JobsDbUnreadable(JobStoreError):
    """``jobs.db`` exists but is not a readable job store."""


def _connect_ro(db_path: Path) -> sqlite3.Connection:
    try:
        conn = sqlite3.connect(db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    except (OSError, ValueError, sqlite3.Error) as exc:
        raise JobsDbUnreadable(
            f"cannot open {db_path} read-only: {type(exc).__name__}: {exc}"
        ) from None
    conn.row_factory = sqlite3.Row
    return conn


def job_record(job: Job) -> dict[str, Any]:
    """One job as ``--json`` writes it."""
    return job.model_dump(mode="json")


def jobs_record(
    db_path: Path, jobs: list[Job], *, truncated: bool = False, present: bool = True
) -> dict[str, Any]:
    """What ``nova jobs list --json`` prints; *present* is whether the database is there."""
    return {
        "store": "present" if present else "absent",
        "path": str(db_path),
        "count": len(jobs),
        "truncated": truncated,
        "jobs": [job_record(j) for j in jobs],
    }


def _rows(
    db_path: Path,
    which: str,
    params: tuple[object, ...],
    conn: sqlite3.Connection | None = None,
    limit: RowLimit | None = None,
) -> list[Job]:
    own = conn is None
    conn = _connect_ro(db_path) if conn is None else conn
    try:
        return [_row_to_job(row) for row in stored_rows(conn, "jobs", which, params, limit)]
    except sqlite3.Error as exc:
        raise JobsDbUnreadable(
            f"cannot read the jobs in {db_path}: {type(exc).__name__}: {exc}"
        ) from None
    except (ValueError, IndexError) as exc:
        # A payload/result that is not JSON, an unknown state, a missing column
        # (sqlite3.Row raises IndexError) or a row the Job model refuses.
        raise JobsDbUnreadable(
            f"cannot read the jobs in {db_path}: a row does not parse ({type(exc).__name__})"
        ) from None
    finally:
        if own:
            conn.close()


def read_jobs(
    db_path: Path,
    *,
    state: JobState | None = None,
    kind: str | None = None,
    tenant_id: str | None = None,
    limit: int = 100,
    conn: sqlite3.Connection | None = None,
    row_limit: RowLimit | None = None,
) -> tuple[list[Job], bool]:
    """Jobs newest first, and whether more matched than *limit*.

    *conn* is read in place of *db_path*, which then only names it in an error. *row_limit*
    replaces *limit* and also bounds the bytes that are read.

    Raises:
        ValueError: *limit* is outside ``1..MAX_LIST_LIMIT``.
        JobsDbUnreadable: the file cannot be opened or read as a job store
            (including a file that does not exist: the caller checks first).
    """
    if not 1 <= limit <= MAX_LIST_LIMIT:
        raise ValueError(f"limit must be between 1 and {MAX_LIST_LIMIT}, got {limit}")
    clauses: list[str] = []
    params: list[object] = []
    for column, value in (("state", state.value if state else None),
                          ("kind", kind), ("tenant_id", tenant_id)):
        if value is not None:
            clauses.append(f"{column} = ?")
            params.append(value)
    where = f"WHERE {' AND '.join(clauses)} " if clauses else ""
    newest = "ORDER BY created_at DESC, job_id DESC"
    if row_limit is not None:
        jobs = _rows(db_path, f"{where}{newest}", tuple(params), conn, row_limit)
        return jobs, row_limit.cut
    jobs = _rows(
        db_path,
        f"{where}{newest} LIMIT ?",
        (*params, limit + 1),  # one extra row says whether the list is complete
        conn,
    )
    return jobs[:limit], len(jobs) > limit


def read_job(
    db_path: Path,
    job_id: str,
    *,
    conn: sqlite3.Connection | None = None,
    row_limit: RowLimit | None = None,
) -> Job | None:
    """One job by id, or ``None`` when the store has no such job.

    With *row_limit*, a row over its size is not loaded: the answer is ``None`` and
    ``row_limit.cut`` is set.

    Raises:
        JobsDbUnreadable: as for :func:`read_jobs`.
    """
    found = _rows(db_path, "WHERE job_id = ?", (job_id,), conn, row_limit)
    return found[0] if found else None
