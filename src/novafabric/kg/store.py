"""Capsule Knowledge Graph store backed by KuzuDB.

SEPARATE from the lineage KuzuDB instance.

Spike result (2026-05-17): KuzuDB MERGE is atomic with threading.Lock —
10,000/10,000 updates preserved at 5K increments × 2 threads.  The single
write lock wraps ALL KuzuDB write calls.

Schema note (v1.2): representative_capsule_ids is stored as a STRING scalar
containing a comma-separated list of capsule IDs (KuzuDB 0.11.x does not
support STRING[] in rel tables).  The GCounter exposes the most recent ID
via ``representative_capsule_id`` for edge upserts.
"""
from __future__ import annotations

import logging
import os
import threading
import weakref
from collections.abc import Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from novafabric._sqlite_util import refuse_database_in_sealed_capsule
from novafabric.kg.close_crashes import forget_close_crashes
from novafabric.kg.ingest_tracker import forget_tracked_capsules

logger = logging.getLogger(__name__)

#: In Kuzu's message when another process holds the store: transient, not damage.
LOCKED_MESSAGE = "Could not set lock"


class StoreAlreadyOpenError(RuntimeError):
    """This process already holds the store open. Close that one first."""


#: The open store of each file. Kuzu's own lock is for other processes only, and two
#: stores on one file in one process damage it: a process that later opens it once can
#: be killed while closing it. Weak, because a dropped store is closed by Kuzu.
_open_stores: dict[str, weakref.ref[KGStore]] = {}
_open_stores_lock = threading.Lock()

# Prometheus metrics — optional at runtime (prometheus_client is a dev dep).
#
# Registration must be idempotent.  A ``prometheus_client`` collector name may
# only be registered once per process, so a *second* import of this module —
# after a reload, after ``del sys.modules[...]``, or via a second import path —
# raised ``ValueError: Duplicate timeseries``.  The old blanket ``except`` then
# set all four metrics to ``None``, permanently and silently disabling KG
# observability for the rest of the process.  Reuse whatever is already
# registered instead, and say so when metrics really are unavailable.
def _register(factory: Any, name: str, doc: str, labels: list[str] | None = None) -> Any:
    """Create a collector, or return the one already registered under ``name``."""
    try:
        return factory(name, doc, labels) if labels else factory(name, doc)
    except ValueError:
        from prometheus_client import REGISTRY  # noqa: PLC0415

        existing = REGISTRY._names_to_collectors.get(name)
        if existing is None:
            # Counters register their sample names, not the collector name.
            existing = REGISTRY._names_to_collectors.get(name.removesuffix("_total"))
        if existing is None:
            logger.warning("KG metric %s could not be registered or resolved", name)
        return existing


try:
    from prometheus_client import Counter as _PCounter
    from prometheus_client import Gauge as _PGauge

    _kg_node_merge_total = _register(
        _PCounter,
        "novafabric_kg_node_merge_total",
        "Total KG node MERGE upserts by node type",
        ["node_type"],
    )
    _kg_edge_upsert_total = _register(
        _PCounter,
        "novafabric_kg_edge_upsert_total",
        "Total KG edge upserts (CRDT G-counter writes) by edge type",
        ["edge_type"],
    )
    _kg_crdt_merge_total = _register(
        _PCounter,
        "novafabric_kg_crdt_merge_total",
        "KG CRDT merges where an existing edge call_count was incremented",
        ["edge_type"],
    )
    _kg_node_count = _register(
        _PGauge,
        "novafabric_kg_node_count",
        "Current total KG node count across all node types",
    )
except ImportError:  # prometheus_client not installed — metrics are optional
    logger.debug("prometheus_client unavailable; KG metrics disabled")
    _kg_node_merge_total = None
    _kg_edge_upsert_total = None
    _kg_crdt_merge_total = None
    _kg_node_count = None

@dataclass(frozen=True)
class KGMetrics:
    """The four Prometheus collectors one :class:`KGStore` reports to.

    Every field is optional: ``None`` means "do not record". A store built
    without an explicit ``metrics`` argument reports to the process-wide
    collectors registered at import time (the ``/metrics`` scrape surface).
    Passing :meth:`for_registry` instead binds a store to a private
    ``CollectorRegistry`` so its counters cannot be moved by any other store
    in the process — the isolation the KG metric tests rely on (BL-061).
    """

    node_merge_total: Any = None
    edge_upsert_total: Any = None
    crdt_merge_total: Any = None
    node_count: Any = None

    @classmethod
    def process_default(cls) -> KGMetrics:
        """Collectors registered on the default ``REGISTRY`` at import time."""
        return cls(
            node_merge_total=_kg_node_merge_total,
            edge_upsert_total=_kg_edge_upsert_total,
            crdt_merge_total=_kg_crdt_merge_total,
            node_count=_kg_node_count,
        )

    @classmethod
    def for_registry(cls, registry: Any) -> KGMetrics:
        """Fresh collectors registered on ``registry`` (a ``CollectorRegistry``).

        Raises:
            ImportError: ``prometheus_client`` is not installed.
            ValueError: ``registry`` already holds collectors with these names.
        """
        from prometheus_client import Counter, Gauge  # noqa: PLC0415

        return cls(
            node_merge_total=Counter(
                "novafabric_kg_node_merge_total",
                "Total KG node MERGE upserts by node type",
                ["node_type"],
                registry=registry,
            ),
            edge_upsert_total=Counter(
                "novafabric_kg_edge_upsert_total",
                "Total KG edge upserts (CRDT G-counter writes) by edge type",
                ["edge_type"],
                registry=registry,
            ),
            crdt_merge_total=Counter(
                "novafabric_kg_crdt_merge_total",
                "KG CRDT merges where an existing edge call_count was incremented",
                ["edge_type"],
                registry=registry,
            ),
            node_count=Gauge(
                "novafabric_kg_node_count",
                "Current total KG node count across all node types",
                registry=registry,
            ),
        )


