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
"""``nova jobs list|status|cancel`` — durable background jobs (ADR-0242 D6, experimental).

Reads ``$NOVAFABRIC_JOBS_DB`` or ``$NOVAFABRIC_HOME/jobs.db``, the store the
durable job service writes (today: ``nova server`` replay jobs). ``list`` and
``status`` are read-only: the file is opened with SQLite ``mode=ro`` and never
created. ``cancel`` is the one writer: it never creates the file either, checks
the job read-only first, and then makes the store's own guarded cancel. The
``/v0/jobs`` routes and ``job.*`` events (ADR-0242 D5) are planned, not
implemented.
"""

from __future__ import annotations

import json
import os
import sqlite3
import sys
from typing import Any, NoReturn, Optional

import typer
from rich.console import Console
from rich.table import Table

from novafabric._oneline import question_text
from novafabric.cli._markup import safe as escape
from novafabric.jobs.models import Job, JobState
from novafabric.jobs.readonly import MAX_LIST_LIMIT, JobsDbUnreadable, read_job, read_jobs
from novafabric.jobs.store import JobStore, JobStoreError, default_jobs_db_path

console = Console(emoji=False)
err_console = Console(emoji=False, stderr=True)

app = typer.Typer(
    help=(
        "Durable background jobs in $NOVAFABRIC_HOME/jobs.db (ADR-0242, experimental). "
        "list and status are read-only; cancel asks before it changes anything."
    ),
    no_args_is_help=True,
)


def _view(job: Job) -> dict[str, Any]:
    return job.model_dump(mode="json")


def _fail(message: str) -> NoReturn:
    err_console.print(f"[red]✗[/red] {escape(message)}", highlight=False, soft_wrap=True)
    raise typer.Exit(code=1)


@app.command("list")
def list_cmd(
    state: Optional[JobState] = typer.Option(  # noqa: UP007
        None, "--state", help="Only jobs in this state."
    ),
    kind: Optional[str] = typer.Option(  # noqa: UP007
        None, "--kind", help="Only jobs of this kind (for example `replay`)."
    ),
    tenant: Optional[str] = typer.Option(  # noqa: UP007
        None, "--tenant", help="Only jobs of this tenant id."
    ),
    limit: int = typer.Option(
        100, "--limit", min=1, max=MAX_LIST_LIMIT,
        help="Newest jobs to show. A list cut short says so.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON instead of a table."),
) -> None:
    """List durable background jobs, newest first (read-only, ADR-0242).

    Never creates or modifies the jobs database. Exit 0 with no database (says
    so), 1 when it exists but cannot be read — never an empty list in its place.

    \b
    Examples:
      nova jobs list
      nova jobs list --state failed --kind replay
      nova jobs list --json
    """
    db_path = default_jobs_db_path()
    if not os.path.lexists(db_path):
        if json_output:
            sys.stdout.write(json.dumps({
                "store": "absent", "path": str(db_path),
                "count": 0, "truncated": False, "jobs": [],
            }, indent=2) + "\n")
        else:
            console.print(
                f"No jobs database at {db_path}: no background job has run on this home.",
                markup=False, highlight=False, soft_wrap=True,
            )
        return
    try:
        jobs, truncated = read_jobs(
            db_path, state=state, kind=kind, tenant_id=tenant, limit=limit
        )
    except JobsDbUnreadable as exc:
        _fail(str(exc))

    if json_output:
        sys.stdout.write(json.dumps({
            "store": "present", "path": str(db_path),
            "count": len(jobs), "truncated": truncated,
            "jobs": [_view(j) for j in jobs],
        }, indent=2) + "\n")
        return
    if not jobs:
        console.print(
            f"No matching jobs in {db_path}.", markup=False, highlight=False, soft_wrap=True
        )
        return
    table = Table(title=f"Jobs — {escape(str(db_path))}")
    for column in ("job", "kind", "state", "attempt", "created", "finished", "error"):
        table.add_column(column)
    for j in jobs:
        table.add_row(
            escape(j.job_id),
            escape(j.kind),
            escape(j.state.value),
            f"{j.attempt}/{j.max_attempts}",
            escape(j.created_at),
            escape(j.finished_at or "—"),
            escape((j.error or "")[:80]),
        )
    console.print(table)
    if truncated:
        console.print(
            f"Showing the newest {len(jobs)}; more jobs match. Raise --limit to see them.",
            markup=False, highlight=False, soft_wrap=True,
        )


