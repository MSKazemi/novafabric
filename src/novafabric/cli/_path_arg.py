"""Refuse an empty path option: ``Path("")`` is ``.``, so ``--home "$UNSET"`` meant "here"."""

from __future__ import annotations

from pathlib import Path

import typer


def non_empty_path(value: str | Path) -> Path:
    """Typer ``parser=`` for a path option whose empty value must not mean the cwd."""
    if not str(value).strip():
        raise typer.BadParameter("must not be empty")
    return Path(value)