SCHEMA_DDL: list[str] = [
    (
        "CREATE NODE TABLE IF NOT EXISTS Agent "
        "(id STRING PRIMARY KEY, name STRING, last_seen TIMESTAMP)"
    ),
    (
        "CREATE NODE TABLE IF NOT EXISTS Model "
        "(id STRING PRIMARY KEY, provider STRING, canonical_name STRING, last_seen TIMESTAMP)"
    ),
    (
        "CREATE NODE TABLE IF NOT EXISTS Tool "
        "(id STRING PRIMARY KEY, name STRING, last_seen TIMESTAMP)"
    ),
    (
        "CREATE NODE TABLE IF NOT EXISTS InferenceEndpoint "
        "(id STRING PRIMARY KEY, url STRING, last_seen TIMESTAMP)"
    ),
    (
        "CREATE NODE TABLE IF NOT EXISTS MCPServer "
        "(id STRING PRIMARY KEY, name STRING, last_seen TIMESTAMP)"
    ),
    # What one capsule added to one edge (id = "<REL>|<src>|<dst>|<capsule>"), so a
    # re-ingest of that capsule replaces its contribution instead of adding it again.
    (
        "CREATE NODE TABLE IF NOT EXISTS EdgeContribution "
        "(id STRING PRIMARY KEY, call_count INT64, verified_count INT64)"
    ),
    # representative_capsule_ids: comma-separated list stored as STRING scalar.
    # KuzuDB 0.11.x does not support STRING[] on rel tables; upgrading to STRING[]
    # is tracked as a schema migration for KuzuDB ≥0.13 (OQ-031).
    (
        "CREATE REL TABLE IF NOT EXISTS CALLS ("
        "FROM Agent TO Model, "
        "call_count INT64, "
        "verified_count INT64, "
        "confidence DOUBLE, "
        "last_seen TIMESTAMP, "
        "representative_capsule_ids STRING"
        ")"
    ),
    (
        "CREATE REL TABLE IF NOT EXISTS USES_TOOL ("
        "FROM Agent TO Tool, "
        "call_count INT64, "
        "verified_count INT64, "
        "confidence DOUBLE, "
        "last_seen TIMESTAMP, "
        "representative_capsule_ids STRING"
        ")"
    ),
    (
        "CREATE REL TABLE IF NOT EXISTS ROUTES_TO ("
        "FROM Agent TO InferenceEndpoint, "
        "call_count INT64, "
        "verified_count INT64, "
        "confidence DOUBLE, "
        "last_seen TIMESTAMP, "
        "representative_capsule_ids STRING"
        ")"
    ),
    # SERVED_BY: Tool → MCPServer membership edge.
    # call_count = number of times this tool was invoked through this MCP server.
    (
        "CREATE REL TABLE IF NOT EXISTS SERVED_BY ("
        "FROM Tool TO MCPServer, "
        "call_count INT64, "
        "verified_count INT64, "
        "confidence DOUBLE, "
        "last_seen TIMESTAMP, "
        "representative_capsule_ids STRING"
        ")"
    ),
    # USES_SERVER: the MCP servers this agent's own calls named. A Tool is keyed by
    # its bare name, so the path through SERVED_BY also reaches other agents' servers.
    (
        "CREATE REL TABLE IF NOT EXISTS USES_SERVER ("
        "FROM Agent TO MCPServer, "
        "call_count INT64, "
        "verified_count INT64, "
        "confidence DOUBLE, "
        "last_seen TIMESTAMP, "
        "representative_capsule_ids STRING"
        ")"
    ),
    # ATTRIBUTED_TOOL: how many of an agent's USES_TOOL calls were ingested with
    # USES_SERVER recorded. The rest predate it, and their server can only be guessed.
    (
        "CREATE REL TABLE IF NOT EXISTS ATTRIBUTED_TOOL ("
        "FROM Agent TO Tool, "
        "call_count INT64, "
        "verified_count INT64, "
        "confidence DOUBLE, "
        "last_seen TIMESTAMP, "
        "representative_capsule_ids STRING"
        ")"
    ),
]


def _open_database(
    kuzu: Any, db_path: Path, *, read_only: bool, never_write: bool = False
) -> Any:
    """Open the Kuzu database, read-only if asked and the library allows it.

    Kuzu checkpoints a store opened for writing when it closes it, so a read
    that opens for writing also rewrites the store, and fails with it if that
    checkpoint fails. With *never_write* a store that cannot be opened read-only is
    not opened at all.
    """
    str(db_path).encode("utf-8")  # kuzu reports a name it cannot take as a TypeError
    if never_write:
        return kuzu.Database(str(db_path), read_only=True)
    if read_only and db_path.is_file():
        try:
            return kuzu.Database(str(db_path), read_only=True)
        except RuntimeError as exc:
            if LOCKED_MESSAGE in str(exc):
                raise
            logger.warning(
                "KG store %s cannot be opened read-only, opening for writing: %s",
                db_path,
                exc,
            )
    return kuzu.Database(str(db_path))


class _TakeBackError(Exception):
    """Ends the transaction of :meth:`KGStore.check_writable`."""