@app.command("status")
def status_cmd(
    job_id: str = typer.Argument(..., help="The job id (`nova jobs list` shows them)."),
    json_output: bool = typer.Option(False, "--json", help="Emit the job as JSON."),
) -> None:
    """Show one background job: state, attempts, lease, payload, result, error.

    Read-only. Exit 1 when the job, or the jobs database, does not exist, or the
    database cannot be read.

    \b
    Examples:
      nova jobs status 01HXAMPLEJOBID
      nova jobs status 01HXAMPLEJOBID --json
    """
    db_path = default_jobs_db_path()
    if not os.path.lexists(db_path):
        _fail(f"no jobs database at {db_path}, so no job {job_id}")
    try:
        job = read_job(db_path, job_id)
    except JobsDbUnreadable as exc:
        _fail(str(exc))
    if job is None:
        _fail(f"no job {job_id} in {db_path}")

    if json_output:
        sys.stdout.write(json.dumps(_view(job), indent=2) + "\n")
        return
    for key, value in _view(job).items():
        shown = json.dumps(value, sort_keys=True) if isinstance(value, (dict, list)) else value
        console.print(
            f"{key}: {'—' if shown is None else shown}",
            markup=False, highlight=False, soft_wrap=True,
        )


_CANCELLABLE = frozenset({JobState.QUEUED, JobState.RUNNING})


def _cancel_outcome(json_output: bool, outcome: str, job: Job, message: str, code: int) -> None:
    if json_output:
        sys.stdout.write(json.dumps({"outcome": outcome, "job": _view(job)}, indent=2) + "\n")
    elif code == 0:
        console.print(message, markup=False, highlight=False, soft_wrap=True)
    else:
        err_console.print(
            f"[red]✗[/red] {escape(message)}", highlight=False, soft_wrap=True
        )
    if code:
        raise typer.Exit(code=code)


@app.command("cancel")
def cancel_cmd(
    job_id: str = typer.Argument(..., help="The job id (`nova jobs list` shows them)."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Cancel without asking."),
    json_output: bool = typer.Option(False, "--json", help="Emit the outcome as JSON."),
) -> None:
    """Cancel a queued or running background job (ADR-0242).

    A queued job is never started. A running job is marked cancelled and its
    worker's late result is dropped, but the worker is not signalled: the work
    in progress may still finish its side effects. A finished job is refused.

    Asks first unless --yes. Exit 0 cancelled (or already cancelled); 1 when
    the job or the database does not exist, cannot be read, the job had
    already finished, or the answer was no. Never creates the database.

    \b
    Examples:
      nova jobs cancel 01HXAMPLEJOBID
      nova jobs cancel 01HXAMPLEJOBID --yes --json
    """
    db_path = default_jobs_db_path()
    if not os.path.lexists(db_path):
        _fail(f"no jobs database at {db_path}, so no job {job_id}")
    try:
        # Read-only first: an unreadable or foreign file is refused here, before
        # JobStore (which creates its schema on open) ever touches it.
        job = read_job(db_path, job_id)
    except JobsDbUnreadable as exc:
        _fail(str(exc))
    if job is None:
        _fail(f"no job {job_id} in {db_path}")

    if job.state is JobState.CANCELLED:
        _cancel_outcome(
            json_output, "already_cancelled", job,
            f"Job {job_id} was already cancelled; nothing changed.", 0,
        )
        return
    if job.state not in _CANCELLABLE:
        _cancel_outcome(
            json_output, "refused", job,
            f"job {job_id} already {job.state.value}; a finished job cannot be cancelled", 1,
        )
        return

    if not yes and not typer.confirm(
        f"Cancel {job.state.value} job {question_text(job_id)} ({question_text(job.kind)})?",
        default=False, err=True,
    ):
        _fail("not cancelled: the answer was no")

    try:
        after = JobStore(db_path).cancel(job_id)
    except (JobStoreError, sqlite3.Error, OSError) as exc:
        _fail(f"cannot cancel job {job_id}: {type(exc).__name__}: {exc}")

    if after.state is not JobState.CANCELLED:
        # The guarded UPDATE matched nothing: the job finished in between.
        _cancel_outcome(
            json_output, "refused", after,
            f"job {job_id} {after.state.value} before it could be cancelled; nothing changed", 1,
        )
        return
    note = (
        " Its worker was not signalled; its late result will be dropped."
        if job.state is JobState.RUNNING else " It will not start."
    )
    _cancel_outcome(json_output, "cancelled", after, f"Cancelled job {job_id}.{note}", 0)
