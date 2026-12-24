"""SPKG operational graph store — embedded KùzuDB LPG (ADR-0111 D2, spike SP-1).

The operational view of the Security & Provenance Knowledge Graph: a labeled-property
graph over NovaFabric entities (agent/run/tool/model/dataset/artifact) and their typed
edges, backed by embedded KùzuDB (MIT, Tier-A) — the same engine as the KuzuDB lineage
tier (ADR-0053/0109), reused rather than a second store. Powers attack-path / blast-radius
traversal (UC2/UC3).

Requires the optional ``spkg`` extra (installs ``kuzu``); imported lazily.
"""
from __future__ import annotations

import gc
import shutil
import tempfile
from pathlib import Path
from typing import Any, Iterable

from novafabric._sqlite_util import refuse_database_in_sealed_capsule
from novafabric.lineage._types import endpoint_node_id, endpoint_ref

_MISSING = (
    "kuzu not installed; run: pip install 'novafabric[spkg]' "
    "(or `uv sync --extra spkg` in a checkout)"
)

_DDL_NODE = (
    "CREATE NODE TABLE IF NOT EXISTS Entity("
    "node_id STRING, kind STRING, ref STRING, PRIMARY KEY(node_id))"
)
_DDL_REL = (
    "CREATE REL TABLE IF NOT EXISTS EDGE("
    "FROM Entity TO Entity, edge_type STRING, capsule_run_id STRING, created_at STRING)"
)


#: Kùzu refuses a variable-length upper bound above this.
MAX_DEPTH = 30


def entity_ids(edges: Iterable[dict[str, Any]]) -> set[str]:
    """The node ids *edges* name. A query about any other id finds nothing."""
    return {
        endpoint_node_id(edge.get(end) or {})
        for edge in edges
        for end in ("source", "target")
    }


def cut_by_depth(
    edges: Iterable[dict[str, Any]], reached: set[str], *, upstream: bool
) -> bool:
    """Did a bounded walk over *edges* stop before its end?

    *reached* is the start node and every node the walk returned. A complete walk
    has no edge leading on from one of them to a node outside.
    """
    near, far = ("target", "source") if upstream else ("source", "target")
    return any(
        endpoint_node_id(edge.get(near) or {}) in reached
        and endpoint_node_id(edge.get(far) or {}) not in reached
        for edge in edges
    )


