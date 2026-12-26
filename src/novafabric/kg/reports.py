"""The answers of ``nova kg query`` and ``nova kg audit``, shared with the console.

Imports no Kuzu: the caller brings an open store.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from novafabric.kg.store import KGStore


def agent_report(store: KGStore, agent_id: str, *, most: int | None = None) -> dict[str, Any]:
    """The models, tools and MCP servers of *agent_id*.

    With *most*, each list holds at most that many rows, and ``truncated`` is set when
    one was cut.
    """
    limit = None if most is None else most + 1
    rows = {
        "models": store.query_agent_models(agent_id, limit=limit),
        "tools": store.query_agent_tools(agent_id, limit=limit),
        # Counted from two sources, so it has no LIMIT of its own.
        "mcp_servers": store.query_agent_mcp_servers(agent_id),
    }
    if most is None:
        return {"agent_id": agent_id, **rows}
    report: dict[str, Any] = {"agent_id": agent_id}
    report.update({kind: found[:most] for kind, found in rows.items()})
    if any(len(found) > most for found in rows.values()):
        report["truncated"] = True
    return report
