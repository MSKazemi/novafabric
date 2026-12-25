from __future__ import annotations

import getpass

import typer
from rich.console import Console

from novafabric.cli._key_notice import print_warning
from novafabric.cli._markup import safe as escape
from novafabric.registry.service import (
    ApprovalNoteTooLongError,
    AssetNotFoundError,
    InvalidLifecycleTransitionError,
    approve_asset,
)

console = Console(emoji=False)


def approve_cmd(
    asset_ref: str = typer.Argument(..., help="Asset ref as name@version"),
    approver: str = typer.Option(
        default_factory=getpass.getuser,
        help="Approver identity (defaults to OS username)",
    ),
    note: str = typer.Option("", "--note", help="Approval note, at most 4,000 characters"),
) -> None:
    """Record a sign-off approval for an asset awaiting promotion.

    An approval is recorded only for an asset in 'pending_approval' status.
    It is not itself a promotion gate: 'nova promote' does not require it.
    To enforce a sign-off, use a policy or 'nova promote propose' and
    'nova promote approve'.

    Scope: single asset.

    \b
    Examples:
      # Approve (OS username used as approver identity)
      nova approve my-agent@v1.1

      # Approve with explicit identity and a note
      nova approve my-agent@v1.1 --approver alice --note "Reviewed model card and evals"
    """
    if "@" not in asset_ref:
        console.print("[red]Must specify version: name@version[/red]")
        raise typer.Exit(code=1)
    name, version = asset_ref.rsplit("@", 1)
    try:
        result = approve_asset(name, version, approver=approver, note=note, warn=print_warning)
    except AssetNotFoundError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(code=1)
    except (ApprovalNoteTooLongError, InvalidLifecycleTransitionError) as exc:
        console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(code=1)
    console.print(
        f"[green]Approval recorded[/green] for {escape(f'{name}@{version}')} "
        f"by {escape(str(result['approver']))}",
        soft_wrap=True,
    )
