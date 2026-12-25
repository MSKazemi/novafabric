"""``nova erasure`` — NOT IMPLEMENTED; see ``nova pii erase`` (cap-003, ADR-0066).

Both subcommands here were stubs that printed a success message and did nothing.
``request`` said "GDPR erasure request queued" — writing no queue row and
destroying no key, exiting 0 even for a run id that did not exist — and
``status`` returned "pending" for any id, including one never created.

On a GDPR Art.17 surface that is the most damaging possible failure: the operator
records an erasure as started, and nothing started. They now fail loudly and name
the working paths rather than reporting a success that did not happen.

Working today: ``nova pii erase <subject_id>`` (per-subject DEK destruction,
ADR-0069/0314 — experimental; it makes PII unreadable only in capsules captured with
``--pii-subject``), and, on ``nova serve``, the dashboard's erasure flow
(``POST /api/compliance/erasure/request``, experimental, ADR-0210), which uses the
persisted queue in ``pii/erasure_queue.py`` behind an explicit confirmation and
fails closed when crypto-shredding is unavailable. ``nova pii erasure-queue list``
(experimental) lists that queue. A server-mode (``/v0``) erasure route is
**planned** (ADR-0210 D7), not implemented.
"""

from __future__ import annotations

import typer
from rich.console import Console

from novafabric.cli._markup import safe

err_console = Console(emoji=False, stderr=True)

app = typer.Typer(
    help="NOT IMPLEMENTED — use `nova pii erase` for GDPR Art.17 erasure.",
    no_args_is_help=True,
)


@app.command("request")
def erasure_request_cmd(
    run_id: str = typer.Option(
        ..., "--run-id", help="Run ID whose PII object should be erased"
    ),
) -> None:
    """NOT IMPLEMENTED — use ``nova pii erase <subject_id>``.

    This command previously printed "GDPR erasure request queued" and **did
    nothing**: it wrote no queue row, destroyed no key, and exited 0 — including
    for a run id that did not exist. On a GDPR Art.17 surface a false success is
    the most damaging possible behaviour, because the operator records an
    erasure that never started.

    The real implementations are ``nova pii erase`` (DEK destruction, ADR-0069;
    experimental: unreadable only for PII captured with ``--pii-subject``)
    and the dashboard's erasure flow on ``nova serve``
    (``POST /api/compliance/erasure/request``, experimental), which uses the
    persisted queue in ``pii/erasure_queue.py``; ``nova pii erasure-queue list``
    (experimental) lists it. A server-mode (``/v0``) route is planned (ADR-0210
    D7), not implemented. Wiring this command to that queue is a change to what a
    compliance command does and is left as an owner decision (ADR-0210).
    """
    err_console.print(
        "[red]nova erasure request is not implemented.[/red] It never queued "
        "anything; it only printed a message.\n"
        "  Use [bold]nova pii erase <subject_id>[/bold] for GDPR Art.17 "
        "DEK destruction (experimental: covers PII captured with --pii-subject),\n"
        "  or the dashboard's erasure flow on nova serve "
        "(POST /api/compliance/erasure/request, experimental), which uses the "
        "persisted queue; nova pii erasure-queue list (experimental) lists it.\n"
        "  A server-mode (/v0) erasure route is planned, not implemented.\n"
        f"  (nothing was done for run_id={safe(run_id)})"
    )
    raise typer.Exit(2)


@app.command("status")
def erasure_status_cmd(
    request_id: str = typer.Option(
        ..., "--request-id", help="Erasure request identifier"
    ),
) -> None:
    """NOT IMPLEMENTED — this reported ``status=pending`` for any id.

    It consulted nothing: the same "pending" was returned for a request id that
    had never been created. A status surface that cannot distinguish "pending"
    from "never existed" is worse than none on a compliance path.
    """
    err_console.print(
        "[red]nova erasure status is not implemented.[/red] It reported "
        "'pending' for every id, including ids that were never created.\n"
        "  Erasure receipts written by [bold]nova pii erase[/bold] are the "
        "record of what actually happened; requests made through the dashboard's "
        "erasure flow are listed by nova pii erasure-queue list (experimental).\n"
        f"  (no status was looked up for request_id={safe(request_id)})"
    )
    raise typer.Exit(2)
