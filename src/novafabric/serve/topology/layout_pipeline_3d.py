"""TV-5 server-side layout pipeline: every node up to 499, the clusters from 500 on."""
from __future__ import annotations

import asyncio
import logging
import multiprocessing
import threading
import time
from concurrent.futures import ProcessPoolExecutor
from typing import TYPE_CHECKING, Any

import networkx as nx  # type: ignore[import-untyped]

from novafabric.serve.topology.cluster_layout import (
    MEMBER_RADIUS,
    group_nodes,
    place_clusters,
    spiral,
)

if TYPE_CHECKING:
    from novafabric.serve.topology.snapshot_store_3d import SnapshotStore3D

logger = logging.getLogger(__name__)

#: From this many nodes on, networkx lays out with SciPy, which is not a dependency.
_CLUSTERED_FROM = 500

#: How long :meth:`LayoutPipeline3D.close` lets a running layout finish.
_CLOSE_GRACE_S = 5.0

# Prometheus metrics — gracefully absent when prometheus_client is not installed.
try:
    from prometheus_client import Counter, Histogram

    layout_duration_histogram = Histogram(
        "novafabric_layout_duration_seconds",
        "TV5 layout computation duration in seconds",
        buckets=[0.1, 0.5, 1.0, 2.0, 5.0, 10.0],
    )
    layout_run_counter = Counter(
        "novafabric_layout_run_total",
        "Total number of TV5 layout pipeline runs",
    )
except ImportError:  # pragma: no cover
    layout_duration_histogram = None  # type: ignore[assignment]
    layout_run_counter = None  # type: ignore[assignment]


def _compute_layout_3d(
    edges: list[tuple[str, str]], node_types: dict[str, str]
) -> dict[str, list[float]]:
    """Compute 3D positions using spring_layout (FA2 approximation).

    Note: networkx spring_layout produces 2D by default.
    We run two 2D spring layouts and use the second as Z coordinate.
    A large graph gets the layout of its clusters, with the members round each centre.
    """
    G: nx.DiGraph = nx.DiGraph()
    G.add_edges_from(edges)

    if len(G) == 0:
        return {}

    if len(G) >= _CLUSTERED_FROM:
        return _clustered_layout_3d(edges)

    # 2D XY positions
    pos_xy: dict[str, Any] = nx.spring_layout(
        G, seed=42, k=2.0 / max(1, len(G) ** 0.5)
    )
    # Second layout pass for Z variation (different seed)
    pos_z: dict[str, Any] = nx.spring_layout(
        G, seed=99, k=2.0 / max(1, len(G) ** 0.5)
    )

    positions: dict[str, list[float]] = {}
    for node in G.nodes():
        x, y = pos_xy.get(node, [0.0, 0.0])
        z = pos_z.get(node, [0.0, 0.0])[1]  # Use Y from second layout as Z
        positions[str(node)] = [float(x) * 100, float(y) * 100, float(z) * 50]

    return positions


def _clustered_layout_3d(edges: list[tuple[str, str]]) -> dict[str, list[float]]:
    """Lay out the clusters, and put each cluster's nodes on a ball round its centre."""
    partition = group_nodes({n for edge in edges for n in edge}, edges)
    members: dict[int, list[str]] = {}
    for node in sorted(partition):
        members.setdefault(partition[node], []).append(node)
    links: dict[tuple[int, int], int] = {}
    for u, v in edges:
        pair = (partition[u], partition[v])
        links[pair] = links.get(pair, 0) + 1
    sizes = {c: len(nodes) for c, nodes in members.items()}
    flat, deep = place_clusters(sizes, links), place_clusters(sizes, links, seed=99)
    if not (flat.computed and deep.computed):
        raise RuntimeError("the clusters could not be laid out")

    # The same room as the small layout: 100 to each side, 50 in depth.
    widest = max(abs(v) for p in flat.centres.values() for v in p) + MEMBER_RADIUS
    deepest = max(abs(p[1]) for p in deep.centres.values()) + MEMBER_RADIUS
    positions: dict[str, list[float]] = {}
    for c, nodes in members.items():
        x, y = flat.centres[c]
        z = deep.centres[c][1]
        for i, node in enumerate(nodes):
            # Evenly over a sphere: even steps in height, the spiral's angle round it.
            height = 1.0 - 2.0 * (i + 0.5) / len(nodes)
            ax, ay = spiral(i, 1.0)
            ring = MEMBER_RADIUS * (1.0 - height * height) ** 0.5 / (i + 0.5) ** 0.5
            positions[node] = [
                (x + ax * ring) / widest * 100,
                (y + ay * ring) / widest * 100,
                (z + MEMBER_RADIUS * height) / deepest * 50,
            ]
    return positions


