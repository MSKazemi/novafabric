"""Print a credential warning (:mod:`novafabric.capture.key_notice`) from a command."""

from __future__ import annotations

import typer


def print_warning(message: str) -> None:
    """One line on stderr, so ``--json`` output on stdout stays parseable."""
    typer.echo(f"warning: {message}", err=True)
