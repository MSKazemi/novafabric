"""Argument checks shared by the ``nova lineage`` commands."""
from __future__ import annotations

import typer

#: The node kinds a lineage edge can name (``lineage-edge.schema.json``).
NODE_KINDS = ("run", "asset", "artifact")


def check_node_kind(value: str | None) -> str | None:
    """Refuse a ``--kind`` no node has.

    Looked up, it matches nothing, and the command then said the ref was unknown.
    """
    if value is not None and value not in NODE_KINDS:
        raise typer.BadParameter(f"{value!r} is not one of {', '.join(NODE_KINDS)}")
    return value