def _worker_context() -> multiprocessing.context.BaseContext:
    """The start method of the layout worker: the one in effect, but never ``fork``.

    The server has other threads by the time the first layout is submitted. A forked child
    gets their locks as they are and none of the threads that would release them, so a fork
    during another thread's import of ``numpy.random`` hung the server at start.
    """
    # allow_none, and the first of the list (the platform's default), so that asking does
    # not fix the start method for the rest of the process.
    method = multiprocessing.get_start_method(allow_none=True)
    method = method or multiprocessing.get_all_start_methods()[0]
    return multiprocessing.get_context("forkserver" if method == "fork" else method)


class LayoutPipeline3D:
    """Computes 3D force-directed layout for TV-5 topology snapshots."""

    def __init__(self, snapshot_store: "SnapshotStore3D") -> None:
        self._store = snapshot_store
        self._executor: ProcessPoolExecutor = ProcessPoolExecutor(
            max_workers=1, mp_context=_worker_context()
        )
        self._latest_window_id: str | None = None
        self._callbacks: list[Any] = []
        self._failure_callbacks: list[Any] = []
        #: The last layout failed: the newest snapshot is older than the graph.
        self.failed = False

    def add_snapshot_callback(self, callback: Any) -> None:
        self._callbacks.append(callback)

    def add_failure_callback(self, callback: Any) -> None:
        """Await *callback* (no arguments) when a layout fails."""
        self._failure_callbacks.append(callback)

    def close(self) -> None:
        """Shut down the layout process pool and wait until its worker has exited.

        Called from the serve app lifespan. It has to wait: on SIGTERM, uvicorn
        re-raises the signal once the lifespan ends, so a worker that has not been
        told to exit by then outlives the server (with the fork server and resource
        tracker, where the start method uses them). A layout still running after
        ``_CLOSE_GRACE_S`` is terminated; it writes nothing. Safe to call twice.
        """
        # Taken first: shutdown() forgets its workers, and has no public way to
        # reach one that does not finish.
        workers = list((getattr(self._executor, "_processes", None) or {}).values())
        stopper = threading.Thread(
            target=self._executor.shutdown,
            kwargs={"wait": True, "cancel_futures": True},
            name="nova-serve-layout-shutdown",
            daemon=True,
        )
        stopper.start()
        stopper.join(_CLOSE_GRACE_S)
        if stopper.is_alive():
            logger.warning(
                "TV-5 layout still running after %.1fs; terminating its process", _CLOSE_GRACE_S
            )
            for worker in workers:
                worker.terminate()
            stopper.join(_CLOSE_GRACE_S)

    async def compute_snapshot(
        self,
        edges: list[tuple[str, str]],
        node_types: dict[str, str],
        window_id: str,
    ) -> dict[str, Any]:
        """Run layout computation in process pool (non-blocking)."""
        if layout_run_counter is not None:
            layout_run_counter.inc()

        loop = asyncio.get_event_loop()
        t0 = time.monotonic()
        try:
            positions = await loop.run_in_executor(
                self._executor,
                _compute_layout_3d,
                edges,
                node_types,
            )
        except Exception as e:  # noqa: BLE001
            logger.error(f"Layout computation failed: {e}")
            self.failed = True
            for failure_cb in self._failure_callbacks:
                try:
                    await failure_cb()
                except Exception as cb_error:  # noqa: BLE001
                    logger.warning(f"Layout failure callback error: {cb_error}")
            return {}
        self.failed = False

        elapsed_s = time.monotonic() - t0
        elapsed_ms = elapsed_s * 1000
        if layout_duration_histogram is not None:
            layout_duration_histogram.observe(elapsed_s)
        logger.info(f"TV-5 layout: {len(positions)} nodes in {elapsed_ms:.0f}ms")

        snapshot: dict[str, Any] = {
            "window_id": window_id,
            "timestamp": int(time.time()),
            "node_count": len(positions),
            "edge_count": len(edges),
            "positions": positions,
            "node_types": node_types,
            "edges": [[src, dst] for src, dst in edges],
            "layout_elapsed_ms": elapsed_ms,
        }

        self._store.save(window_id, snapshot)
        self._latest_window_id = window_id

        for cb in self._callbacks:
            try:
                await cb(window_id)
            except Exception as e:  # noqa: BLE001
                logger.warning(f"Snapshot callback error: {e}")

        return snapshot

    def get_latest_window_id(self) -> str | None:
        return self._latest_window_id