class KGStore:
    """KuzuDB-backed capsule knowledge graph.

    Thread-safe: uses a single threading.Lock for all write operations.
    Read queries may be issued concurrently (KuzuDB MVCC handles reads).

    Invariant: All public *write* methods acquire ``_write_lock`` before
    issuing any Cypher statement.  Internal ``_merge_*`` helpers assume the
    lock is already held by the caller.
    """

    def __init__(
        self,
        db_path: str | Path,
        *,
        metrics: KGMetrics | None = None,
        read_only: bool = False,
        never_write: bool = False,
    ) -> None:
        """Open the store at *db_path*, creating it if absent.

        Pass ``read_only=True`` when no write method will be called: an existing
        store is then left unchanged. With ``never_write`` an absent store is not
        created, and one that only a writer could open is refused.

        Raises:
            FileNotFoundError: ``never_write`` and there is no store file.
            StoreAlreadyOpenError: this process has the store open already.
        """
        try:
            import kuzu as _kuzu
        except ImportError as exc:
            raise ImportError(
                "kuzu is required for KGStore.  "
                "Install with: pip install 'novafabric[scale-kg]'"
            ) from exc

        self.db_path = Path(db_path)
        if never_write and not self.db_path.is_file():
            raise FileNotFoundError("there is no knowledge-graph store file")
        refuse_database_in_sealed_capsule(self.db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        # Before the store exists, so a failure here is retried on the next open.
        if str(db_path) != ":memory:" and not self.db_path.exists():
            forget_tracked_capsules(self.db_path)
            forget_close_crashes(self.db_path)

        self._claim(None if str(db_path) == ":memory:" else os.path.realpath(self.db_path))
        try:
            self._db = _open_database(
                _kuzu, self.db_path, read_only=read_only, never_write=never_write
            )
            self._conn = _kuzu.Connection(self._db)
        except BaseException:
            self._release()
            raise
        self._write_lock = threading.Lock()
        self._initialized = False
        self._metrics = metrics if metrics is not None else KGMetrics.process_default()

    def _claim(self, file: str | None) -> None:
        """Make this the process's one open store on *file* (``None``: in memory)."""
        self._file = file
        if file is None:
            return
        with _open_stores_lock:
            held = _open_stores.get(file)
            if held is not None and held() is not None:
                raise StoreAlreadyOpenError(
                    f"the knowledge-graph store {file} is already open in this process; "
                    "close it before opening it again"
                )
            _open_stores[file] = weakref.ref(self)

    def _release(self) -> None:
        if self._file is None:
            return
        with _open_stores_lock:
            held = _open_stores.get(self._file)
            if held is not None and held() is self:
                del _open_stores[self._file]

    def close(self) -> None:
        """Close the connection, then the database. Safe to call twice."""
        with self._write_lock:
            self._conn.close()
            self._db.close()
            self._release()

    # ------------------------------------------------------------------
    # Schema
    # ------------------------------------------------------------------

    def init_schema(self) -> None:
        """Apply schema DDL.  Idempotent (all statements use IF NOT EXISTS)."""
        with self._write_lock:
            for ddl in SCHEMA_DDL:
                self._conn.execute(ddl)
        self._initialized = True
        logger.info("KG schema initialised at %s", self.db_path)

    @contextmanager
    def transaction(self) -> Iterator[None]:
        """Keep all that is written inside, or none of it.

        Also after a crash: the store's log gets nothing before the commit. Only for a
        store that one thread writes to. Raises RuntimeError if the commit fails, as it
        does after a write inside failed.
        """
        with self._write_lock:
            self._conn.execute("BEGIN TRANSACTION")
        try:
            yield
        except BaseException:
            with self._write_lock, suppress(RuntimeError):  # Kuzu may have done it already
                self._conn.execute("ROLLBACK")
            raise
        with self._write_lock:
            self._conn.execute("COMMIT")

    def check_writable(self) -> None:
        """Write an edge and take it back. Raises if the store cannot take one."""
        self.init_schema()
        with suppress(_TakeBackError), self.transaction():
            self.upsert_calls_edge("nova-check", "nova-check", 1, 0, 0.0, "")
            raise _TakeBackError

    # ------------------------------------------------------------------
    # Internal helpers (lock must be held by caller)
    # ------------------------------------------------------------------

    def _merge_agent(self, agent_id: str, name: str = "") -> None:
        """MERGE Agent node — caller must hold _write_lock.

        An empty *name* (an edge upsert) leaves the stored name as it is.
        """
        self._conn.execute(
            "MERGE (a:Agent {id: $id}) "
            "ON MATCH SET a.last_seen = current_timestamp(), "
            "a.name = CASE WHEN $name = '' THEN a.name ELSE $name END "
            "ON CREATE SET a.name = $name, a.last_seen = current_timestamp()",
            {"id": agent_id, "name": name},
        )
        if self._metrics.node_merge_total is not None:
            self._metrics.node_merge_total.labels(node_type="Agent").inc()

    def _merge_model(
        self, model_id: str, provider: str = "", canonical_name: str = ""
    ) -> None:
        """MERGE Model node — caller must hold _write_lock."""
        self._conn.execute(
            "MERGE (m:Model {id: $id}) "
            "ON MATCH SET m.last_seen = current_timestamp() "
            "ON CREATE SET m.provider = $provider, m.canonical_name = $canonical, "
            "m.last_seen = current_timestamp()",
            {"id": model_id, "provider": provider, "canonical": canonical_name},
        )
        if self._metrics.node_merge_total is not None:
            self._metrics.node_merge_total.labels(node_type="Model").inc()

    def _merge_tool(self, tool_id: str, name: str = "") -> None:
        """MERGE Tool node — caller must hold _write_lock."""
        self._conn.execute(
            "MERGE (t:Tool {id: $id}) "
            "ON MATCH SET t.last_seen = current_timestamp() "
            "ON CREATE SET t.name = $name, t.last_seen = current_timestamp()",
            {"id": tool_id, "name": name},
        )
        if self._metrics.node_merge_total is not None:
            self._metrics.node_merge_total.labels(node_type="Tool").inc()

    def _merge_endpoint(self, endpoint_id: str, url: str = "") -> None:
        """MERGE InferenceEndpoint node — caller must hold _write_lock."""
        self._conn.execute(
            "MERGE (e:InferenceEndpoint {id: $id}) "
            "ON MATCH SET e.last_seen = current_timestamp() "
            "ON CREATE SET e.url = $url, e.last_seen = current_timestamp()",
            {"id": endpoint_id, "url": url},
        )
        if self._metrics.node_merge_total is not None:
            self._metrics.node_merge_total.labels(node_type="InferenceEndpoint").inc()

    def _merge_mcp_server(self, server_id: str, name: str = "") -> None:
        """MERGE MCPServer node — caller must hold _write_lock.

        An empty *name* leaves the stored name as it is; a new node without one
        is named by its id.
        """
        self._conn.execute(
            "MERGE (s:MCPServer {id: $id}) "
            "ON MATCH SET s.last_seen = current_timestamp(), "
            "s.name = CASE WHEN $name = '' THEN s.name ELSE $name END "
            "ON CREATE SET s.name = $initial, s.last_seen = current_timestamp()",
            {"id": server_id, "name": name, "initial": name or server_id},
        )
        if self._metrics.node_merge_total is not None:
            self._metrics.node_merge_total.labels(node_type="MCPServer").inc()

    # ------------------------------------------------------------------
    # Public node merge helpers (acquire lock internally)
    # ------------------------------------------------------------------

    def merge_agent(self, agent_id: str, name: str = "") -> None:
        """Upsert an Agent node."""
        with self._write_lock:
            self._merge_agent(agent_id, name)

    def merge_model(
        self, model_id: str, provider: str = "", canonical_name: str = ""
    ) -> None:
        """Upsert a Model node."""
        with self._write_lock:
            self._merge_model(model_id, provider, canonical_name)

    def merge_tool(self, tool_id: str, name: str = "") -> None:
        """Upsert a Tool node."""
        with self._write_lock:
            self._merge_tool(tool_id, name)

    def merge_endpoint(self, endpoint_id: str, url: str = "") -> None:
        """Upsert an InferenceEndpoint node."""
        with self._write_lock:
            self._merge_endpoint(endpoint_id, url)

    def merge_mcp_server(self, server_id: str, name: str = "") -> None:
        """Upsert an MCPServer node."""
        with self._write_lock:
            self._merge_mcp_server(server_id, name)

    # ------------------------------------------------------------------
    # Internal edge helpers (lock must be held by caller)
    # ------------------------------------------------------------------

    @staticmethod
    def _compute_confidence(new_vc: int, new_cc: int) -> float:
        """Return verified_count / call_count, or 0.0 if call_count is zero."""
        return new_vc / new_cc if new_cc > 0 else 0.0

    def _upsert_edge_generic(
        self,
        src_id: str,
        dst_id: str,
        rel_table: str,
        src_label: str,
        dst_label: str,
        delta_cc: int,
        delta_vc: int,
        capsule_id: str,
        contribution_key: str | None = None,
    ) -> None:
        """Read-then-write edge upsert.

        With *contribution_key*, ``delta_cc``/``delta_vc`` are that key's whole
        contribution to the edge: what the key contributed before is subtracted
        and the new contribution recorded, so the same capsule ingested twice
        counts once. Without it the deltas are added (a cross-capsule stream).

        KuzuDB 0.11.3 does not support mixed-type arithmetic (e.g. SERIAL*DOUBLE)
        inside Cypher SET clauses when parameters are involved.  We therefore:

        1. MERGE to ensure the edge exists (ON CREATE initialises to zeros).
        2. Read the current counts into Python.
        3. Compute the new totals and confidence in Python.
        4. Write the new values back with a plain SET.

        All three steps execute under the same caller-held _write_lock.
        """
        # Step 1 — ensure edge exists
        self._conn.execute(
            f"MATCH (s:{src_label} {{id: $src}}), (d:{dst_label} {{id: $dst}}) "
            f"MERGE (s)-[e:{rel_table}]->(d) "
            f"ON CREATE SET e.call_count = 0, e.verified_count = 0, "
            f"  e.confidence = 0.0, e.last_seen = current_timestamp(), "
            f"  e.representative_capsule_ids = ''",
            {"src": src_id, "dst": dst_id},
        )
        # Step 2 — read current counts
        read_res: Any = self._conn.execute(
            f"MATCH (s:{src_label} {{id: $src}})-[e:{rel_table}]->(d:{dst_label} {{id: $dst}}) "
            f"RETURN e.call_count, e.verified_count, e.representative_capsule_ids",
            {"src": src_id, "dst": dst_id},
        )
        row: Any = read_res.get_next()
        old_cc: int = int(row[0])
        old_vc: int = int(row[1])
        existing_ids: str = str(row[2]) if row[2] else ""
        is_existing_edge = old_cc > 0
        # Step 3 — compute new totals in Python
        prev_cc, prev_vc = (
            self._swap_contribution(
                f"{rel_table}|{src_id}|{dst_id}|{contribution_key}", delta_cc, delta_vc
            )
            if contribution_key
            else (0, 0)
        )
        new_cc = max(old_cc - prev_cc, 0) + delta_cc
        new_vc = min(max(old_vc - prev_vc, 0) + delta_vc, new_cc)
        new_conf = self._compute_confidence(new_vc, new_cc)
        # Merge capsule IDs — keep up to 10 unique IDs, newest first
        existing_list = [x for x in existing_ids.split(",") if x] if existing_ids else []
        if capsule_id and capsule_id not in existing_list:
            existing_list.insert(0, capsule_id)
        new_ids = ",".join(existing_list[:10])
        # Step 4 — write back
        self._conn.execute(
            f"MATCH (s:{src_label} {{id: $src}})-[e:{rel_table}]->(d:{dst_label} {{id: $dst}}) "
            f"SET e.call_count = $cc, e.verified_count = $vc, e.confidence = $conf, "
            f"  e.last_seen = current_timestamp(), e.representative_capsule_ids = $cids",
            {
                "src": src_id,
                "dst": dst_id,
                "cc": new_cc,
                "vc": new_vc,
                "conf": new_conf,
                "cids": new_ids,
            },
        )
        if self._metrics.edge_upsert_total is not None:
            self._metrics.edge_upsert_total.labels(edge_type=rel_table).inc()
        if is_existing_edge and self._metrics.crdt_merge_total is not None:
            self._metrics.crdt_merge_total.labels(edge_type=rel_table).inc()

    def _swap_contribution(self, key: str, call_count: int, verified_count: int) -> tuple[int, int]:
        """Record *key*'s new contribution; return its previous one (0, 0 if none).

        Caller must hold _write_lock.
        """
        self._conn.execute(
            "MERGE (c:EdgeContribution {id: $id}) "
            "ON CREATE SET c.call_count = 0, c.verified_count = 0",
            {"id": key},
        )
        res: Any = self._conn.execute(
            "MATCH (c:EdgeContribution {id: $id}) RETURN c.call_count, c.verified_count",
            {"id": key},
        )
        row: Any = res.get_next()
        self._conn.execute(
            "MATCH (c:EdgeContribution {id: $id}) SET c.call_count = $cc, c.verified_count = $vc",
            {"id": key, "cc": call_count, "vc": verified_count},
        )
        return int(row[0] or 0), int(row[1] or 0)

    # ------------------------------------------------------------------
    # Edge upserts (acquire lock, call internal helpers inside same lock)
    # ------------------------------------------------------------------

    def upsert_calls_edge(
        self,
        agent_id: str,
        model_id: str,
        call_count: int,
        verified_count: int,
        confidence: float,
        capsule_id: str,
        provider: str = "",
        canonical_name: str = "",
        contribution_key: str | None = None,
    ) -> None:
        """Upsert a CALLS edge with accumulated counts.  Thread-safe."""
        with self._write_lock:
            self._merge_agent(agent_id)
            self._merge_model(model_id, provider=provider, canonical_name=canonical_name)
            self._upsert_edge_generic(
                src_id=agent_id,
                dst_id=model_id,
                rel_table="CALLS",
                src_label="Agent",
                dst_label="Model",
                delta_cc=call_count,
                delta_vc=verified_count,
                capsule_id=capsule_id,
                contribution_key=contribution_key,
            )

    def upsert_uses_tool_edge(
        self,
        agent_id: str,
        tool_id: str,
        call_count: int,
        verified_count: int,
        confidence: float,
        capsule_id: str,
        tool_name: str = "",
        contribution_key: str | None = None,
    ) -> None:
        """Upsert a USES_TOOL edge with accumulated counts.  Thread-safe."""
        with self._write_lock:
            self._merge_agent(agent_id)
            self._merge_tool(tool_id, name=tool_name)
            self._upsert_edge_generic(
                src_id=agent_id,
                dst_id=tool_id,
                rel_table="USES_TOOL",
                src_label="Agent",
                dst_label="Tool",
                delta_cc=call_count,
                delta_vc=verified_count,
                capsule_id=capsule_id,
                contribution_key=contribution_key,
            )

    def upsert_routes_to_edge(
        self,
        agent_id: str,
        endpoint_id: str,
        call_count: int,
        verified_count: int,
        confidence: float,
        capsule_id: str,
        url: str = "",
        contribution_key: str | None = None,
    ) -> None:
        """Upsert a ROUTES_TO edge with accumulated counts.  Thread-safe."""
        with self._write_lock:
            self._merge_agent(agent_id)
            self._merge_endpoint(endpoint_id, url=url)
            self._upsert_edge_generic(
                src_id=agent_id,
                dst_id=endpoint_id,
                rel_table="ROUTES_TO",
                src_label="Agent",
                dst_label="InferenceEndpoint",
                delta_cc=call_count,
                delta_vc=verified_count,
                capsule_id=capsule_id,
                contribution_key=contribution_key,
            )

    def upsert_served_by_edge(
        self,
        tool_id: str,
        server_id: str,
        call_count: int,
        verified_count: int,
        confidence: float,
        capsule_id: str,
        server_name: str = "",
        contribution_key: str | None = None,
    ) -> None:
        """Upsert a SERVED_BY edge (Tool → MCPServer) with accumulated counts.  Thread-safe."""
        with self._write_lock:
            self._merge_tool(tool_id)
            self._merge_mcp_server(server_id, name=server_name)
            self._upsert_edge_generic(
                src_id=tool_id,
                dst_id=server_id,
                rel_table="SERVED_BY",
                src_label="Tool",
                dst_label="MCPServer",
                delta_cc=call_count,
                delta_vc=verified_count,
                capsule_id=capsule_id,
                contribution_key=contribution_key,
            )

    def upsert_uses_server_edge(
        self,
        agent_id: str,
        server_id: str,
        call_count: int,
        verified_count: int,
        capsule_id: str,
        contribution_key: str | None = None,
    ) -> None:
        """Upsert a USES_SERVER edge (Agent → MCPServer).  Thread-safe."""
        with self._write_lock:
            self._merge_agent(agent_id)
            self._merge_mcp_server(server_id)
            self._upsert_edge_generic(
                src_id=agent_id,
                dst_id=server_id,
                rel_table="USES_SERVER",
                src_label="Agent",
                dst_label="MCPServer",
                delta_cc=call_count,
                delta_vc=verified_count,
                capsule_id=capsule_id,
                contribution_key=contribution_key,
            )

    def upsert_attributed_tool_edge(
        self,
        agent_id: str,
        tool_id: str,
        call_count: int,
        verified_count: int,
        capsule_id: str,
        contribution_key: str | None = None,
    ) -> None:
        """Upsert an ATTRIBUTED_TOOL edge (Agent → Tool).  Thread-safe."""
        with self._write_lock:
            self._merge_agent(agent_id)
            self._merge_tool(tool_id)
            self._upsert_edge_generic(
                src_id=agent_id,
                dst_id=tool_id,
                rel_table="ATTRIBUTED_TOOL",
                src_label="Agent",
                dst_label="Tool",
                delta_cc=call_count,
                delta_vc=verified_count,
                capsule_id=capsule_id,
                contribution_key=contribution_key,
            )

    # ------------------------------------------------------------------
    # Erasure
    # ------------------------------------------------------------------

    def forget_run(self, keys: list[str]) -> None:
        """Remove what the purged capsule identities *keys* put in the graph.

        Each key's recorded contribution is subtracted from its edge and the
        key leaves the edge's representative ids. An edge that this leaves with
        no calls is deleted, then each of its nodes that no edge uses any more.
        Counts added without a key (NATS, older ingests) stay, with their edges.
        All of it is one transaction: a failure changes nothing.
        """
        with self._write_lock:
            tables = self._rows("CALL show_tables() WHERE type = 'REL' RETURN name")
            self._conn.execute("BEGIN TRANSACTION")
            try:
                self._forget(keys, [str(row[0]) for row in tables])
            except BaseException:
                with suppress(RuntimeError):  # Kuzu may have rolled back already
                    self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    def _forget(self, keys: list[str], rels: list[str]) -> None:
        """The body of :meth:`forget_run`; the lock and a transaction are held."""
        # "<REL>|<src>|<dst>" -> what the keys contributed to that edge.
        mine: dict[str, list[tuple[str, int, int]]] = {}
        for key in set(keys):
            for row in self._rows(
                "MATCH (c:EdgeContribution) WHERE ends_with(c.id, $suffix) "
                "RETURN c.id, c.call_count, c.verified_count",
                {"suffix": f"|{key}"},
            ):
                edge = str(row[0])[: -len(key) - 1]
                mine.setdefault(edge, []).append((key, int(row[1] or 0), int(row[2] or 0)))
        forgotten = set(keys)
        orphaned: set[tuple[str, str]] = set()  # (label, id) of a deleted edge's ends
        for rel in rels:
            for src, dst, cc, vc, raw, src_label, dst_label in self._rows(
                f"MATCH (s)-[e:{rel}]->(d) RETURN s.id, d.id, e.call_count, "
                "e.verified_count, e.representative_capsule_ids, label(s), label(d)"
            ):
                ids = [x for x in str(raw or "").split(",") if x]
                gone = mine.get(f"{rel}|{src}|{dst}", [])
                kept = [x for x in ids if x not in forgotten]
                if not gone and kept == ids:
                    continue
                new_cc = max(int(cc) - sum(g[1] for g in gone), 0)
                new_vc = min(max(int(vc) - sum(g[2] for g in gone), 0), new_cc)
                edge = f"MATCH (s {{id: $src}})-[e:{rel}]->(d {{id: $dst}}) "
                if gone and new_cc == 0:
                    self._conn.execute(edge + "DELETE e", {"src": src, "dst": dst})
                    orphaned.update({(str(src_label), str(src)), (str(dst_label), str(dst))})
                else:
                    self._conn.execute(
                        edge + "SET e.call_count = $cc, e.verified_count = $vc, "
                        "e.confidence = $conf, e.representative_capsule_ids = $cids",
                        {
                            "src": src,
                            "dst": dst,
                            "cc": new_cc,
                            "vc": new_vc,
                            "conf": self._compute_confidence(new_vc, new_cc),
                            "cids": ",".join(kept),
                        },
                    )
                for key, _, _ in gone:
                    self._conn.execute(
                        "MATCH (c:EdgeContribution {id: $id}) DELETE c",
                        {"id": f"{rel}|{src}|{dst}|{key}"},
                    )
        for label, node_id in orphaned:
            node = f"MATCH (n:{label} {{id: $id}})"
            if not self._rows(node + "-[e]-() RETURN count(e)", {"id": node_id})[0][0]:
                self._conn.execute(node + " DELETE n", {"id": node_id})

    # ------------------------------------------------------------------
    # Query helpers (no lock required for reads)
    # ------------------------------------------------------------------

    def get_edge_count(self) -> int:
        """Count total edges across all relationship types."""
        total = 0
        for rel in ("CALLS", "USES_TOOL", "ROUTES_TO", "SERVED_BY"):
            try:
                result: Any = self._conn.execute(f"MATCH ()-[e:{rel}]->() RETURN count(e)")
                total += int(result.get_next()[0])
            except Exception as exc:  # noqa: BLE001
                logger.warning("KG edge count for %s failed: %s", rel, exc)
        return total

    def _count(self, cypher: str) -> int:
        """Run a ``RETURN count(..)`` query; a failure propagates to the caller."""
        result: Any = self._conn.execute(cypher)
        return int(result.get_next()[0])

    def query_agent_models(
        self, agent_id: str, limit: int | None = None
    ) -> list[dict[str, Any]]:
        """Return all Model nodes called by *agent_id*, ordered by call_count desc."""
        result: Any = self._conn.execute(
            "MATCH (a:Agent {id: $id})-[e:CALLS]->(m:Model) "
            "RETURN m.id, m.provider, e.call_count, e.confidence "
            "ORDER BY e.call_count DESC" + ("" if limit is None else f" LIMIT {int(limit)}"),
            {"id": agent_id},
        )
        rows: list[dict[str, Any]] = []
        while result.has_next():
            r: Any = result.get_next()
            rows.append(
                {
                    "model_id": r[0],
                    "provider": r[1],
                    "call_count": r[2],
                    "confidence": r[3],
                }
            )
        return rows

    def query_agent_tools(
        self, agent_id: str, limit: int | None = None
    ) -> list[dict[str, Any]]:
        """Return all Tool nodes used by *agent_id*, ordered by call_count desc."""
        result: Any = self._conn.execute(
            "MATCH (a:Agent {id: $id})-[e:USES_TOOL]->(t:Tool) "
            "RETURN t.id, t.name, e.call_count, e.confidence "
            "ORDER BY e.call_count DESC" + ("" if limit is None else f" LIMIT {int(limit)}"),
            {"id": agent_id},
        )
        rows: list[dict[str, Any]] = []
        while result.has_next():
            r: Any = result.get_next()
            rows.append(
                {
                    "tool_id": r[0],
                    "tool_name": r[1],
                    "call_count": r[2],
                    "confidence": r[3],
                }
            )
        return rows

    def query_agent_mcp_servers(self, agent_id: str) -> list[dict[str, Any]]:
        """Return the MCPServer nodes *agent_id* called, by call_count desc.

        ``call_count`` includes ``inferred_call_count``: calls ingested before the
        server was recorded per agent, for which every server of that tool name is
        listed. Such a row is a possibility, not evidence that the agent used it.
        Re-ingesting the capsule replaces the guess with what it recorded.
        """
        tables = {row[0] for row in self._rows("CALL show_tables() RETURN name")}
        params = {"id": agent_id}
        names: dict[str, str] = {}
        recorded: dict[str, int] = {}
        inferred: dict[str, int] = {}
        if "USES_SERVER" in tables:  # absent in an older store opened read-only
            for server_id, name, count in self._rows(
                "MATCH (a:Agent {id: $id})-[e:USES_SERVER]->(s:MCPServer) "
                "RETURN s.id, s.name, e.call_count",
                params,
            ):
                names[server_id] = name
                recorded[server_id] = int(count)
        covered: dict[str, int] = {}
        if "ATTRIBUTED_TOOL" in tables:
            covered = {
                tool_id: int(count)
                for tool_id, count in self._rows(
                    "MATCH (a:Agent {id: $id})-[e:ATTRIBUTED_TOOL]->(t:Tool) "
                    "RETURN t.id, e.call_count",
                    params,
                )
            }
        for tool_id, count, server_id, name in self._rows(
            "MATCH (a:Agent {id: $id})-[ut:USES_TOOL]->(t:Tool)-[:SERVED_BY]->(s:MCPServer) "
            "RETURN t.id, ut.call_count, s.id, s.name",
            params,
        ):
            unattributed = int(count) - covered.get(tool_id, 0)
            if unattributed > 0:
                names[server_id] = name
                inferred[server_id] = inferred.get(server_id, 0) + unattributed
        rows = [
            {
                "server_id": server_id,
                "server_name": name,
                "call_count": recorded.get(server_id, 0) + inferred.get(server_id, 0),
                "inferred_call_count": inferred.get(server_id, 0),
            }
            for server_id, name in names.items()
        ]
        return sorted(rows, key=lambda r: (-r["call_count"], r["server_id"]))

    def _rows(
        self, cypher: str, params: dict[str, Any] | None = None
    ) -> list[list[Any]]:
        result: Any = self._conn.execute(cypher, params or {})
        rows: list[list[Any]] = []
        while result.has_next():
            rows.append(result.get_next())
        return rows

    def get_node_counts(self) -> dict[str, int]:
        """Return a per-type node count dict."""
        counts: dict[str, int] = {}
        for label in ("Agent", "Model", "Tool", "MCPServer", "InferenceEndpoint"):
            try:
                counts[label] = self._count(f"MATCH (n:{label}) RETURN count(n)")
            except Exception as exc:  # noqa: BLE001
                logger.warning("KG node count for %s failed: %s", label, exc)
                counts[label] = 0
        if self._metrics.node_count is not None:
            self._metrics.node_count.set(sum(counts.values()))
        return counts

    def get_status(self) -> dict[str, Any]:
        """Return store health dict; never raises.

        A count that cannot be run (no schema yet: call :meth:`init_schema`
        first) gives ``store_health="error"`` with the reason, not zero counts.
        """
        try:
            node_counts = {
                label: self._count(f"MATCH (n:{label}) RETURN count(n)")
                for label in ("Agent", "Model", "Tool", "MCPServer", "InferenceEndpoint")
            }
            edge_count = sum(
                self._count(f"MATCH ()-[e:{rel}]->() RETURN count(e)")
                for rel in ("CALLS", "USES_TOOL", "ROUTES_TO", "SERVED_BY")
            )
            if self._metrics.node_count is not None:
                self._metrics.node_count.set(sum(node_counts.values()))
            return {
                "store": "kuzu",
                "store_health": "ok",
                "edge_count": edge_count,
                "node_counts": node_counts,
                "db_path": str(self.db_path),
            }
        except Exception as exc:
            return {
                "store": "kuzu",
                "store_health": "error",
                "error": str(exc),
                "db_path": str(self.db_path),
            }

    def get_topology_graph(
        self, max_nodes: int = 500, max_edges: int = 8000
    ) -> dict[str, Any]:
        """Return all nodes and edges as a topology graph dict for visualization.

        Caps at *max_nodes* total nodes and *max_edges* total edges to protect
        dashboard rendering (S5 graph guard, ADR-0199). Edges whose endpoints
        fell outside the node cap are dropped rather than returned dangling, so
        the client never has to reconcile an edge against a missing node. When
        either cap or the node-set filter drops data, ``truncated`` is True and
        ``truncated_reason`` lists which guard fired. A node or edge query that
        fails is listed there too, so a partial graph never reads as complete.
        Returns
        ``{"nodes", "edges", "node_counts", "edge_counts", "truncated",
        "truncated_reason"}``.
        """
        nodes: list[dict[str, Any]] = []
        edges: list[dict[str, Any]] = []
        truncated_reason: list[str] = []

        # Collect nodes per type (stop early if max_nodes reached)
        node_queries: list[tuple[str, list[str]]] = [
            ("Agent",            ["id", "name"]),
            ("Model",            ["id", "provider", "canonical_name"]),
            ("Tool",             ["id", "name"]),
            ("MCPServer",        ["id", "name"]),
            ("InferenceEndpoint", ["id", "url"]),
        ]
        for label, fields in node_queries:
            if len(nodes) >= max_nodes:
                break
            try:
                cols = ", ".join(f"n.{f}" for f in fields)
                res: Any = self._conn.execute(
                    f"MATCH (n:{label}) RETURN {cols} LIMIT $lim",
                    {"lim": max_nodes - len(nodes)},
                )
                while res.has_next():
                    row = res.get_next()
                    node: dict[str, Any] = {"type": label}
                    for i, f in enumerate(fields):
                        node[f] = row[i] if row[i] is not None else ""
                    nodes.append(node)
            except Exception as exc:  # noqa: BLE001
                logger.warning("KG topology: %s nodes not read: %s", label, exc)
                truncated_reason.append(f"{label} node query failed")

        # Collect edges per type
        edge_queries: list[tuple[str, str, str]] = [
            ("CALLS",     "Agent",  "Model"),
            ("USES_TOOL", "Agent",  "Tool"),
            ("ROUTES_TO", "Agent",  "InferenceEndpoint"),
            ("SERVED_BY", "Tool",   "MCPServer"),
        ]
        # Only edges whose endpoints survived the node cap are emitted — an edge
        # to a node the client never received would render as a dangling stub.
        node_ids = {n.get("id", "") for n in nodes}
        dropped_dangling = False
        edge_cap_hit = False
        for rel, src_label, dst_label in edge_queries:
            if len(edges) >= max_edges:
                edge_cap_hit = True
                break
            try:
                # One row past the cap, so a cut result is always reported.
                res = self._conn.execute(
                    f"MATCH (s:{src_label})-[e:{rel}]->(d:{dst_label}) "
                    f"RETURN s.id, d.id, e.call_count, e.confidence LIMIT $lim",
                    {"lim": max_edges + 1},
                )
                if res.get_num_tuples() > max_edges:
                    edge_cap_hit = True
                while res.has_next():
                    if len(edges) >= max_edges:
                        edge_cap_hit = True
                        break
                    row = res.get_next()
                    src, dst = row[0], row[1]
                    if src not in node_ids or dst not in node_ids:
                        dropped_dangling = True
                        continue
                    edges.append({
                        "src": src,
                        "src_type": src_label,
                        "dst": dst,
                        "dst_type": dst_label,
                        "edge_type": rel,
                        "call_count": int(row[2]) if row[2] is not None else 0,
                        "confidence": float(row[3]) if row[3] is not None else 0.0,
                    })
            except Exception as exc:  # noqa: BLE001
                logger.warning("KG topology: %s edges not read: %s", rel, exc)
                truncated_reason.append(f"{rel} edge query failed")

        node_counts = self.get_node_counts()
        if sum(node_counts.values()) > len(nodes):
            truncated_reason.append(f"node cap ({max_nodes}) reached")
        if edge_cap_hit:
            truncated_reason.append(f"edge cap ({max_edges}) reached")
        if dropped_dangling:
            truncated_reason.append("edges to capped-out nodes dropped")

        edge_counts: dict[str, int] = {}
        for rel, _, _ in edge_queries:
            edge_counts[rel] = sum(1 for e in edges if e["edge_type"] == rel)

        return {
            "nodes": nodes,
            "edges": edges,
            "node_counts": node_counts,
            "edge_counts": edge_counts,
            "truncated": bool(truncated_reason),
            "truncated_reason": truncated_reason,
        }

    def get_audit(self) -> dict[str, Any]:
        """Return a KG health audit summary.

        Reports:
        - Node counts per node table
        - Edge counts per relationship table
        - Edges with zero call_count (data anomaly)

        A store built before USES_SERVER and ATTRIBUTED_TOOL existed, opened
        read-only, has no such table and is counted as having none of them.

        Edges without an end node are not counted: Kuzu keeps a node while an
        edge uses it, so the store cannot hold one.
        """
        try:
            audit: dict[str, Any] = {"store_health": "ok", "db_path": str(self.db_path)}

            # Node counts
            for label in ("Agent", "Model", "Tool", "MCPServer", "InferenceEndpoint"):
                res: Any = self._conn.execute(
                    f"MATCH (n:{label}) RETURN count(n)"
                )
                count = int(res.get_next()[0])
                audit[f"node_{label.lower()}_count"] = count

            # Edges per rel table, and those with zero call_count (anomalous).
            # Only the two later tables may be absent; a missing older one is damage.
            present = {
                str(row[0])
                for row in self._rows("CALL show_tables() WHERE type = 'REL' RETURN name")
            }
            zero_cc: dict[str, int] = {}
            for rel in (
                "CALLS", "USES_TOOL", "ROUTES_TO", "SERVED_BY",
                "USES_SERVER", "ATTRIBUTED_TOOL",
            ):
                if rel in ("USES_SERVER", "ATTRIBUTED_TOOL") and rel not in present:
                    audit[f"edge_{rel.lower()}_count"] = zero_cc[rel] = 0
                    continue
                match = f"MATCH ()-[e:{rel}]->() "
                audit[f"edge_{rel.lower()}_count"] = self._count(match + "RETURN count(e)")
                zero_cc[rel] = self._count(match + "WHERE e.call_count = 0 RETURN count(e)")
            audit["zero_call_count_edges"] = zero_cc
            audit["issues"] = [
                f"{rel}: {cnt} zero-call-count edges"
                for rel, cnt in zero_cc.items()
                if cnt > 0
            ]
            return audit
        except Exception as exc:
            return {
                "store_health": "error",
                "error": str(exc),
                "db_path": str(self.db_path),
            }
