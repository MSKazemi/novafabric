"""C-1.4 — nova rollback <asset-name>

Find the most recent previous production version of an asset, archive the
current production version, and promote the previous one back to production,
all in a single atomic DB transaction with a full audit trail.
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

import typer
from rich.console import Console
from rich.table import Table

from novafabric._command_line import nova_command
from novafabric.cli._markup import safe
from novafabric.cli._path_arg import require_sqlite_database
from novafabric.registry.service import (
    AmbiguousAssetTypeError,
    AssetNotFoundError,
    InvalidLifecycleTransitionError,
    PromotionBlockedError,
    RollbackError,
    rollback_asset,
)
from novafabric.spec.models import AssetType

console = Console(emoji=False)
log = logging.getLogger(__name__)

_DEFAULT_ACTOR = "cli-user"


def _print_types_to_name(
    asset_name: str, exc: AmbiguousAssetTypeError, actor: str, db_path: Path | None
) -> None:
    """The command that rolls back each asset type *exc* names."""
    named = None if actor == _DEFAULT_ACTOR else ("--actor", actor)
    db = None if db_path is None else ("--db", db_path)
    console.print("To roll back one type:")
    for asset_type in exc.asset_types:
        command = nova_command(
            "nova rollback", asset_name, options=[("--type", asset_type), named, db]
        )
        console.print(f"  {safe(command)}", soft_wrap=True, highlight=False)


def _print_versions_to_name(
    asset_name: str, exc: RollbackError, actor: str, db_path: Path | None
) -> None:
    """The command that restores each version *exc* says can be named."""
    if not exc.versions:
        return
    named = None if actor == _DEFAULT_ACTOR else ("--actor", actor)
    db = None if db_path is None else ("--db", db_path)
    console.print("To restore a version by name, latest in production first:")
    for v in exc.versions:
        command = nova_command(
            "nova rollback", asset_name, options=[("--to", v["version"]), named, db]
        )
        console.print(f"  {safe(command)}", soft_wrap=True, highlight=False)
        if v["archived_by_operator"] is None:
            console.print("    [yellow]its history does not say how it left production[/yellow]")
        elif v["archived_by_operator"]:
            console.print("    [yellow]an operator archived this version[/yellow]")


def rollback_cmd(
    asset_name: str = typer.Argument(..., help="Asset name to roll back"),
    to: Optional[str] = typer.Option(
        None,
        "--to",
        help="Explicit target version to restore (e.g. v1.8.0). "
        "If omitted, the most recent previous production version is used, "
        "skipping any that an earlier rollback withdrew or an operator archived. "
        "A version the registry never recorded in production needs an explicit "
        "'promote_direct' policy allow, like `nova promote direct` (ADR-0312).",
    ),
    asset_type: Optional[AssetType] = typer.Option(
        None,
        "--type",
        "-t",
        help="Asset type to roll back. Needed only when the name has a version in "
        "production in more than one type and --to is not given.",
    ),
    actor: str = typer.Option(
        _DEFAULT_ACTOR,
        "--actor",
        help="Identity of the operator performing the rollback (for audit trail).",
    ),
    db_path: Optional[Path] = typer.Option(
        None,
        "--db",
        help=(
            "Override the registry DB path "
            "(default: NOVAFABRIC_DB_PATH, else $NOVAFABRIC_HOME/registry.db)"
        ),
        envvar="NOVAFABRIC_DB_PATH",
    ),
) -> None:
    """Roll back an asset to its most recent production version.

    Archives the current production version and atomically restores the
    previous one. Use --to to target a specific prior version.
    Leaves a full audit trail.

    Only a version the registry's status history shows was in production is
    restored without a policy decision. Any other --to target is a single-actor
    move into production: it is refused unless the `promote_direct` policy
    action explicitly allows it, exactly like `nova promote direct` (ADR-0312).
    Without --to, only versions with production history are considered.

    Scope: single asset of one type. A name registered under several types is
    never archived in one and restored in another: --to gives the type of the
    version it names, and --type names it otherwise.

    \b
    Examples:
      # Roll back to the most recent prior production version
      nova rollback my-agent

      # Roll back to a specific version
      nova rollback my-agent --to v1.8.0

      # The name is in production both as a model and as a dataset
      nova rollback support --type model

      # Roll back as a named actor
      nova rollback my-agent --actor carol@example.com
    """
    require_sqlite_database(db_path)
    try:
        result = rollback_asset(
            name=asset_name,
            target_version=to,
            actor=actor,
            db_path=db_path,
            asset_type=None if asset_type is None else asset_type.value,
        )
    except AssetNotFoundError as exc:
        console.print(f"[red]Asset not found:[/red] {safe(exc)}")
        raise typer.Exit(code=1)
    except (RollbackError, InvalidLifecycleTransitionError) as exc:
        console.print(f"[red]Rollback failed:[/red] {safe(exc)}", soft_wrap=True)
        if isinstance(exc, AmbiguousAssetTypeError):
            _print_types_to_name(asset_name, exc, actor, db_path)
        elif isinstance(exc, RollbackError):
            _print_versions_to_name(asset_name, exc, actor, db_path)
        raise typer.Exit(code=1)
    except PromotionBlockedError as exc:  # incl. DirectPromotionDeniedError (ADR-0312)
        console.print(f"[red]Rollback refused:[/red] {safe(exc)}", soft_wrap=True)
        raise typer.Exit(code=1)

    # Pretty confirmation table
    table = Table(title=f"Rollback — {safe(asset_name)}", show_header=True)
    table.add_column("Action", style="bold")
    table.add_column("Type")
    table.add_column("Version", style="cyan")
    table.add_column("Status after")

    table.add_row(
        "[yellow]Archived[/yellow]",
        safe(result["asset_type"]),
        safe(result["archived_version"]),
        "[yellow]archived[/yellow]",
    )
    table.add_row(
        "[green]Promoted[/green]",
        safe(result["asset_type"]),
        safe(result["restored_version"]),
        "[green]production[/green]",
    )
    console.print(table)

    if result.get("skipped_archived"):
        console.print(
            f"Note: {safe(result['restored_version'])} was archived before this rollback.",
            soft_wrap=True,
        )
    console.print(
        f"\n[green]✓ Rollback complete.[/green] "
        f"actor={safe(repr(actor))}  rollback_id={safe(repr(result['rollback_id']))}"
    )