class SpkgGraphStore:
    """Embedded KùzuDB-backed SPKG graph store."""

    def __init__(self, db_path: str | Path | None = None) -> None:
        try:
            import kuzu
        except ImportError as exc:  # pragma: no cover - env guard
            raise ImportError(_MISSING) from exc

        self._tmp_dir: str | None = None
        if db_path is None:
            self._tmp_dir = tempfile.mkdtemp()
            db_path = Path(self._tmp_dir) / "spkg.kuzu"
        refuse_database_in_sealed_capsule(db_path)
        str(db_path).encode("utf-8")  # kuzu reports a name it cannot take as a TypeError
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._db = kuzu.Database(str(db_path))
        self._conn = kuzu.Connection(self._db)
        self._conn.execute(_DDL_NODE)
        self._conn.execute(_DDL_REL)

    def ingest_edges(self, edges: Iterable[dict[str, Any]]) -> int:
        """Ingest lineage-shaped edge dicts. Returns the number of edges ingested.

        An edge is identified by (source, target, ``edge_type``,
        ``capsule_run_id``): ingesting the same capsule again adds nothing.

        Runs as a single explicit transaction with node MERGEs deduplicated up
        front: KùzuDB auto-commits (and checkpoints) every statement outside a
        transaction, which made the original per-edge 3-statement loop ~38 ms/edge
        — pathological at benchmark scale (SP-1).
        """
        edge_list = list(edges)
        seen_nodes: dict[str, tuple[str, str]] = {}
        rows: list[tuple[str, str, dict[str, Any]]] = []
        for edge in edge_list:
            src = edge.get("source", {}) or {}
            tgt = edge.get("target", {}) or {}
            s_id, t_id = endpoint_node_id(src), endpoint_node_id(tgt)
            # Last write wins for kind/ref, matching the old per-edge MERGE…SET order.
            seen_nodes[s_id] = (str(src.get("kind", "")), endpoint_ref(src))
            seen_nodes[t_id] = (str(tgt.get("kind", "")), endpoint_ref(tgt))
            rows.append((s_id, t_id, edge))

        self._conn.execute("BEGIN TRANSACTION")
        try:
            for node_id, (kind, ref) in seen_nodes.items():
                self._merge_node(node_id, kind, ref)
            for s_id, t_id, edge in rows:
                # MERGE on (source, target, type, capsule): rebuilding from the
                # same capsule is idempotent, as "rebuild-from-capsule" promises.
                self._conn.execute(
                    "MATCH (a:Entity {node_id: $s}), (b:Entity {node_id: $t}) "
                    "MERGE (a)-[e:EDGE {edge_type: $et, capsule_run_id: $c}]->(b) "
                    "ON CREATE SET e.created_at = $ca",
                    {
                        "s": s_id,
                        "t": t_id,
                        "et": str(edge.get("edge_type", "")),
                        "c": str(edge.get("capsule_run_id", "")),
                        "ca": str(edge.get("created_at", "")),
                    },
                )
            self._conn.execute("COMMIT")
        except Exception:
            self._conn.execute("ROLLBACK")
            raise
        return len(rows)

    def _merge_node(self, node_id: str, kind: str, ref: str) -> None:
        self._conn.execute(
            "MERGE (n:Entity {node_id: $id}) SET n.kind = $k, n.ref = $r",
            {"id": node_id, "k": kind, "r": ref},
        )

    def attack_path(
        self, source_id: str, target_id: str, max_depth: int = 6
    ) -> int | None:
        """Shortest attack path hop-count from *source_id* to *target_id*, or None.

        Uses KùzuDB bounded shortest-path recursion (UC2 lateral-movement query).
        """
        res: Any = self._conn.execute(
            "MATCH p = (a:Entity {node_id: $s})"
            f"-[:EDGE* SHORTEST 1..{int(max_depth)}]->(b:Entity {{node_id: $t}}) "
            "RETURN length(p) AS hops LIMIT 1",
            {"s": source_id, "t": target_id},
        )
        if res.has_next():
            return int(res.get_next()[0])
        return None

    def descendants(
        self, node_id: str, max_depth: int = 6
    ) -> list[tuple[str, str, str]]:
        """Entities reachable *forward* from *node_id* — the blast radius (UC3).

        Returns ``(node_id, kind, ref)`` tuples (deduplicated, excluding the start node).
        """
        res: Any = self._conn.execute(
            "MATCH (a:Entity {node_id: $s})"
            f"-[:EDGE*1..{int(max_depth)}]->(n:Entity) "
            "RETURN DISTINCT n.node_id, n.kind, n.ref",
            {"s": node_id},
        )
        return self._rows(res)

    def ancestors(
        self, node_id: str, max_depth: int = 6
    ) -> list[tuple[str, str, str]]:
        """Entities that can reach *node_id* — its provenance / upstream influence."""
        res: Any = self._conn.execute(
            "MATCH (n:Entity)"
            f"-[:EDGE*1..{int(max_depth)}]->(b:Entity {{node_id: $t}}) "
            "RETURN DISTINCT n.node_id, n.kind, n.ref",
            {"t": node_id},
        )
        return self._rows(res)

    def _rows(self, res: Any) -> list[tuple[str, str, str]]:
        out: list[tuple[str, str, str]] = []
        while res.has_next():
            r = res.get_next()
            out.append((str(r[0]), str(r[1]), str(r[2])))
        return out

    def node_count(self) -> int:
        res: Any = self._conn.execute("MATCH (n:Entity) RETURN COUNT(n)")
        return int(res.get_next()[0]) if res.has_next() else 0

    def edge_count(self) -> int:
        res: Any = self._conn.execute("MATCH ()-[e:EDGE]->() RETURN COUNT(e)")
        return int(res.get_next()[0]) if res.has_next() else 0

    def close(self) -> None:
        """Release the database; remove it when this store created it in a temp dir."""
        # KùzuDB closes on GC: drop the references first, then the directory.
        self._conn = None  # type: ignore[assignment]
        self._db = None  # type: ignore[assignment]
        if self._tmp_dir is not None:
            gc.collect()
            shutil.rmtree(self._tmp_dir, ignore_errors=True)
            self._tmp_dir = None
