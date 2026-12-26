"""Remove purged runs from the lineage tables of a PostgreSQL database. Experimental.

The tables are those of the registry, of ``nova migrate-to-postgres`` and of
:class:`~novafabric.lineage.backends.postgres.PostgresLineageStore`. That class is not
used here: opening it creates the tables, and its writes are not bounded.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

_EDGES, _NODES = "lineage_edges", "lineage_nodes"
#: The vertex table of an Apache AGE lineage graph, whose edges do not name their run.
_AGE_VERTICES = "LNode"
#: The tables of a MetadataStore: they hold runs too, and are not cleared here.
_METADATA = ("runs", "capsules", "signatures")

#: Every table of the database that may hold lineage, in any schema.
_TABLES_SQL = """
SELECT c.relname, pg_table_is_visible(c.oid) AND NOT row_security_active(c.oid)
FROM pg_class c WHERE c.relkind IN ('r', 'p', 'f') AND c.relname = ANY(%s)
"""
_METADATA_SQL = """
SELECT 1 FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid AND a.attname = 'run_id'
WHERE c.relkind IN ('r', 'p', 'f') AND c.relname = ANY(%s) LIMIT 1
"""
#: Against an import that has found a node and not yet stored its edge. Readers go on.
_LOCK_SQL = "LOCK TABLE lineage_nodes, lineage_edges IN SHARE ROW EXCLUSIVE MODE"
_TOUCHED_SQL = """
SELECT source_id FROM lineage_edges WHERE capsule_run_id = ANY(%s)
UNION SELECT target_id FROM lineage_edges WHERE capsule_run_id = ANY(%s)
UNION SELECT node_id FROM lineage_nodes WHERE first_seen_capsule_run_id = ANY(%s)
"""
_DELETE_EDGES_SQL = "DELETE FROM lineage_edges WHERE capsule_run_id = ANY(%s)"
_DELETE_NODES_SQL = """
DELETE FROM lineage_nodes WHERE node_id = ANY(%s)
AND (kind <> 'run' OR ref = ANY(%s))
AND (first_seen_capsule_run_id IS NULL OR first_seen_capsule_run_id = ANY(%s))
AND NOT EXISTS (SELECT 1 FROM lineage_edges e WHERE e.source_id = lineage_nodes.node_id)
AND NOT EXISTS (SELECT 1 FROM lineage_edges e WHERE e.target_id = lineage_nodes.node_id)
"""
_UNSET_FIRST_SEEN_SQL = """
UPDATE lineage_nodes SET first_seen_capsule_run_id = NULL
WHERE first_seen_capsule_run_id = ANY(%s)
"""
#: The edges that stay at a run's own node or at one of its artifacts.
_REMAINING_SQL = """
SELECT n.kind, n.ref, e.capsule_run_id, e.payload FROM lineage_nodes n
JOIN lineage_edges e ON e.source_id = n.node_id OR e.target_id = n.node_id
WHERE (n.kind = 'run' AND n.ref = ANY(%s))
OR (n.kind = 'artifact' AND EXISTS (
    SELECT 1 FROM unnest(%s::text[]) AS p(prefix) WHERE starts_with(n.ref, p.prefix)))
