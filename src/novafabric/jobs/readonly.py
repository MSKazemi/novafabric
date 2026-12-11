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

from novafabric.jobs.models import Job, JobState
from novafabric.jobs.store import JobStoreError, _row_to_job

__all__ = ["MAX_LIST_LIMIT", "JobsDbUnreadable", "read_job", "read_jobs"]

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


def _rows(db_path: Path, sql: str, params: tuple[object, ...]) -> list[Job]:
    conn = _connect_ro(db_path)
    try:
        return [_row_to_job(row) for row in conn.execute(sql, params).fetchall()]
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
        conn.close()


def read_jobs(
    db_path: Path,
    *,
    state: JobState | None = None,
    kind: str | None = None,
    tenant_id: str | None = None,
    limit: int = 100,
) -> tuple[list[Job], bool]:
    """Jobs newest first, and whether more matched than *limit*.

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
    where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
    jobs = _rows(
        db_path,
        f"SELECT * FROM jobs{where} ORDER BY created_at DESC, job_id DESC LIMIT ?",  # noqa: S608
        (*params, limit + 1),  # one extra row says whether the list is complete
    )
    return jobs[:limit], len(jobs) > limit


def read_job(db_path: Path, job_id: str) -> Job | None:
    """One job by id, or ``None`` when the store has no such job.

    Raises:
        JobsDbUnreadable: as for :func:`read_jobs`.
    """
    found = _rows(db_path, "SELECT * FROM jobs WHERE job_id = ?", (job_id,))
    return found[0] if found else None
