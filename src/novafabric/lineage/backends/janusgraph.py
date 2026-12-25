"""JanusGraph lineage backend — distributed graph DB (v3 tier).

Requires JanusGraph container:
    docker run -p 8182:8182 janusgraph/janusgraph:1.1.0

Integration tests gated by NOVA_INTEGRATION=1.
Install the optional extra: uv add "novafabric[janusgraph]"
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from novafabric.lineage._types import LineageEdge, node_ref_from_edge_dict
from novafabric.lineage.store import AbstractLineageStore, NodeRow

if TYPE_CHECKING:  # pragma: no cover
    # Type stubs only — not imported at runtime unless gremlinpython is present.
    pass

_MISSING = (
    "gremlinpython not installed; run: uv add gremlinpython  "
    "or: uv add 'novafabric[janusgraph]'"
)

#: Hop ceiling for :meth:`JanusGraphLineageStore.replay_chain`, the same engine
#: limit the Kuzu backend documents. Without one, a ``replayed_from`` cycle
#: (``replay_of_run_id`` is read from a capsule manifest) kept the traversal
#: looping until the Gremlin server's evaluation timeout.
_MAX_REPLAY_DEPTH = 30


#: Vertex property that keys a non-run vertex: the canonical node ref every
#: backend keys on (:func:`novafabric.lineage._types.node_ref_from_edge_dict`).
#: Run vertices keep their ``run_id`` key, so graphs written before asset and
#: artifact vertices existed are read and extended unchanged.
_REF_KEY = "node_ref"


class UnsupportedLineageNodeError(ValueError):
    """The edge names a node with no identity, which this backend refuses to store.

    Vertices are keyed by their identity: a run by its ``run_id``, an asset or
    artifact by its canonical ref. An endpoint whose identity is empty (a run
    without a ``run_id``, an asset without an ``asset_ref``, an artifact
    without a path) would be stored under an empty key, and every such node in
    the graph would become one vertex that provenance walks through from one
    run to unrelated ones. That is how asset endpoints were stored before they
    had vertices of their own, as runs with ``run_id == ""``.
    """


def _vertex_key(node: dict[str, object], side: str) -> tuple[str, str]:
    """``(kind, key)`` for an edge endpoint, or raise :class:`UnsupportedLineageNodeError`.

    An endpoint with no ``kind`` is a run, as the earliest callers wrote it.
    The key is the ``run_id`` for a run, else the canonical node ref.
    """
    kind = node.get("kind", "run")
    if not isinstance(kind, str) or not kind:
        raise UnsupportedLineageNodeError(
            f"JanusGraphLineageStore: the edge's {side} has no usable kind ({kind!r})"
        )
    if kind == "run":
        run_id = node.get("run_id")
        if not isinstance(run_id, str) or not run_id:
            raise UnsupportedLineageNodeError(
                f"JanusGraphLineageStore: the edge's {side} is a run without a run_id"
            )
        return kind, run_id
    if kind == "asset":
        asset_ref = node.get("asset_ref")
        if not isinstance(asset_ref, str) or not asset_ref:
            raise UnsupportedLineageNodeError(
                f"JanusGraphLineageStore: the edge's {side} is an asset without an asset_ref"
            )
    elif kind == "artifact":
        artifact_ref = node.get("artifact_ref")
        path = artifact_ref.get("path") if isinstance(artifact_ref, dict) else None
        if not isinstance(path, str) or not path:
            raise UnsupportedLineageNodeError(
                f"JanusGraphLineageStore: the edge's {side} is an artifact without a path"
            )
    return kind, node_ref_from_edge_dict(dict(node))


def _match(traversal: Any, kind: str, key: str) -> Any:
    """Narrow *traversal* (``g.V()`` or ``__.V()``) to the vertex for ``(kind, key)``."""
    if kind == "run":
        return traversal.has("run_id", key)
    return traversal.has(kind, _REF_KEY, key)


def _ref(anonymous: Any) -> Any:
    """The ref a result row shows: ``node_ref``, else ``run_id`` (run vertices)."""
    return anonymous.coalesce(anonymous.values(_REF_KEY), anonymous.values("run_id"))


class JanusGraphLineageStore(AbstractLineageStore):
    """JanusGraph distributed backend using Gremlin Python (v3 tier).

    Connection is deferred (lazy) — the actual Gremlin WebSocket is not
    opened until the first operation, so instantiation is always cheap.

    Requires JanusGraph container running at *gremlin_endpoint*:
        docker run -p 8182:8182 janusgraph/janusgraph:1.1.0

    Integration tests gated by NOVA_INTEGRATION=1.
    """

    def __init__(
        self,
        gremlin_endpoint: str = "ws://localhost:8182/gremlin",
        site_id: str = "local",
    ) -> None:
        # Eager import-check so callers get a clear error immediately.
        try:
            import gremlin_python  # noqa: F401
        except ImportError as exc:
            raise ImportError(_MISSING) from exc

        self._endpoint = gremlin_endpoint
        self._site_id = site_id
        self._g: Any = None
        self._conn: Any = None

    # ------------------------------------------------------------------
    # Connection management
    # ------------------------------------------------------------------

    def _connect(self, **transport: Any) -> None:
        """Open the Gremlin WebSocket connection (idempotent).

        *transport* goes to the driver's transport, such as ``read_timeout``.
        """
        if self._g is not None:
            return
        from gremlin_python.driver import serializer
        from gremlin_python.driver.driver_remote_connection import (
            DriverRemoteConnection,
        )
        from gremlin_python.process.anonymous_traversal import (
            traversal,
        )

        # GraphSON v3, not the default GraphBinary: JanusGraph returns a custom
        # vertex-id type (RelationIdentifier) that the GraphBinary deserializer
        # cannot decode (`KeyError: DataType.custom`). GraphSON round-trips it.
        self._conn = DriverRemoteConnection(
            self._endpoint, "g",
            message_serializer=serializer.GraphSONSerializersV3d0(),
            **transport,
        )
        self._g = traversal().withRemote(self._conn)

    def close(self) -> None:
        """Close the Gremlin connection gracefully."""
        if self._conn is not None:
            try:
                self._conn.close()
            finally:
                self._conn = None
                self._g = None

    # ------------------------------------------------------------------
    # AbstractLineageStore interface
    # ------------------------------------------------------------------

    def insert(self, edge: LineageEdge) -> None:
        """Persist *edge* (and its implied vertices) idempotently.

        Upserts both endpoint vertices, then adds a directed edge with the
        correct *edge_type* label.  Vertex upsert uses Gremlin's
        ``fold/coalesce/unfold`` idiom for safe concurrent writes.

        A run vertex (label ``run``) is keyed by ``run_id``; an asset, artifact
        or other node is a vertex labelled with its kind and keyed by its
        canonical ref in ``node_ref``, the identity every other backend uses.

        Raises:
            UnsupportedLineageNodeError: an endpoint has no identity (a run
                without a ``run_id``, an asset without an ``asset_ref``, an
                artifact without a path). Nothing is written, and no
                connection is opened.
        """
        src_kind, src_key = _vertex_key(edge.source, "source")
        tgt_kind, tgt_key = _vertex_key(edge.target, "target")
        self._connect()
        from gremlin_python.process.graph_traversal import (
            __ as AnonymousT,
        )

        g = self._g

        for kind, key in ((src_kind, src_key), (tgt_kind, tgt_key)):
            new_vertex = AnonymousT.addV(kind)
            if kind == "run":
                new_vertex = new_vertex.property("run_id", key)
            else:
                new_vertex = new_vertex.property(_REF_KEY, key)
            (
                _match(g.V(), kind, key)
                .fold()
                .coalesce(
                    AnonymousT.unfold(),
                    new_vertex.property("site_id", self._site_id),
                )
                .next()
            )

        # addE always appends, so look for this edge_id first. `is not True`:
        # only a definite hit skips the write.
        existing = (
            _match(g.V(), src_kind, src_key)
            .outE(edge.edge_type)
            .has("edge_id", edge.edge_id)
            .hasNext()
        )
        if existing is True:
            return

        # Add directed edge with the edge_type as label.
        (
            _match(g.V(), src_kind, src_key)
            .addE(edge.edge_type)
            .to(_match(AnonymousT.V(), tgt_kind, tgt_key))
            .property("edge_id", edge.edge_id)
            .property("capsule_run_id", edge.capsule_run_id)
            .next()
        )

    def provenance(self, run_id: str, depth: int) -> list[NodeRow]:
        """Return nodes reachable *forward* from *run_id* up to *depth* hops."""
        self._connect()
        from gremlin_python.process.graph_traversal import (
            __ as AnonymousT,
        )

        # `.emit()` is required: without it `repeat(out()).times(depth)` returns
        # only the vertices at *exactly* depth hops, not every node within depth
        # (SQLite/Postgres/AGE return all within-depth). emit() after the step
        # collects each hop 1..depth, excluding the start vertex.
        results: list[Any] = (
            self._g.V()
            .has("run_id", run_id)
            .repeat(AnonymousT.out())
            .emit()
            .times(depth)
            .dedup()
            .project("node_id", "kind", "ref")
            .by(_ref(AnonymousT))
            .by(AnonymousT.label())
            .by(_ref(AnonymousT))
            .toList()
        )
        return [dict(r) for r in results]

    def blast_radius(self, run_id: str, max_depth: int) -> list[NodeRow]:
        """Return upstream nodes that could have influenced *run_id*."""
        self._connect()
        from gremlin_python.process.graph_traversal import (
            __ as AnonymousT,
        )

        results: list[Any] = (
            self._g.V()
            .has("run_id", run_id)
            .repeat(AnonymousT.in_())
            .emit()
            .times(max_depth)
            .dedup()
            .project("node_id", "kind", "ref")
            .by(_ref(AnonymousT))
            .by(AnonymousT.label())
            .by(_ref(AnonymousT))
            .toList()
        )
        return [dict(r) for r in results]

    def replay_chain(self, run_id: str) -> list[NodeRow]:
        """Return nodes linked via *replayed_from* edges anchored at *run_id*.

        Bounded at :data:`_MAX_REPLAY_DEPTH` hops, and ``simplePath()`` stops a
        traverser that returns to a vertex it has visited, so a cycle ends and
        the start run is never reported as its own ancestor.
        """
        self._connect()
        from gremlin_python.process.graph_traversal import (
            __ as AnonymousT,
        )

        results: list[Any] = (
            self._g.V()
            .has("run_id", run_id)
            .repeat(AnonymousT.out("replayed_from").simplePath())
            .emit()
            .times(_MAX_REPLAY_DEPTH)
            .dedup()
            .project("node_id", "kind", "ref")
            .by(_ref(AnonymousT))
            .by(AnonymousT.label())
            .by(_ref(AnonymousT))
            .toList()
        )
        return [dict(r) for r in results]