"""
#: Like _TABLES_SQL, for reading: whether this role sees every row of each table.
_READABLE_SQL = """
SELECT c.relname, pg_table_is_visible(c.oid) AND has_table_privilege(c.oid, 'SELECT')
AND NOT row_security_active(c.oid)
FROM pg_class c WHERE c.relkind IN ('r', 'p', 'f') AND c.relname = ANY(%s)
"""
#: The runs that recorded an edge or introduced a node.
_RECORDED_SQL = """
SELECT capsule_run_id FROM lineage_edges WHERE capsule_run_id = ANY(%s)
UNION SELECT first_seen_capsule_run_id FROM lineage_nodes
WHERE first_seen_capsule_run_id = ANY(%s)
"""


@dataclass(frozen=True)
class Erased:
    """What one database may still hold after :func:`forget_runs`."""

    #: The runs whose lineage it may still hold.
    in_doubt: set[str]
    #: Whether it also has MetadataStore tables, which were not looked into.
    has_metadata: bool


def forget_runs(
    dsn: str, run_ids: list[str], *, statement_timeout_ms: int, lock_timeout_ms: int
) -> Erased:
    """Remove the edges *run_ids* recorded, then their nodes that no edge uses.

    The rules are those of the local lineage graph: an edge that another run recorded
    stays, with the nodes it uses, and so does the node of any other run. One
    transaction: a failure changes nothing. Creates no table.

    All runs are in doubt when the database also has lineage this cannot see or clear:
    tables of the same name outside the ``search_path``, active row-level security, or
    an Apache AGE lineage graph. One run is when an edge at its node or its artifacts
    does not say which run recorded it, or says two.
    """
    import psycopg  # noqa: PLC0415 — an optional extra

    with psycopg.connect(dsn) as conn:  # commits, or rolls back, and closes
        # SET takes no bind parameters; ``int()`` makes the literals safe.
        conn.execute(f"SET LOCAL statement_timeout = {int(statement_timeout_ms)}")
        conn.execute(f"SET LOCAL lock_timeout = {int(lock_timeout_ms)}")
        in_doubt = _forget(conn, run_ids)
        found = conn.execute(_METADATA_SQL, (list(_METADATA),)).fetchall()
    return Erased(in_doubt, bool(found))


def may_hold_runs(dsn: str, run_ids: list[str], *, statement_timeout_ms: int) -> set[str]:
    """The runs whose lineage the database may hold. Reads only.

    A run that recorded an edge or introduced a node, and one :func:`forget_runs` would
    leave in doubt because of an edge at its node or its artifacts. All of them when the
    database has an Apache AGE lineage graph, or lineage tables that this cannot read in
    full.
    """
    import psycopg  # noqa: PLC0415 — an optional extra

    with psycopg.connect(dsn) as conn:
        conn.execute(f"SET LOCAL statement_timeout = {int(statement_timeout_ms)}")
        tables = conn.execute(_READABLE_SQL, ([_EDGES, _NODES, _AGE_VERTICES],)).fetchall()
        if not tables:
            return set()
        names = {name for name, _ in tables}
        if names != {_EDGES, _NODES} or not all(readable for _, readable in tables):
            return set(run_ids)
        rows = conn.execute(_RECORDED_SQL, (run_ids, run_ids)).fetchall()
        unclear = _unclear_edges(conn, run_ids)
    return {str(row[0]) for row in rows} | unclear


def _forget(conn: Any, run_ids: list[str]) -> set[str]:
    tables = conn.execute(_TABLES_SQL, ([_EDGES, _NODES, _AGE_VERTICES],)).fetchall()
    if not any(name in (_EDGES, _NODES) for name, _ in tables):
        return set(run_ids) if tables else set()
    conn.execute(_LOCK_SQL)
    touched = [row[0] for row in conn.execute(_TOUCHED_SQL, (run_ids,) * 3).fetchall()]
    conn.execute(_DELETE_EDGES_SQL, (run_ids,))
    conn.execute(_DELETE_NODES_SQL, (touched, run_ids, run_ids))
    conn.execute(_UNSET_FIRST_SEEN_SQL, (run_ids,))
    if any(name == _AGE_VERTICES or not clearable for name, clearable in tables):
        return set(run_ids)
    return _unclear_edges(conn, run_ids)


def _unclear_edges(conn: Any, run_ids: list[str]) -> set[str]:
    """The runs that an edge at their node or artifacts may be of, whoever it is stored for."""
    prefixes = {f"artifact:{run_id}:": run_id for run_id in run_ids}
    unclear: set[str] = set()
    for kind, ref, recorded_by, payload in conn.execute(
        _REMAINING_SQL, (run_ids, list(prefixes))
    ).fetchall():
        # An old import stored the capsule's folder name; the payload names the run.
        named = _payload_run_id(payload)
        at = {ref} if kind == "run" else {i for p, i in prefixes.items() if ref.startswith(p)}
        unclear |= at if not recorded_by or named is None else at & {named}
    return unclear


def _payload_run_id(payload: str) -> str | None:
    """The run that an edge's own record names; None when that cannot be told."""
    try:
        record = json.loads(payload)
    except (ValueError, RecursionError):
        return None
    return str(record.get("capsule_run_id") or "") if isinstance(record, dict) else None
