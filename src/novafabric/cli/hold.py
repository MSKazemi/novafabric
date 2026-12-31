from __future__ import annotations

import os

import typer
from rich.console import Console
from rich.table import Table

from novafabric import _paths
from novafabric.cli._key_notice import print_warning
from novafabric.cli._markup import safe as escape
from novafabric.retention.binding_holds import DeclaredBindingHolds, declared_binding_holds
from novafabric.retention.holds import (
    HoldAuditUnavailableError,
    HoldLocations,
    HoldLockError,
    HoldNotFoundError,
    HoldRecord,
    InvalidRegistryNameError,
    active_holds,
    place_hold,
    release_hold,
)

console = Console(emoji=False)
app = typer.Typer(
    help="Place and release legal holds to prevent capsule deletion.",
    no_args_is_help=True,
)

# Holds live in ONE store shared with the `/api/holds` routes:
# $NOVAFABRIC_HOME/registries/<registry>/holds.jsonl (novafabric.retention.holds).
# Holds written before that store existed (./.novafabric/registries/<registry>/ under
# the working directory, or <capsule_dir>/../registries/ by `nova serve`) are still
# read by every deletion gate and can still be released here.


def _exit_if_not_recorded(lost: list[str]) -> None:
    """Say what was done but not recorded, and exit 1 so that a script does not miss it."""
    for message in lost:
        print_warning(message)
    if lost:
        raise typer.Exit(code=1)


def _lock_exit_code() -> int:
    """Exit 2 when the home itself cannot be written, as for any first write; else 1."""
    home = _paths.nova_home()
    return 2 if home.is_dir() and not os.access(home, os.W_OK) else 1


@app.command("create")
def hold_create(
    registry: str = typer.Argument(..., help="Registry name"),
    reason: str = typer.Option(..., "--reason", help="Reason for the legal hold"),
    duration_days: int | None = typer.Option(
        None, "--duration-days", help="Hold duration in days (omit for indefinite)"
    ),
) -> None:
    """Place a legal hold on a registry to prevent capsule deletion.

    A legal hold blocks all capsule deletions in the named registry until
    released. Use for litigation holds, investigations, or compliance audits.
    The hold is written to $NOVAFABRIC_HOME/registries/<registry>/holds.jsonl,
    the same store `POST /api/holds` writes, so `nova retention`, `nova capsule
    delete` and the server delete routes all honour it whichever surface placed it.

    Scope: single registry.

    \b
    Examples:
      nova hold create my-registry --reason "Litigation hold for case #42"
      nova hold create my-registry --reason "Audit" --duration-days 90
    """
    lost: list[str] = []
    try:
        record = place_hold(
            registry,
            reason,
            duration_days,
            actor="cli-user",
            warn=print_warning,
            not_recorded=lost.append,
        )
    except (InvalidRegistryNameError, ValueError, HoldAuditUnavailableError) as exc:
        console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(code=1) from None
    except HoldLockError as exc:
        console.print(f"[red]No hold was placed: {escape(str(exc))}[/red]", soft_wrap=True)
        raise typer.Exit(code=_lock_exit_code()) from None
    console.print(
        f"[green]Hold created:[/green] {escape(record.hold_id)} on registry '{escape(registry)}'"
    )
    if duration_days is None:
        console.print("  Duration: indefinite")
    else:
        console.print(f"  Duration: {escape(duration_days)} days")
    _exit_if_not_recorded(lost)


@app.command("list")
def hold_list(
    registry: str = typer.Argument(..., help="Registry name"),
) -> None:
    """List all active legal holds for a registry.

    Includes holds placed through the API and holds still stored at a
    pre-unification location. An unreadable ledger line is listed as an active
    `__corrupt__:<registry>` hold (fail closed).

    The registry's retention bindings with `legal_hold: true` are listed in their
    own section (experimental). A retention policy that cannot be read is reported
    as unknown.

    Scope: single registry.

    \b
    Examples:
      nova hold list my-registry
    """
    try:
        holds = active_holds(registry)
    except InvalidRegistryNameError as exc:
        console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(code=1) from None
    declared = declared_binding_holds(
        registry=registry, extra_roots=HoldLocations(_paths.default_capsule_dir())
    )
    if not holds:
        # "No active holds." only when no binding holds and none may.
        kind = "registry " if declared.holds or declared.unknown else ""
        console.print(f"No active {escape(kind)}holds.")
    else:
        _print_registry_holds(holds)
    _print_binding_holds(declared)


def _print_registry_holds(holds: list[HoldRecord]) -> None:
    table = Table("Hold ID", "Reason", "Duration", "Created")
    for h in holds:
        duration = f"{h.duration_days}d" if h.duration_days is not None else "indefinite"
        # Every cell is ledger text: escaped so a `[` in a hand-edited or legacy ledger
        # (or in a registry name, via the `__corrupt__:<registry>` id) cannot crash the
        # listing with a MarkupError or hide part of a hold id.
        table.add_row(
            escape(h.hold_id), escape(h.reason), duration, escape(h.created_at[:19])
        )
    console.print(table)


def _print_binding_holds(declared: DeclaredBindingHolds) -> None:
    # Policy text and paths: escaped, and not wrapped so that a path can be copied.
    if declared.holds:
        console.print("\nRetention binding holds (`legal_hold: true` in a retention policy):")
        for hold in {(h.hold_id, h.policy): h for h in declared.holds}.values():
            console.print(
                f"  {escape(hold.hold_id)}  declared in {escape(hold.policy)}",
                soft_wrap=True,
                highlight=False,
            )
        console.print(
            "Each holds the capsules that its `match` selects (`nova retention explain` says "
            "whether one holds a run). `nova hold release` does not release it: set "
            "`enabled: false` on the binding.",
            soft_wrap=True,
            highlight=False,
        )
    for unknown in declared.unknown:
        binding = "" if unknown.binding_id is None else f", binding '{unknown.binding_id}'"
        console.print(
            f"[yellow]Binding holds unknown[/yellow] (registry "
            f"'{escape(unknown.registry)}'{escape(binding)}): {escape(unknown.policy)}: "
            f"{escape(unknown.problem)}. Deletion is refused until it is repaired.",
            soft_wrap=True,
            highlight=False,
        )


@app.command("release")
def hold_release(
    hold_id: str = typer.Argument(..., help="Hold ID to release"),
) -> None:
    """Release a legal hold, allowing capsule deletions to resume.

    Finds the hold wherever it is stored — including holds placed through
    `POST /api/holds` and holds at a pre-unification location.

    Scope: single hold (searched across all registries).

    \b
    Examples:
      nova hold release <hold-id>
    """
    lost: list[str] = []
    try:
        release_hold(hold_id, actor="cli-user", not_recorded=lost.append)
    except (InvalidRegistryNameError, HoldNotFoundError, HoldAuditUnavailableError) as exc:
        console.print(f"[red]{escape(str(exc))}[/red]")
        raise typer.Exit(code=1) from None
    except HoldLockError as exc:  # an earlier ledger may already have been released
        console.print(
            f"[red]The release did not finish (see `nova hold list`): {escape(str(exc))}[/red]",
            soft_wrap=True,
        )
        raise typer.Exit(code=1) from None
    console.print(f"[green]Released hold:[/green] {escape(hold_id)}")
    _exit_if_not_recorded(lost)
