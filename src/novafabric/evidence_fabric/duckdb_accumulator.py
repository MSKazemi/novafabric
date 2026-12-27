"""DuckDB Arrow accumulator for Evidence Fabric self-contained mode.

Provides in-process DuckDB storage for lineage edges and capsule events,
with PyArrow batch writes and aggregation queries.  No external ClickHouse
or NATS required for local operation.

cap-002 / ADR-0066 (Evidence Fabric v1.0)
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Mapping
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import duckdb
import pyarrow as pa

from novafabric._sqlite_util import refuse_database_in_sealed_capsule
from novafabric.cost.pricing_catalog import (
    UNNAMED_MODEL,
    load_merged_catalog,
    recorded_cost,
    usd_cost_for_model_call_record,
)
from novafabric.evidence_fabric._event_fields import (
    MODEL_CALL_EVENT_TYPES,
    analytic_fields,
    event_tenant,
    event_time,
    unknown_tenant_warning,
)

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# DDL — two tables created on init
# ---------------------------------------------------------------------------

_DDL_LINEAGE_EDGES = """\
CREATE TABLE IF NOT EXISTS lineage_edges (
    from_ref   TEXT      NOT NULL,
    to_ref     TEXT      NOT NULL,
    edge_type  TEXT      NOT NULL,
    tenant     TEXT      NOT NULL,
    created_at TIMESTAMP DEFAULT now(),
    meta       JSON
);
"""

_DDL_CAPSULE_EVENTS = """\
CREATE TABLE IF NOT EXISTS capsule_events (
    run_id       TEXT      NOT NULL,
    event_type   TEXT      NOT NULL,
    model        TEXT,
    tool_name    TEXT,
    tenant       TEXT      NOT NULL,
    ts           TIMESTAMP DEFAULT now(),
    tokens_in    INTEGER   DEFAULT 0,
    tokens_out   INTEGER   DEFAULT 0
);
"""

# Pricing inputs, added after the table shipped: appended to older files by
# ``_ensure_schema``, so rows written before read as NULL.
_PRICING_COLUMNS = (
    ("cached_tokens", "BIGINT"),  # nova.usage.cached_tokens
    ("usage_reported", "BOOLEAN"),  # NULL (older row) counts as reported
    ("cost_recorded", "BOOLEAN"),  # the event carried a nova.cost amount
    ("recorded_cost_usd", "DOUBLE"),  # NULL when that amount is not usable USD
)

# PyArrow schemas aligned to the DDL above (minus server-side DEFAULT columns
# which we supply explicitly in writes).
_ARROW_SCHEMA_LINEAGE = pa.schema(
    [
        pa.field("from_ref", pa.string()),
        pa.field("to_ref", pa.string()),
        pa.field("edge_type", pa.string()),
        pa.field("tenant", pa.string()),
        pa.field("created_at", pa.timestamp("us")),
        pa.field("meta", pa.string(), nullable=True),  # JSON serialised string; nullable
    ]
)

_ARROW_SCHEMA_CAPSULE = pa.schema(
    [
        pa.field("run_id", pa.string()),
        pa.field("event_type", pa.string()),
        pa.field("model", pa.string()),
        pa.field("tool_name", pa.string()),
        pa.field("tenant", pa.string()),
        pa.field("ts", pa.timestamp("us")),
        pa.field("tokens_in", pa.int32()),
        pa.field("tokens_out", pa.int32()),
        pa.field("cached_tokens", pa.int64()),
        pa.field("usage_reported", pa.bool_()),
        pa.field("cost_recorded", pa.bool_()),
        pa.field("recorded_cost_usd", pa.float64()),
    ]
)


def _cached_tokens(event: Mapping[str, Any]) -> int | None:
    """``nova.usage.cached_tokens`` when it is a count the column can hold."""
    usage = event.get("nova.usage")
    value = usage.get("cached_tokens") if isinstance(usage, Mapping) else None
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if 0 <= value < 2**63 else None


def _utc_naive(value: object) -> datetime | None:
    """:func:`event_time` as naive UTC, as the timestamp columns hold it."""
    parsed = event_time(value)
    return None if parsed is None else parsed.replace(tzinfo=None)


def _json_text(meta: object) -> str | None:
    """*meta* as text for a JSON column, which rejects the whole batch otherwise."""
    if isinstance(meta, str) and meta:
        try:
            json.loads(meta)
            return meta
        except ValueError:
            pass
    elif not meta and not isinstance(meta, dict):
        return None  # NULL: absent or empty
    return json.dumps(meta)


class DuckDBAccumulator:
    """In-process DuckDB store for lineage edges and capsule events.

    Thread-safe via an internal ``threading.Lock``.  All public methods
    acquire the lock before touching the connection.

    Args:
        db_path: Path to the DuckDB file.  Use ``Path(":memory:")`` for tests.
    """

    def __init__(self, db_path: Path) -> None:
        self._path = db_path
        self._lock = threading.Lock()
        refuse_database_in_sealed_capsule(db_path)
        self._conn: duckdb.DuckDBPyConnection = duckdb.connect(str(db_path))
        self._ensure_schema()

    # ------------------------------------------------------------------
    # Schema bootstrap
    # ------------------------------------------------------------------

    def _ensure_schema(self) -> None:
        with self._lock:
            self._conn.execute(_DDL_LINEAGE_EDGES)
            self._conn.execute(_DDL_CAPSULE_EVENTS)
            for name, sql_type in _PRICING_COLUMNS:
                self._conn.execute(
                    f"ALTER TABLE capsule_events ADD COLUMN IF NOT EXISTS {name} {sql_type}"
                )
            self._ensure_indexes()

    def _ensure_indexes(self) -> None:
        """Create performance indexes for hot query paths.

        Safe to call multiple times — DuckDB ``IF NOT EXISTS`` is idempotent.
        Covers lineage fan-out and fan-in lookups by ``from_ref``/``to_ref``,
        and capsule event lookups by ``run_id``.
        """
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_lineage_from ON lineage_edges(from_ref)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_lineage_to ON lineage_edges(to_ref)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_lineage_tenant ON lineage_edges(tenant)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_capsule_events_run ON capsule_events(run_id)"
        )
        self._conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_capsule_events_tenant ON capsule_events(tenant)"
        )

    # ------------------------------------------------------------------
    # Writes
    # ------------------------------------------------------------------

    def ingest_edges(self, edges: list[dict[str, Any]]) -> int:
        """Bulk-ingest lineage edges.

        Each dict must contain ``from_ref``, ``to_ref``, ``edge_type``, and should name
        its ``tenant``: one that does not is stored for the tenant ``(unknown)``, with a
        warning.  Optional: ``created_at`` (datetime or ISO-8601 string, read as
        an event's ``ts`` is), ``meta`` (any JSON value; a string holding a JSON
        document is stored as that document).

        Returns:
            Number of rows written.
        """
        if not edges:
            return 0

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        rows: dict[str, list[Any]] = {
            "from_ref": [],
            "to_ref": [],
            "edge_type": [],
            "tenant": [],
            "created_at": [],
            "meta": [],
        }
        unreadable = 0
        for e in edges:
            rows["from_ref"].append(e["from_ref"])
            rows["to_ref"].append(e["to_ref"])
            rows["edge_type"].append(e["edge_type"])
            rows["tenant"].append(event_tenant(e))
            ts = _utc_naive(e.get("created_at"))
            if ts is None and e.get("created_at") is not None:
                unreadable += 1
            rows["created_at"].append(ts or now)
            rows["meta"].append(_json_text(e.get("meta")))

        arrow_table = pa.table(rows, schema=_ARROW_SCHEMA_LINEAGE)
        with self._lock:
            self._conn.register("_edges_batch", arrow_table)
            self._conn.execute(
                "INSERT INTO lineage_edges SELECT * FROM _edges_batch"
            )
            self._conn.unregister("_edges_batch")
        logger.debug("duckdb_accumulator: inserted %d lineage edges", len(edges))
        if unreadable:
            logger.warning(
                "duckdb_accumulator: %d edge(s) with an unreadable created_at "
                "got the ingest time",
                unreadable,
            )
        if warning := unknown_tenant_warning("duckdb_accumulator", rows["tenant"], "edge"):
            logger.warning(warning)
        return len(edges)

    def ingest_capsule_events(self, events: list[dict[str, Any]]) -> int:
        """Bulk-ingest capsule events (tool calls, model calls).

        Each dict must contain ``run_id`` and ``event_type``, and should name its
        ``tenant``: one that does not is stored for the tenant ``(unknown)``, with a warning.
        Optional: ``model`` or ``model_id`` (str), ``tool_name`` (str), ``ts`` (datetime or
        ISO-8601 string, stored as UTC; the ingest time when missing or unreadable),
        ``tokens_in`` (int), ``tokens_out`` (int). An Event Envelope v1 is read from its
        own fields (``tenant_id``, ``started_at``, ``payload``) — both like the ClickHouse
        accumulator (:mod:`novafabric.evidence_fabric._event_fields`). A bare
        ``tokens_total`` is not split into input and output: this table has no total column.
        ``nova.usage.cached_tokens`` and a recorded ``nova.cost`` are kept for pricing.

        Returns:
            Number of rows written.
        """
        if not events:
            return 0

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        rows: dict[str, list[Any]] = {
            "run_id": [],
            "event_type": [],
            "model": [],
            "tool_name": [],
            "tenant": [],
            "ts": [],
            "tokens_in": [],
            "tokens_out": [],
            "cached_tokens": [],
            "usage_reported": [],
            "cost_recorded": [],
            "recorded_cost_usd": [],
        }
        catalog = None  # loaded only when an event carries a recorded cost
        unreadable_ts = 0
        for ev in events:
            fields = analytic_fields(ev)
            rows["run_id"].append(ev["run_id"])
            rows["event_type"].append(ev["event_type"])
            rows["model"].append(fields.model or "")
            rows["tool_name"].append(fields.tool_name or "")
            rows["tenant"].append(fields.tenant)
            unreadable_ts += fields.time_unreadable
            rows["ts"].append(fields.time.replace(tzinfo=None) if fields.time else now)
            rows["tokens_in"].append(fields.tokens_in or 0)
            rows["tokens_out"].append(fields.tokens_out or 0)
            rows["cached_tokens"].append(_cached_tokens(ev))
            rows["usage_reported"].append(fields.usage_reported)
            recorded = recorded_cost(ev) is not None
            rows["cost_recorded"].append(recorded)
            usd = None
            if recorded:
                catalog = catalog or load_merged_catalog()
                usd = usd_cost_for_model_call_record(ev, catalog)
            rows["recorded_cost_usd"].append(usd)

        arrow_table = pa.table(rows, schema=_ARROW_SCHEMA_CAPSULE)
        with self._lock:
            self._conn.register("_events_batch", arrow_table)
            self._conn.execute(
                "INSERT INTO capsule_events SELECT * FROM _events_batch"
            )
            self._conn.unregister("_events_batch")
        logger.debug("duckdb_accumulator: inserted %d capsule events", len(events))
        if unreadable_ts:
            logger.warning(
                "duckdb_accumulator: %d event(s) with an unreadable ts got the ingest time",
                unreadable_ts,
            )
        if warning := unknown_tenant_warning("duckdb_accumulator", rows["tenant"], "event"):
            logger.warning(warning)
        return len(events)

    # ------------------------------------------------------------------
    # Queries
    # ------------------------------------------------------------------

    def query_cost_report(
        self,
        tenant: str,
        start: datetime,
        end: datetime,
        run_id: str | None = None,
    ) -> dict[str, Any]:
        """Return per-model cost aggregation for a tenant within a time window,
        for one run when *run_id* is given.

        Queries ``capsule_events`` for the rows that are a model call
        (:data:`~novafabric.evidence_fabric._event_fields.MODEL_CALL_EVENT_TYPES`).
        Events that named no tenant are in the report of the tenant ``(unknown)`` only.
        Calls that named no model are under
        :data:`~novafabric.cost.pricing_catalog.UNNAMED_MODEL`.
        Each call is priced by
        :func:`~novafabric.cost.pricing_catalog.usd_cost_for_model_call_record`:
        a recorded ``nova.cost`` wins, else its input, output and cache-read
        tokens are priced from the merged price catalog.  A call that cannot be
        priced adds 0.0 and is counted in ``unpriced_calls``.

        Returns:
            ``{model: {"calls", "estimated_tokens", "tokens_in", "tokens_out",
            "cost_usd", "unpriced_calls", "priced", "calls_without_tokens"}}``
        """
        # A price is linear in the token counts, so the calls that need an
        # estimate are priced from their per-model sums.
        sql = f"""
            SELECT
                COALESCE(NULLIF(model, ''), '{UNNAMED_MODEL}') AS model_name,
                COUNT(*)               AS calls,
                SUM(tokens_in)         AS total_tokens_in,
                SUM(tokens_out)        AS total_tokens_out,
                COUNT(*) FILTER (WHERE cost_recorded AND recorded_cost_usd IS NULL)
                    AS unusable_recorded,
                SUM(recorded_cost_usd) AS recorded_usd,
                COUNT(*) FILTER (
                    WHERE cost_recorded IS NOT TRUE AND usage_reported IS FALSE
                ) AS without_usage,
                COUNT(*) FILTER (
                    WHERE cost_recorded IS NOT TRUE AND usage_reported IS NOT FALSE
                ) AS to_estimate,
                SUM(tokens_in) FILTER (
                    WHERE cost_recorded IS NOT TRUE AND usage_reported IS NOT FALSE
                ) AS est_in,
                SUM(tokens_out) FILTER (
                    WHERE cost_recorded IS NOT TRUE AND usage_reported IS NOT FALSE
                ) AS est_out,
                SUM(cached_tokens) FILTER (
                    WHERE cost_recorded IS NOT TRUE AND usage_reported IS NOT FALSE
                ) AS est_cached,
                COUNT(*) FILTER (WHERE usage_reported IS FALSE) AS without_tokens
            FROM capsule_events
            WHERE tenant = ?
              AND event_type IN ({", ".join("?" * len(MODEL_CALL_EVENT_TYPES))})
              AND ts >= ?
              AND ts <= ?
              AND (? IS NULL OR run_id = ?)
            GROUP BY model_name
            ORDER BY calls DESC
        """  # noqa: S608 - only "?" marks and a constant are formatted in
        with self._lock:
            result = self._conn.execute(
                sql, [tenant, *MODEL_CALL_EVENT_TYPES, start, end, run_id, run_id]
            ).fetchall()

        catalog = load_merged_catalog()
        report: dict[str, Any] = {}
        for (
            model, calls, tok_in, tok_out, unusable, recorded_usd,
            without_usage, to_estimate, est_in, est_out, est_cached,
            without_tokens,
        ) in result:
            cost = float(recorded_usd or 0.0)
            unpriced = int(unusable) + int(without_usage)
            if to_estimate:
                estimate = usd_cost_for_model_call_record(
                    {
                        # No name to price by, so no catalog entry may match.
                        "gen_ai.response.model": "" if model == UNNAMED_MODEL else model,
                        "nova.usage": {
                            "input_tokens": int(est_in or 0),
                            "output_tokens": int(est_out or 0),
                            "cached_tokens": int(est_cached or 0),
                        },
                    },
                    catalog,
                )
                if estimate is None:
                    unpriced += int(to_estimate)
                else:
                    cost += estimate
            report[model] = {
                "calls": int(calls),
                "estimated_tokens": int(tok_in or 0) + int(tok_out or 0),
                "tokens_in": int(tok_in or 0),
                "tokens_out": int(tok_out or 0),
                "cost_usd": round(cost, 6),
                "unpriced_calls": unpriced,
                "priced": not unpriced,
                "calls_without_tokens": int(without_tokens),
            }
        return report

    def query_lineage_summary(
        self, tenant: str, depth: int = 3
    ) -> dict[str, int]:
        """Return blast-radius counts for the top 20 capsule refs.

        Counts how many distinct nodes are reachable *downstream* of each
        ``from_ref`` within ``depth`` hops of the lineage graph for a given
        tenant. A node's blast radius is the transitive closure of its
        ``from_ref → to_ref`` edges, capped at ``depth`` levels — i.e. direct
        children (depth 1), their children (depth 2), and so on. Cycles are
        safe: the depth cap bounds the traversal, and the count is over
        distinct reachable nodes.

        Args:
            tenant: Tenant to filter by.
            depth:  Maximum number of hops to expand (default 3). ``depth=1``
                    reproduces the direct-neighbour count. Values ``< 1`` are
                    clamped to 1.

        Returns:
            ``{capsule_ref: blast_radius_count}`` for the top 20 capsules
            ordered by blast radius descending.
        """
        max_hops = max(1, int(depth))
        # Recursive CTE walks the edge set breadth-first, tagging each reachable
        # node with the root it descends from. UNION (not UNION ALL) dedups rows
        # so a diamond/cycle can't blow up the frontier; the `hop < ?` guard
        # bounds depth. The outer query counts DISTINCT reachable nodes per root.
        sql = """
            WITH RECURSIVE reachable(root, node, hop) AS (
                SELECT from_ref AS root, to_ref AS node, 1 AS hop
                FROM lineage_edges
                WHERE tenant = ?
                UNION
                SELECT r.root, e.to_ref, r.hop + 1
                FROM reachable r
                JOIN lineage_edges e
                  ON e.from_ref = r.node AND e.tenant = ?
                WHERE r.hop < ?
            )
            SELECT root AS from_ref, COUNT(DISTINCT node) AS blast_radius
            FROM reachable
            GROUP BY root
            ORDER BY blast_radius DESC, from_ref ASC
            LIMIT 20
        """
        with self._lock:
            result = self._conn.execute(sql, [tenant, tenant, max_hops]).fetchall()
        return {row[0]: int(row[1]) for row in result}

    # ------------------------------------------------------------------
    # Export
    # ------------------------------------------------------------------

    def export_arrow(self, table: str) -> pa.Table:
        """Export a full table as a PyArrow Table.

        Args:
            table: One of ``"lineage_edges"`` or ``"capsule_events"``.

        Returns:
            A ``pa.Table`` with all rows.

        Raises:
            ValueError: if *table* is not a known table name.
        """
        allowed = {"lineage_edges", "capsule_events"}
        if table not in allowed:
            raise ValueError(
                f"Unknown table {table!r}; must be one of {sorted(allowed)}"
            )
        with self._lock:
            # DuckDB 2.0 removed DuckDBPyConnection.arrow(); a relation's
            # to_arrow_table() exists on 1.5.x and 2.x and returns a pa.Table.
            return self._conn.sql(f"SELECT * FROM {table}").to_arrow_table()  # noqa: S608

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def close(self) -> None:
        """Close the DuckDB connection."""
        with self._lock:
            self._conn.close()

    def __enter__(self) -> "DuckDBAccumulator":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()
