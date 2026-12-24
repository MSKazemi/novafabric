"""TopologyExtractor — maintains the server-side agent call graph.

Listens for agent lifecycle events, runs Louvain clustering when the edge
set changes by ≥ 10%, writes cluster layers to ClusterStore, and enqueues
TDP delta events on the DeltaBuffer.

The clusters are laid out in ``cluster_layout`` (FA2 runs only in the browser). A pass that
fails says so in ``problem``, which the server passes on to the viewer.
"""

from __future__ import annotations

import asyncio
import logging
from collections import defaultdict
from typing import Any, Callable, Literal

import networkx as nx  # type: ignore[import-untyped]

from novafabric.serve.topology.cluster_layout import (
    group_nodes,
    members_around,
    place_clusters,
)
from novafabric.serve.topology.cluster_store import ClusterStore
from novafabric.serve.topology.delta_buffer import DeltaBuffer

logger = logging.getLogger(__name__)

_LOUVAIN_TRIGGER_RATIO = 0.10  # 10% edge change triggers re-pass

#: What the last pass could not do. ``layout``: the clusters are right, their places are a
#: stand-in. ``grouping``: the stored clusters are those of the last pass that worked.
Problem = Literal["layout", "grouping"]


class TopologyExtractor:
    """Server-side agent call graph with Louvain clustering.

    Thread-safe for single-writer / concurrent-reader use.
    Clustering is triggered asynchronously (does not block callers).
    """

    def __init__(
        self,
        cluster_store: ClusterStore,
        delta_buffer: DeltaBuffer,
        louvain_resolution: float = 1.0,
        collapse_isolated: bool = True,
    ) -> None:
        self._graph: nx.DiGraph = nx.DiGraph()
        self._cluster_store = cluster_store
        self._delta_buffer = delta_buffer
        self._resolution = louvain_resolution
        # Collapse degree-0 nodes (e.g. runs with no captured model calls) into a
        # single "misc" cluster instead of N singleton clusters — Louvain cannot
        # merge edgeless nodes, so without this they render as visual noise.
        self._collapse_isolated = collapse_isolated

        self._edges_at_last_pass = 0
        self._louvain_running = False
        self._pass_wanted = False
        self.problem: Problem | None = None

        # Optional: hook for testing — called after each Louvain pass
        self.on_louvain_complete: Callable[[], None] | None = None

    # ------------------------------------------------------------------
    # Graph mutations (synchronous — called from event bus handlers)
    # ------------------------------------------------------------------

    def add_agent(
        self,
        agent_id: str,
        agent_type: str = "unknown",
        status: str = "idle",
        *,
        seal_invalid: bool = False,
    ) -> None:
        """Add a node once. ``seal_invalid`` marks a run whose seal does not verify."""
        if not self._graph.has_node(agent_id):
            seal = {"seal_invalid": True} if seal_invalid else {}
            self._graph.add_node(agent_id, agent_type=agent_type, status=status, **seal)
            self._delta_buffer.enqueue({
                **seal,
                "type": "add_node",
                "node_id": agent_id,
                "agent_type": agent_type,
                "status": status,
                "cluster_id": -1,
                "pos_x": 0.0,
                "pos_y": 0.0,
            })

    def update_agent_status(self, agent_id: str, status: str) -> None:
        if self._graph.has_node(agent_id):
            self._graph.nodes[agent_id]["status"] = status
            self._delta_buffer.enqueue({
                "type": "update_property",
                "node_id": agent_id,
                "key": "status",
                "value": status,
            })

    def add_edge(self, source: str, target: str, edge_type: str = "calls") -> None:
        if not self._graph.has_edge(source, target):
            self._graph.add_edge(source, target, edge_type=edge_type)
            self._delta_buffer.enqueue({
                "type": "add_edge",
                "source_id": source,
                "target_id": target,
                "edge_type": edge_type,
                "cluster_id": -1,
            })
            self._maybe_trigger_louvain()

    def node_count(self) -> int:
        return int(self._graph.number_of_nodes())

    def edge_count(self) -> int:
        return int(self._graph.number_of_edges())

    def get_edges(self) -> list[tuple[str, str]]:
        return list(self._graph.edges())

    def get_node_types(self) -> dict[str, str]:
        return {
            n: str(data.get("agent_type", "unknown"))
            for n, data in self._graph.nodes(data=True)
        }

    # ------------------------------------------------------------------
    # Louvain re-pass
    # ------------------------------------------------------------------

    def _maybe_trigger_louvain(self) -> None:
        if self._louvain_running:
            return
        current = self._graph.number_of_edges()
        if self._edges_at_last_pass == 0 and current > 0:
            self._schedule_louvain()
            return
        if self._edges_at_last_pass > 0:
            change_ratio = abs(current - self._edges_at_last_pass) / self._edges_at_last_pass
            if change_ratio >= _LOUVAIN_TRIGGER_RATIO:
                self._schedule_louvain()

    def _schedule_louvain(self) -> None:
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self.run_louvain_pass())
        except RuntimeError:
            # No running loop (tests or sync context) — run directly
            asyncio.run(self.run_louvain_pass())

    async def run_louvain_pass(self) -> None:
        """Group and lay out the graph as it is now.

        Asked for during a pass, it is done by that pass's caller afterwards: the running
        one started from an older graph and would leave the newer nodes out.
        """
        if self._louvain_running:
            self._pass_wanted = True
            return
        self._louvain_running = True
        try:
            while True:
                self._pass_wanted = False
                size = (self.node_count(), self.edge_count())
                # Copied here, on the thread that changes the graph.
                nodes = {n: dict(attrs) for n, attrs in self._graph.nodes(data=True)}
                edges = [
                    (u, v, str(data.get("edge_type", "calls")))
                    for u, v, data in self._graph.edges(data=True)
                ]
                await asyncio.get_running_loop().run_in_executor(
                    None, self._louvain_sync, nodes, edges
                )
                if not self._pass_wanted or size == (self.node_count(), self.edge_count()):
                    break
        finally:
            self._louvain_running = False
        if self.on_louvain_complete:
            self.on_louvain_complete()

    def _louvain_sync(
        self, nodes: dict[str, dict[str, Any]], edges: list[tuple[str, str, str]]
    ) -> None:
        """Run Louvain + layout and write cluster layer (blocking, runs in thread pool)."""
        if not nodes:
            return
        before = self.problem
        try:
            computed = self._group_and_store(nodes, edges)
        except Exception as exc:
            logger.warning("topology grouping failed: %s; the last clusters stay", exc)
            self.problem = "grouping"
            if before != self.problem:
                # The viewer reads the clusters again, and with them that they are old.
                self._delta_buffer.enqueue({"type": "topology_reset"})
            return
        self.problem = None if computed else "layout"
        self._edges_at_last_pass = len(edges)
        # Notify all clients: topology was reset
        self._delta_buffer.enqueue({"type": "topology_reset"})

    def _group_and_store(
        self, nodes: dict[str, dict[str, Any]], edges: list[tuple[str, str, str]]
    ) -> bool:
        """Write the new cluster layer. False: its positions are a stand-in."""
        partition = group_nodes(nodes, ((u, v) for u, v, _ in edges), self._resolution)

        # Collapse all degree-0 nodes into one shared "misc" cluster so the
        # dashboard shows a single super-node for unconnected runs rather than
        # one singleton per node.
        if self._collapse_isolated:
            linked = {n for u, v, _ in edges for n in (u, v)}
            misc_cid = max((partition[n] for n in linked), default=-1) + 1
            for n in nodes:
                if n not in linked:
                    partition[n] = misc_cid

        cluster_nodes: dict[int, list[str]] = defaultdict(list)
        for node in sorted(nodes):
            cluster_nodes[partition[node]].append(node)

        links: dict[tuple[int, int], int] = defaultdict(int)
        inter_cluster: dict[int, int] = defaultdict(int)
        for u, v, _ in edges:
            cu, cv = partition[u], partition[v]
            if cu != cv:
                links[(cu, cv)] += 1
                inter_cluster[cu] += 1
                inter_cluster[cv] += 1

        placement = place_clusters({c: len(m) for c, m in cluster_nodes.items()}, links)

        cluster_rows: list[dict[str, object]] = []
        agent_nodes: list[dict[str, object]] = []
        for cid, members in cluster_nodes.items():
            centre = placement.centres[cid]
            cluster_rows.append({
                "cluster_id": cid,
                "centroid_x": centre[0],
                "centroid_y": centre[1],
                "agent_count": len(members),
                "inter_cluster_edges": inter_cluster.get(cid, 0),
            })
            for node, (x, y) in zip(members, members_around(centre, len(members)), strict=True):
                attrs = nodes[node]
                agent_nodes.append({
                    "node_id": node,
                    "agent_type": attrs.get("agent_type", "unknown"),
                    "status": attrs.get("status", "idle"),
                    "cluster_id": cid,
                    "pos_x": x,
                    "pos_y": y,
                })

        agent_edge_rows: list[dict[str, object]] = [
            {"source_id": u, "target_id": v, "edge_type": kind, "cluster_id": partition[u]}
            for u, v, kind in edges
        ]

        # Write synchronously via threading.Lock (safe from ThreadPoolExecutor).
        # asyncio.run() / run_coroutine_threadsafe both deadlock here because the
        # main event loop is blocked waiting for this executor task to finish.
        self._cluster_store.write_all_sync(cluster_rows, agent_nodes, agent_edge_rows)
        logger.info(
            "Louvain re-pass complete: %d clusters, %d nodes", len(cluster_rows), len(agent_nodes)
        )
        return placement.computed
