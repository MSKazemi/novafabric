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
"""``nova pii erasure-queue list`` — the persisted erasure queue (ADR-0210 P2, experimental).

The CLI mirror of ``GET /api/compliance/erasure/status``: it lists the rows of
``$NOVAFABRIC_HOME/erasure.db``, which the dashboard's erasure flow
(``POST /api/compliance/erasure/request``) writes. ``nova pii erase`` does not use
the queue, so its erasures are not listed here; its receipt is what it printed.

Read-only by construction: the database is opened with SQLite ``mode=ro`` and is
never created. Subjects appear as a SHA-256 prefix only (ADR-0210 D1), and the
JSON output leaves out the receipt body, which carries the plaintext subject;
``receipt_sha256`` is kept so a receipt held elsewhere can be checked against it.
"""

from __future__ import annotations

import json
import os
import sys
from enum import Enum
from pathlib import Path
from typing import Any, Optional

import typer
from rich.console import Console
from rich.table import Table

from novafabric.cli._markup import safe as escape
from novafabric.pii import erasure_queue as eq

console = Console(emoji=False)
err_console = Console(emoji=False, stderr=True)

app = typer.Typer(
    help=(
        "The persisted GDPR erasure queue written by the dashboard's erasure flow "
        "(ADR-0210, experimental). Read-only."
    ),
    no_args_is_help=True,
)


class QueueState(str, Enum):
    """The states a queue row can be in (``pii.erasure_queue``)."""

    PENDING = eq.STATE_PENDING
    COMPLETED = eq.STATE_COMPLETED
    DEFERRED = eq.STATE_DEFERRED
    FAILED = eq.STATE_FAILED
    HELD = eq.STATE_HELD


def _row(record: eq.ErasureRequestRecord | eq.UnreadableErasureRequest) -> dict[str, Any]:
    """The API's hash-only row view without the receipt body (plaintext subject)."""
    view = record.api_view()
    view.pop("receipt", None)
    if eq.key_text_may_remain(record):
        view["key_text_may_remain"] = True
    if copies := eq.key_copies_may_remain(record):
        view["key_copies_may_remain"] = copies
    return view


@app.command("list")
def list_cmd(
    subject: Optional[str] = typer.Option(  # noqa: UP007
        None,
        "--subject",
        help=(
            "Only requests for this exact subject id. Matched in the database and "
            "never printed: rows show the subject's SHA-256 prefix."
        ),
    ),
    state: Optional[QueueState] = typer.Option(  # noqa: UP007
        None, "--state", help="Only requests in this state."
    ),
    limit: int = typer.Option(
        200,
        "--limit",
        min=1,
        max=eq.MAX_LIST_LIMIT,
        help="Newest requests to show. A list cut short says so.",
    ),
    json_output: bool = typer.Option(False, "--json", help="Emit JSON instead of a table."),
) -> None:
    """List persisted GDPR erasure requests, newest first (read-only, ADR-0210).

    Reads $NOVAFABRIC_HOME/erasure.db, which the dashboard's erasure flow writes;
    `nova pii erase` does not use the queue. Never creates or modifies the
    database. Exit 0 with no queue (says so), 1 when the database exists but
    cannot be read — never an empty list in its place. A request that cannot be
    read is listed as UNKNOWN whatever the filter, and the exit code is 1.

    \b
    Examples:
      nova pii erasure-queue list
      nova pii erasure-queue list --state FAILED
      nova pii erasure-queue list --subject "user@example.com" --json
    """
    db_path = eq.erasure_db_path()
    if not os.path.lexists(db_path):
        if json_output:
            sys.stdout.write(json.dumps({
                "queue": "absent", "path": str(db_path),
                "count": 0, "truncated": False, "unreadable": 0, "requests": [],
            }, indent=2) + "\n")
        else:
            console.print(
                f"No erasure queue at {db_path}: no request has been queued through "
                "the dashboard's erasure flow on this home.",
                markup=False, highlight=False, soft_wrap=True,
            )
        return

    try:
        records, truncated, unreadable = eq.read_erasure_requests(
            db_path,
            subject_id=subject,
            state=state.value if state is not None else None,
            limit=limit,
        )
    except eq.ErasureQueueUnreadable as exc:
        err_console.print(f"[red]✗[/red] {escape(str(exc))}", highlight=False, soft_wrap=True)
        raise typer.Exit(code=1) from exc

    left: list[str] = []
    if any(r.state == eq.STATE_COMPLETED for r in records):
        from novafabric.retention.derived import not_erased  # noqa: PLC0415

        left = not_erased()
    _print(db_path, records, truncated, unreadable, left, json_output=json_output)
    if unreadable:
        err_console.print(
            f"[red]✗[/red] {escape(unreadable)} erasure request(s) in {escape(str(db_path))} "
            "cannot be read, and may be in any state, COMPLETED too "
            f"(see {escape(eq.DAMAGED_REQUEST_DOC)})",
            highlight=False, soft_wrap=True,
        )
        raise typer.Exit(code=1)


def _print(
    db_path: Path,
    records: list[eq.ErasureRequestRecord | eq.UnreadableErasureRequest],
    truncated: bool,
    unreadable: int,
    left: list[str],
    *,
    json_output: bool,
) -> None:
    if json_output:
        sys.stdout.write(json.dumps({
            "queue": "present", "path": str(db_path),
            "count": len(records), "truncated": truncated,
            "unreadable": unreadable,
            "requests": [_row(r) for r in records],
            **({"not_erased": left} if left else {}),
        }, indent=2) + "\n")
        return

    if not records:
        console.print(
            f"No matching erasure requests in {db_path}.",
            markup=False, highlight=False, soft_wrap=True,
        )
        return
    table = Table(title=f"Erasure queue — {escape(str(db_path))}")
    for column in ("request", "state", "requested", "executed", "subject", "error"):
        table.add_column(column)
    for r in records:
        view = r.api_view()
        digest = view["subject_sha256"]
        table.add_row(
            escape(view["request_id"] or "—"),
            escape(view["state"]),
            escape(view["requested_at"] or "—"),
            escape(view["executed_at"] or "—"),
            escape("sha256:" + digest[:12] if digest else "—"),
            escape(view["error_class"] or ""),
        )
    console.print(table)
    text_left = sum(eq.key_text_may_remain(r) for r in records)
    if text_left:
        console.print(
            f"The text of the destroyed key of {text_left} listed request(s) may still be in "
            "dek.db or dek.db-wal: another program was reading the file. Stop every program that "
            "uses this home to clear it.",
            markup=False, highlight=False, soft_wrap=True,
        )
    copies = sum(eq.key_copies_may_remain(r) for r in records)
    if copies:
        from novafabric.pii.dek.row_copies import row_copies_notice

        console.print(
            f"Listed requests: {row_copies_notice(copies)}.",
            markup=False, highlight=False, soft_wrap=True,
        )
    if left:
        console.print(
            f"Erasure is incomplete: copies may remain in {', '.join(left)}.",
            markup=False, highlight=False, soft_wrap=True,
        )
    if truncated:
        console.print(
            f"Showing the newest {len(records)}; more requests match. "
            "Raise --limit to see them.",
            markup=False, highlight=False, soft_wrap=True,
        )
