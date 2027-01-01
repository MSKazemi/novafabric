"""CLI command: ``nova migrate``.

Converts a v0.1.x capsule directory to v1.0.0 format (ADR-0034 §6).
"""

from __future__ import annotations

import json
import logging
import sys
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console

from novafabric.capsule_migration._converter import CapsuleMigrationError, CapsuleMigrator
from novafabric.cli._markup import safe as escape

console = Console(emoji=False)


@contextmanager
def _no_log_lines_on_stderr() -> Iterator[None]:
    """Keep stderr to the JSON a script reads.

    Nothing configures logging in the CLI, so Python prints a library warning to
    stderr itself. A handler that does nothing stops that and no other handler.
    """
    logger, handler = logging.getLogger("novafabric"), logging.NullHandler()
    logger.addHandler(handler)
    try:
        yield
    finally:
        logger.removeHandler(handler)


def migrate_capsule_cmd(
    source: Annotated[
        Path,
        typer.Argument(
            help="Source capsule directory (schema_version 0.1.0).",
            show_default=False,
        ),
    ],
    output: Annotated[
        Path,
        typer.Option(
            "--output",
            "-o",
            help="Destination path for the migrated capsule. Must not already exist.",
            show_default=False,
        ),
    ],
    json_errors: Annotated[
        bool,
        typer.Option(
            "--json-errors",
            help="Emit structured JSON errors to stderr instead of human-readable messages.",
        ),
    ] = False,
) -> None:
    """Convert a schema_version 0.1.0 capsule to the 1.0.0 format.

    Copies SOURCE to --output, bumps every schema_version 0.1.0 field to
    1.0.0 and appends a migration_source lineage edge to the copy. The
    original source directory is not modified, and --output must be outside it.
    A sealed source's seal does not cover the copy: the command warns, and
    `nova verify` fails on the copy. redaction-proof.json gets a new chain_hash
    only if the old one checked out; otherwise it is copied unchanged, with a
    warning. Only 0.1.0 (what every writer
    stamps today) is accepted; any other source version exits 1.

    A source holding a symbolic link is refused (exit 1, no output): a
    migration never follows a link.

    Scope: single capsule directory.

    \b
    Examples:
      nova migrate path/to/old-capsule/ -o path/to/new-capsule/
    """
    migrator = CapsuleMigrator()
    try:
        with _no_log_lines_on_stderr() if json_errors else nullcontext():
            result = migrator.migrate(source=source, output=output)
    except CapsuleMigrationError as exc:
        if json_errors:
            json.dump(exc.as_dict(), sys.stderr)
            sys.stderr.write("\n")
        else:
            console.print(f"[red]Error:[/red] {escape(str(exc))}")
            if exc.field:
                console.print(f"  [dim]Field:[/dim]        {escape(exc.field)}")
            if exc.rule:
                console.print(f"  [dim]Rule:[/dim]         {escape(exc.rule)}")
            if exc.spec_section:
                console.print(f"  [dim]Spec section:[/dim] {escape(exc.spec_section)}")
        raise typer.Exit(code=1) from exc

    console.print(
        f"[bold green]Migrated[/bold green] {escape(str(source))} → {escape(str(output))}"
    )
    console.print(
        f"  [dim]Files updated:[/dim]  "
        f"{escape(', '.join(result.files_updated)) if result.files_updated else 'none'}"
    )
    console.print(f"  [dim]Lineage edge:[/dim]   {escape(result.lineage_edge_id)}")
    if result.warning:
        console.print(f"[yellow]Warning:[/yellow] {escape(result.warning)}", highlight=False)
