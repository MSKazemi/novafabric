"""``nova pii dek-rows``: rows of the PII key store that cannot be read (ADR-0417, experimental).

The rules are in :mod:`novafabric.pii.dek.dek_rows`; this is the command line of them. Nothing is
changed without ``--confirm``.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import NoReturn, Optional

import typer

from novafabric import _paths as _nf_paths
from novafabric.cli._path_arg import require_local_path
from novafabric.pii.dek import KEY_TEXT_NOTICE
from novafabric.pii.dek.dek_rows import (
    DekRowError,
    Outcome,
    list_unreadable_rows,
    remove_row,
    repair_row,
)

#: Exit code when a legal hold or a WORM lock keeps the key, as for ``nova pii erase``.
EXIT_HELD = 3

app = typer.Typer(
    help=(
        "List, repair or remove rows of the PII key store (dek.db) that cannot be read — "
        "experimental (ADR-0417). Nothing is changed without --confirm."
    ),
    no_args_is_help=True,
)

_ROW_ID = typer.Argument(..., help="Row id, as nova pii dek-rows list prints it.")
_CONFIRM = typer.Option(
    False, "--confirm", help="Make the change. Without it the command only says what it would do."
)


def _fail(message: str) -> NoReturn:
    typer.echo(f"✗ {message}", err=True)
    raise typer.Exit(code=1)


def _refused(outcome: Outcome) -> None:
    """Print every reason and exit, when there is one."""
    if not outcome.refusals:
        return
    for refusal in outcome.refusals:
        typer.echo(f"✗ Refused: {refusal.message}.", err=True)
    typer.echo("Nothing was changed.", err=True)
    raise typer.Exit(code=EXIT_HELD if any(r.held for r in outcome.refusals) else 1)


def _say_copy(outcome: Outcome) -> None:
    typer.echo(
        f"The row as it was is in {outcome.backup}. That file holds the key: keep it as protected "
        "as dek.db, and delete it when you no longer need it."
    )


@app.command("list")
def list_cmd(
    json_output: bool = typer.Option(False, "--json", help="Emit the rows as JSON."),
    show_subjects: bool = typer.Option(
        False, "--show-subjects", help="Print the stored name of each row: it is personal data."
    ),
) -> None:
    """List the rows of dek.db that cannot be read (read-only, ADR-0417).

    Prints each row's id, the damaged columns, and whether an erasure of its key is on record.
    Never prints key material. A subject's name is printed only with --show-subjects.

    Exit codes: 0 = listed (also when there is none); 1 = the key store cannot be read.

    \b
    Examples:
      nova pii dek-rows list
      nova pii dek-rows list --show-subjects
    """
    try:
        rows = list_unreadable_rows(
            _nf_paths.nova_home() / "dek.db", show_subjects=show_subjects
        )
    except (DekRowError, OSError) as exc:
        _fail(str(exc))
    if json_output:
        unset = None if show_subjects else {"subject"}
        typer.echo(json.dumps({"rows": [r.model_dump(exclude=unset) for r in rows]}, indent=2))
        return
    if not rows:
        typer.echo("No row of the key store is unreadable.")
        return
    for row in rows:
        owner = "shown" if row.owner_shown else "not shown"
        typer.echo(
            f"{row.row_id}  damaged: {', '.join(row.damaged)}  owner: {owner}  "
            f"made: {row.created_at or 'unknown'}  erasure on record: {row.erasure_on_record}"
        )
        if show_subjects:
            typer.echo(f"  subject: {row.subject}")


@app.command("repair")
def repair_cmd(
    row_id: str = _ROW_ID,
    subject: Optional[str] = typer.Option(  # noqa: UP007
        None, "--subject", help="The subject of a row whose name is damaged."
    ),
    tenant: Optional[str] = typer.Option(  # noqa: UP007
        None, "--tenant", help="The tenant of a row whose tenant is damaged."
    ),
    from_db: Optional[Path] = typer.Option(  # noqa: UP007
        None,
        "--from-db",
        dir_okay=False,
        help=(
            "Another copy of dek.db: take the damaged columns from the row with the same key, "
            "or, for a damaged key, from the row of the same subject and creation time."
        ),
    ),
    erasure_unchecked: bool = typer.Option(
        False,
        "--erasure-unchecked",
        help=(
            "Repair although the audit log cannot tell whether the subject was erased. Check "
            "your own records first."
        ),
    ),
    confirm: bool = _CONFIRM,
) -> None:
    """Fill the damaged columns of one row (ADR-0417). Dry run without --confirm.

    Only a damaged column is written, and only when the whole row can be read afterwards. The
    name and the key of a row are matched with another copy of dek.db: a damaged key is taken
    from the row of the same subject and creation time. A key that an erasure destroyed is
    never made readable again. The row is copied to $NOVAFABRIC_HOME/dek-row-backups/ first,
    and the audit log gets a dek_row.repair entry.

    Exit codes: 0 = repaired, or a dry run that would repair; 1 = refused or failed.

    \b
    Examples:
      nova pii dek-rows repair 3f2a9c0d1b4e5f60 --subject user@example.com
      nova pii dek-rows repair 3f2a9c0d1b4e5f60 --from-db /backup/dek.db --confirm
    """
    require_local_path(from_db, "--from-db")
    try:
        outcome = repair_row(
            _nf_paths.nova_home(),
            row_id,
            subject=subject,
            tenant=tenant,
            from_db=from_db,
            erasure_unchecked=erasure_unchecked,
            apply=confirm,
        )
    except Exception as exc:  # noqa: BLE001 - one line, never a traceback with a row in it
        _fail(str(exc) if isinstance(exc, (DekRowError, OSError)) else type(exc).__name__)
    _refused(outcome)
    columns = ", ".join(outcome.repaired or [])
    if not outcome.applied:
        typer.echo(
            f"Dry run: row {row_id} would get {columns}. Nothing was changed. Run the command "
            "again with --confirm."
        )
        return
    typer.echo(f"✓ Row {row_id} repaired: {columns}.")
    _say_copy(outcome)


@app.command("remove")
def remove_cmd(
    row_id: str = _ROW_ID,
    owner_unknown: bool = typer.Option(
        False,
        "--owner-unknown",
        help=(
            "Remove a row although nothing shows whose key it is. With no erasure on record, "
            "--no-erasure-record is needed too."
        ),
    ),
    no_erasure_record: bool = typer.Option(
        False,
        "--no-erasure-record",
        help=(
            "Remove a key although no erasure of it is on record: the text encrypted under it "
            "can never be read again."
        ),
    ),
    retention_months: Optional[int] = typer.Option(  # noqa: UP007
        None,
        "--retention-months",
        min=0,
        help="Art.17(3)(b) window. Default: NOVA_AI_ACT_RETENTION_MONTHS, else 6.",
    ),
    capsule_dir: Optional[Path] = typer.Option(  # noqa: UP007
        None,
        "--capsule-dir",
        file_okay=False,
        help=(
            "Capsule store looked at for holds and locks. The home's own stores, the "
            "configured one and ./.novafabric/runs are looked at as well."
        ),
    ),
    confirm: bool = _CONFIRM,
) -> None:
    """Remove one unreadable row, which destroys its key (ADR-0417). Dry run without --confirm.

    Refused under a legal hold, the legal_hold of a retention binding or a WORM lock (exit 3),
    and inside the retention window. A row whose key has no erasure on record needs
    --no-erasure-record; if it also shows no subject it needs --owner-unknown as well.

    The row is copied to $NOVAFABRIC_HOME/dek-row-backups/ first, and the audit log gets a
    dek_row.remove entry. That copy holds the key: until you delete it, and every backup set
    that has the row, the key is not gone. After that it can never be recovered, and neither can
    the text encrypted under it.

    Exit codes: 0 = removed, or a dry run that would remove; 1 = refused or failed; 3 = held.

    \b
    Examples:
      nova pii dek-rows remove 3f2a9c0d1b4e5f60
      nova pii dek-rows remove 3f2a9c0d1b4e5f60 --no-erasure-record --confirm
    """
    require_local_path(capsule_dir, "--capsule-dir")
    home = _nf_paths.nova_home()
    from novafabric.pii.erasure_queue import (  # noqa: PLC0415
        parse_retention_months,
        retention_months_from_env,
    )

    try:
        months = (
            retention_months_from_env()
            if retention_months is None
            else parse_retention_months(retention_months, default=0)
        )
        outcome = remove_row(
            home,
            row_id,
            capsule_dir=capsule_dir or _nf_paths.capsule_dir_for_home(home),
            retention_months=months,
            owner_unknown=owner_unknown,
            no_erasure_record=no_erasure_record,
            apply=confirm,
        )
    except Exception as exc:  # noqa: BLE001 - one line, never a traceback with a row in it
        _fail(
            str(exc)
            if isinstance(exc, (DekRowError, OSError, ValueError))
            else type(exc).__name__
        )
    _refused(outcome)
    if not outcome.applied:
        typer.echo(
            f"Dry run: row {row_id} would be removed and its key destroyed. Nothing was changed. "
            "Run the command again with --confirm."
        )
        return
    typer.echo(f"✓ Row {row_id} removed from dek.db.")
    _say_copy(outcome)
    typer.echo("Backup sets made before this still hold the row.")
    if outcome.key_text_may_remain:
        typer.echo(f"⚠ {KEY_TEXT_NOTICE}.", err=True)
