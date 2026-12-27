# src/novafabric/lineage/_store.py
from __future__ import annotations

import json
import re
import sqlite3
from collections.abc import Collection, Sequence
from datetime import datetime, timezone
from pathlib import Path
from types import TracebackType
from typing import Any

from novafabric.lineage._types import (
    LineageEdge,
    LineageNode,
    edge_record_from_payload,
    node_from_edge_dict,
    node_ref_for_asset,
)
from novafabric.registry.store import get_connection, get_read_connection

#: Node identity is defined once, in ``_types``; every backend shares it.
_make_node_from_edge_dict = node_from_edge_dict

#: An edge-type filter: one type, a collection of types, or ``None``/empty for all.
EdgeTypeFilter = str | Collection[str] | None


def _edge_type_clause(edge_type: EdgeTypeFilter, column: str) -> tuple[str, tuple[str, ...]]:
    """Return an ``AND <column> IN (...)`` clause and its parameters.

    A traversal with an edge-type filter walks only edges of those types, so the
    filter has to sit in the recursive query itself: the rows a traversal returns
    are nodes and carry no edge type to filter on afterwards. ``None``, ``""``
    and an empty collection all mean "no filter".
    """
    if not edge_type:
        return "", ()
    types = (edge_type,) if isinstance(edge_type, str) else tuple(sorted(set(edge_type)))
    placeholders = ",".join("?" * len(types))
    return f"AND {column} IN ({placeholders})", types


def _utc_instant(value: str) -> str:
    """*value*, an ISO-8601 timestamp, as fixed-width UTC text that sorts by instant.

    A timestamp without an offset is read as UTC. Raises :class:`ValueError` when
    *value* is not a timestamp, or is outside the years 1 to 9999 in UTC.
    """
    try:
        moment = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError(f"not an ISO-8601 timestamp: {value!r}") from None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    try:
        moment = moment.astimezone(timezone.utc)
    except OverflowError:
        raise ValueError(f"an ISO-8601 timestamp out of range: {value!r}") from None
    # Not strftime: its %Y does not pad, so the year 999 sorted after 2026.
    return moment.replace(tzinfo=None).isoformat(timespec="microseconds")


def _stored_instant(value: str) -> str:
    """:func:`_utc_instant` for a stored ``created_at``; an unreadable one is kept as is."""
    try:
        return _utc_instant(value)
    except ValueError:
        return value


_DDL = """
CREATE TABLE IF NOT EXISTS lineage_nodes (
    node_id                   TEXT PRIMARY KEY,
    kind                      TEXT NOT NULL,
    ref                       TEXT NOT NULL,
    first_seen_capsule_run_id TEXT,
    payload                   TEXT NOT NULL,
    UNIQUE(kind, ref)
);

CREATE TABLE IF NOT EXISTS lineage_edges (
    edge_id        TEXT PRIMARY KEY,
    edge_type      TEXT NOT NULL,
    source_id      TEXT NOT NULL REFERENCES lineage_nodes(node_id),
    target_id      TEXT NOT NULL REFERENCES lineage_nodes(node_id),
    capsule_run_id TEXT NOT NULL,
    confidence     TEXT,
    created_at     TEXT NOT NULL,
    payload        TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS lineage_edges_source   ON lineage_edges(source_id);
CREATE INDEX IF NOT EXISTS lineage_edges_target   ON lineage_edges(target_id);
CREATE INDEX IF NOT EXISTS lineage_edges_capsule  ON lineage_edges(capsule_run_id);
CREATE INDEX IF NOT EXISTS lineage_nodes_ref      ON lineage_nodes(ref);
CREATE INDEX IF NOT EXISTS lineage_nodes_kind_ref ON lineage_nodes(kind, ref);
"""


def remove_run_lineage(conn: sqlite3.Connection, run_id: str) -> None:
    """Remove what the purged run *run_id* put in the lineage graph. No commit.

    Its edges go, then every node left without an edge that no other run
    introduced. Edges other capsules recorded stay, with the nodes they use.
    No-op on a database without lineage tables.
    """
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'lineage_edges'").fetchone():
        return
    rows = conn.execute(
        "SELECT source_id FROM lineage_edges WHERE capsule_run_id = :run "
        "UNION SELECT target_id FROM lineage_edges WHERE capsule_run_id = :run "
        "UNION SELECT node_id FROM lineage_nodes WHERE first_seen_capsule_run_id = :run",
        {"run": run_id},
    ).fetchall()
    conn.execute("DELETE FROM lineage_edges WHERE capsule_run_id = ?", (run_id,))
    conn.executemany(
        "DELETE FROM lineage_nodes WHERE node_id = :node "
        "AND (first_seen_capsule_run_id IS NULL OR first_seen_capsule_run_id = :run) "
        "AND NOT EXISTS (SELECT 1 FROM lineage_edges WHERE source_id = :node) "
        "AND NOT EXISTS (SELECT 1 FROM lineage_edges WHERE target_id = :node)",
        [{"node": row[0], "run": run_id} for row in rows],
    )
    conn.execute(
        "UPDATE lineage_nodes SET first_seen_capsule_run_id = NULL "
        "WHERE first_seen_capsule_run_id = ?",
        (run_id,),
    )


class LineageRunHeldError(RuntimeError):
    """Another capsule's edges are indexed under this run id. Nothing was written."""


def _payload_run_id(payload: str) -> str:
    """The run id an edge's own record names; empty when it names none."""
    record = json.loads(payload)
    return str(record.get("capsule_run_id") or "") if isinstance(record, dict) else ""


def _forget_folder_rows(
    conn: sqlite3.Connection, edge_ids: set[str], run_id: str, folder: str
) -> set[str]:
    """Delete the rows an earlier import of this capsule stored under a folder name.

    Up to v0.122.0 the importer keyed a capsule by its folder, not by its ``run_id``.
    A row is this capsule's when its edge names *run_id* and is one of its edges or is
    stored under *folder*; an edge that names no run counts under *folder* only. A row
    that names another run is never touched. Returns the keys that were used.
    """
    stale: dict[str, str] = {}
    for edge_id in edge_ids:
        for key, payload in conn.execute(
            "SELECT capsule_run_id, payload FROM lineage_edges WHERE edge_id = ?", (edge_id,)
        ):
            named = _payload_run_id(payload)
            if key != run_id and (named == run_id or (not named and key == folder)):
                stale[edge_id] = key
    if folder != run_id:
        for edge_id, payload in conn.execute(
            "SELECT edge_id, payload FROM lineage_edges WHERE capsule_run_id = ?", (folder,)
        ).fetchall():
            if _payload_run_id(payload) == run_id:
                stale[edge_id] = folder
    conn.executemany("DELETE FROM lineage_edges WHERE edge_id = ?", [(e,) for e in stale])
    return set(stale.values())


#: A run id as ``nova capture`` makes it (a ULID).
_ULID = re.compile(r"[0-7][0-9A-HJKMNP-TV-Z]{25}")


def _forget_folder_nodes(
    conn: sqlite3.Connection, keys: set[str], folder: str, run_id: str
) -> None:
    """Delete the unused nodes a folder name put in the graph; give *run_id* the others.

    *keys* had edges of this capsule, so their run node is the folder's. For *folder*
    without edges there is no such proof: a name that can be a real run is kept.
    """
    has_index = conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'runs_cache'").fetchone()
    for key in (keys | {folder}) - {run_id}:
        if key not in keys and _ULID.fullmatch(key):
            continue
        if has_index and conn.execute(
            "SELECT 1 FROM runs_cache WHERE run_id = ?", (key,)
        ).fetchone():
            continue
        if conn.execute(
            "SELECT 1 FROM lineage_edges WHERE capsule_run_id = ?", (key,)
        ).fetchone():
            continue  # another capsule is indexed under this name
        conn.execute(
            "DELETE FROM lineage_nodes WHERE first_seen_capsule_run_id = :key "
            "AND NOT EXISTS (SELECT 1 FROM lineage_edges WHERE source_id = node_id) "
            "AND NOT EXISTS (SELECT 1 FROM lineage_edges WHERE target_id = node_id)",
            {"key": key},
        )
        # The nodes still in use came from this capsule: a purge finds them by its run id.
        conn.execute(
            "UPDATE lineage_nodes SET first_seen_capsule_run_id = ? "
            "WHERE first_seen_capsule_run_id = ?",
            (run_id, key),
        )


class LineageGraphTooLargeError(RuntimeError):
    """Raised when a whole-graph read would exceed its explicit bound (ADR-0212).

    Silent truncation would make every downstream metric quietly wrong, so an
    oversize graph fails loudly instead.
    """


class LineageStore:
    """SQLite-backed lineage graph: a rebuildable index of capsules' ``lineage.jsonl``.

    *db_path* defaults to the registry database (``$NOVAFABRIC_HOME/registry.db``,
    overridden by ``NOVAFABRIC_DB_PATH``). Traversals return node rows (dicts with
    ``node_id``, ``kind``, ``ref`` and ``payload``); an unknown ref returns ``[]``.

    The store owns one SQLite connection. Call :meth:`close` when done, or use the
    store as a context manager (``with LineageStore(path) as store: ...``); a store
    that is never closed keeps working as before and releases its connection when
    it is garbage-collected.

    *read* is for a caller that only reads: a database that does not exist is then an
    empty graph and is not created.
    """

    def __init__(self, db_path: Path | None = None, *, read: bool = False) -> None:
        self._conn = get_read_connection(db_path) if read else get_connection(db_path)
        self._migrate()
        self._conn.execute("PRAGMA foreign_keys = ON")

    @classmethod
    def over(cls, conn: sqlite3.Connection) -> LineageStore:
        """A store that reads on the caller's connection, which has the lineage tables.

        Nothing is created or set on *conn*. The caller closes it, not the store.
        """
        store = cls.__new__(cls)
        store._conn = conn
        return store

    def close(self) -> None:
        """Close the underlying SQLite connection. Idempotent."""
        self._conn.close()

    def __enter__(self) -> LineageStore:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    def _migrate(self) -> None:
        self._conn.executescript(_DDL)
        self._conn.commit()

    def replace_capsule_lineage(
        self,
        nodes: list[LineageNode],
        edges: list[LineageEdge],
        capsule_run_id: str,
        *,
        folder: str | None = None,
        rewrite_nodes: bool = False,
    ) -> int:
        """Replace the edges indexed under *capsule_run_id*, in one transaction.

        Returns how many edges the run had before that are not in *edges*: 0 without
        *folder*, for a capture that has just ended.

        *folder* is the capsule's directory name, given when the run id was read from its
        manifest. What an earlier import stored under a folder name is then replaced too.

        With *rewrite_nodes*, for a redacted capsule, the nodes the run introduced are
        written again as well: otherwise a node keeps what it was first stored with.

        Raises:
            LineageRunHeldError: *folder* is not the run id, and the run holds an edge
                that this capsule does not have. It is a trimmed copy or another capsule
                that names the run; what is indexed is kept.
        """
        dropped = 0
        with self._conn:
            stale: set[str] = set()
            owned: set[str] = set()
            if rewrite_nodes or folder is not None:
                # Read and write under one lock, so that no import lands in between.
                self._conn.execute("BEGIN IMMEDIATE")
            if rewrite_nodes:
                owned = {
                    row[0]
                    for row in self._conn.execute(
                        "SELECT node_id FROM lineage_nodes WHERE first_seen_capsule_run_id = ?",
                        (capsule_run_id,),
                    )
                }
                # Unused nodes go; one that another run uses stays, to be rewritten.
                remove_run_lineage(self._conn, capsule_run_id)
            if folder is not None:
                edge_ids = {edge.edge_id for edge in edges}
                held = {
                    row[0]
                    for row in self._conn.execute(
                        "SELECT edge_id FROM lineage_edges WHERE capsule_run_id = ?",
                        (capsule_run_id,),
                    )
                }
                dropped = len(held - edge_ids)
                if folder != capsule_run_id and dropped:
                    raise LineageRunHeldError(
                        f"run {capsule_run_id} is already indexed from another capsule or a "
                        f"fuller copy: {dropped} of its {len(held)} edge(s) are not in this one"
                    )
                stale = _forget_folder_rows(self._conn, edge_ids, capsule_run_id, folder)
            self._conn.execute(
                "DELETE FROM lineage_edges WHERE capsule_run_id = ?",
                (capsule_run_id,),
            )
            for node in nodes:
                self._conn.execute(
                    """
                    INSERT OR IGNORE INTO lineage_nodes
                        (node_id, kind, ref, first_seen_capsule_run_id, payload)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        node.node_id,
                        node.kind,
                        node.ref,
                        node.first_seen_capsule_run_id,
                        json.dumps(node.payload),
                    ),
                )
                if node.node_id in owned:
                    self._conn.execute(
                        "UPDATE lineage_nodes SET ref = ?, payload = ?, "
                        "first_seen_capsule_run_id = ? WHERE node_id = ?",
                        (
                            node.ref,
                            json.dumps(node.payload),
                            node.first_seen_capsule_run_id,
                            node.node_id,
                        ),
                    )
            for edge in edges:
                src_node_id = self._resolve_node_id(edge.source, nodes)
                tgt_node_id = self._resolve_node_id(edge.target, nodes)
                self._conn.execute(
                    """
                    INSERT INTO lineage_edges
                        (edge_id, edge_type, source_id, target_id,
                         capsule_run_id, confidence, created_at, payload)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        edge.edge_id,
                        edge.edge_type,
                        src_node_id,
                        tgt_node_id,
                        capsule_run_id,
                        edge.confidence,
                        edge.created_at,
                        json.dumps(edge.as_dict()),
                    ),
                )
            if folder is not None:
                _forget_folder_nodes(self._conn, stale, folder, capsule_run_id)
        return dropped

    def deleted_assets(self, refs: Collection[str]) -> list[str]:
        """Those of the asset node *refs* that were registered here and are not any more.

        Known from the registry's append-only status history, so an asset deleted before
        that history existed is not recognised.
        """
        tables = {
            row[0] for row in self._conn.execute("SELECT name FROM sqlite_master").fetchall()
        }
        if not {"assets", "asset_status_history"} <= tables:
            return []
        deleted = []
        for ref in dict.fromkeys(refs):
            name, _, version = ref.removeprefix("local:").rpartition("@")
            if not ref.startswith("local:") or not name:
                continue
            if self._conn.execute(
                "SELECT 1 FROM asset_status_history WHERE asset_name = ? AND version = ? "
                "AND NOT EXISTS (SELECT 1 FROM assets WHERE name = ? AND version = ?)",
                (name, version, name, version),
            ).fetchone():
                deleted.append(ref)
        return deleted

    def _resolve_node_id(
        self,
        node_dict: dict[str, Any],
        nodes: list[LineageNode],
    ) -> str:
        return node_from_edge_dict(node_dict).node_id

    def _node_id_for_ref(self, ref: str, kind: str | None) -> str | None:
        if kind:
            row = self._conn.execute(
                "SELECT node_id FROM lineage_nodes WHERE ref = ? AND kind = ?",
                (ref, kind),
            ).fetchone()
        else:
            row = self._conn.execute(
                "SELECT node_id FROM lineage_nodes WHERE ref = ?",
                (ref,),
            ).fetchone()
        return dict(row)["node_id"] if row else None

    def has_node(self, ref: str, kind: str | None = None) -> bool:
        """Is *ref* present in the graph at all?

        Needed because an empty :meth:`provenance` result is ambiguous: it means *"this ref has no
        ancestors"* **and** *"this ref is not in the graph"*. A caller that diffs two empty
        ancestor lists concludes "nothing changed" — a finding manufactured from missing data.

        Delegates to the same lookup :meth:`provenance` uses, so node identity keeps one
        definition rather than gaining another copy.
        """
        return self._node_id_for_ref(ref, kind) is not None

    def resolve_ref(self, ref: str, kind: str | None = None) -> str:
        """The stored ref for *ref*, mapping a bare ``name@version`` to ``local:``.

        Asset nodes are keyed ``<registry>:<name>@<version>``. A ref that does not
        resolve to a node is returned unchanged.
        """
        if self.has_node(ref, kind):
            return ref
        if "@" in ref and ":" not in ref and kind in (None, "asset"):
            candidate = node_ref_for_asset("local", ref)
            if self.has_node(candidate, kind):
                return candidate
        return ref

    def _rows_to_dicts(self, rows: list[sqlite3.Row]) -> list[dict[str, Any]]:
        return [dict(r) for r in rows]

    def edges_for_nodes(self, node_ids: list[str]) -> list[dict[str, Any]]:
        """Edge payload dicts whose endpoints are both in *node_ids*.

        Additive read surface for ``--with-facets`` (ADR-0090); the payload
        round-trips the full edge dict, including ``facets``.
        """
        return [json.loads(row["payload"]) for row in self._edges_among("payload", node_ids)]

    def edge_ends_for_nodes(self, node_ids: list[str]) -> list[dict[str, Any]]:
        """``source_id``, ``target_id``, ``confidence`` and ``created_at`` of those edges.

        The ids as stored. Deriving them again from a payload refuses, or misplaces,
        an endpoint that an earlier version stored without an id.
        """
        columns = "source_id, target_id, confidence, created_at"
        return [dict(row) for row in self._edges_among(columns, node_ids)]

    def _edges_among(self, columns: str, node_ids: list[str]) -> list[sqlite3.Row]:
        """*columns* (never caller input) of the edges with both endpoints in *node_ids*."""
        if not node_ids:
            return []
        placeholders = ",".join("?" for _ in node_ids)
        return self._conn.execute(
            f"""
            SELECT {columns} FROM lineage_edges
            WHERE source_id IN ({placeholders})
              AND target_id IN ({placeholders})
            """,
            (*node_ids, *node_ids),
        ).fetchall()

    def edge_records(self, edge_ids: Sequence[str]) -> dict[str, dict[str, Any]]:
        """The stored record of each of *edge_ids* that is in the store."""
        records: dict[str, dict[str, Any]] = {}
        for start in range(0, len(edge_ids), 500):  # under SQLite's parameter limit
            chunk = list(edge_ids[start : start + 500])
            placeholders = ",".join("?" * len(chunk))
            for edge_id, payload in self._conn.execute(
                f"SELECT edge_id, payload FROM lineage_edges WHERE edge_id IN ({placeholders})",
                chunk,
            ):
                records[edge_id] = edge_record_from_payload(payload)
        return records

    def all_nodes(self, *, limit: int = 250_000) -> list[dict[str, Any]]:
        """Every lineage node as a dict, ordered by ``node_id`` (ADR-0212).

        Whole-graph read surface for the analytics layer. Unlike the rooted
        traversals, ``payload`` is returned parsed (a dict, not JSON text).
        Raises :class:`LineageGraphTooLargeError` above *limit*.
        """
        (count,) = self._conn.execute(
            "SELECT COUNT(*) FROM lineage_nodes"
        ).fetchone()
        if count > limit:
            raise LineageGraphTooLargeError(
                f"lineage graph has {count} nodes, exceeding the {limit}-node bound"
            )
        rows = self._conn.execute(
            """
            SELECT node_id, kind, ref, first_seen_capsule_run_id, payload
            FROM lineage_nodes ORDER BY node_id
            """
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["payload"] = json.loads(d["payload"])
            out.append(d)
        return out

    def all_edges(self, *, limit: int = 1_000_000) -> list[dict[str, Any]]:
        """Every lineage edge with endpoint ids, canonically ordered (ADR-0212).

        Ordered by ``(source_id, target_id, edge_type, edge_id)`` so downstream
        exports are byte-stable. ``payload`` is the parsed full edge dict and
        round-trips ``facets`` (ADR-0090), like :meth:`edges_for_nodes`.
        Raises :class:`LineageGraphTooLargeError` above *limit*.
        """
        (count,) = self._conn.execute(
            "SELECT COUNT(*) FROM lineage_edges"
        ).fetchone()
        if count > limit:
            raise LineageGraphTooLargeError(
                f"lineage graph has {count} edges, exceeding the {limit}-edge bound"
            )
        rows = self._conn.execute(
            """
            SELECT edge_id, edge_type, source_id, target_id, capsule_run_id,
                   confidence, created_at, payload
            FROM lineage_edges
            ORDER BY source_id, target_id, edge_type, edge_id
            """
        ).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["payload"] = json.loads(d["payload"])
            out.append(d)
        return out

    def blast_radius(
        self, ref: str, kind: str | None = None, depth: int = 5,
        edge_type: EdgeTypeFilter = None, *, limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Descendants of *ref* up to *depth* hops: what depends on it (impact).

        *kind* disambiguates a ref shared by nodes of different kinds;
        *edge_type* (one type or a collection) restricts the whole traversal.
        At most *limit* nodes are returned, in no set order.
        """
        start = self._node_id_for_ref(ref, kind)
        if start is None:
            return []
        root_filter, et_param = _edge_type_clause(edge_type, "edge_type")
        edge_filter, _ = _edge_type_clause(edge_type, "e.edge_type")
        # A walk holds one row per node and depth, so one that finds fewer than *limit*
        # nodes never reaches the inner bound, and one that reaches it has *limit* nodes.
        params: tuple[Any, ...] = (
            start, *et_param, depth, *et_param,
            *((-1, -1) if limit is None else (limit * depth, limit)),
        )
        rows = self._conn.execute(
            f"""
            WITH RECURSIVE blast(source_id, depth) AS (
                SELECT source_id, 1
                FROM lineage_edges WHERE target_id = ? {root_filter}
                UNION
                SELECT e.source_id, b.depth + 1
                FROM lineage_edges e JOIN blast b ON e.target_id = b.source_id
                WHERE b.depth < ? {edge_filter}
                LIMIT ?
            )
            SELECT DISTINCT n.node_id, n.kind, n.ref, n.payload
            FROM blast JOIN lineage_nodes n ON n.node_id = blast.source_id
            LIMIT ?
            """,
            params,
        ).fetchall()
        return self._rows_to_dicts(rows)

    def provenance(
        self, ref: str, kind: str | None = None, depth: int = 5,
        edge_type: EdgeTypeFilter = None, *, limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """Ancestors of *ref* up to *depth* hops: what it was derived from.

        *kind* disambiguates a ref shared by nodes of different kinds;
        *edge_type* (one type or a collection) restricts the whole traversal.
        At most *limit* nodes are returned, in no set order.
        """
        start = self._node_id_for_ref(ref, kind)
        if start is None:
            return []
        root_filter, et_param = _edge_type_clause(edge_type, "edge_type")
        edge_filter, _ = _edge_type_clause(edge_type, "e.edge_type")
        # A walk holds one row per node and depth, so one that finds fewer than *limit*
        # nodes never reaches the inner bound, and one that reaches it has *limit* nodes.
        params: tuple[Any, ...] = (
            start, *et_param, depth, *et_param,
            *((-1, -1) if limit is None else (limit * depth, limit)),
        )
        rows = self._conn.execute(
            f"""
            WITH RECURSIVE prov(target_id, depth) AS (
                SELECT target_id, 1
                FROM lineage_edges WHERE source_id = ? {root_filter}
                UNION
                SELECT e.target_id, p.depth + 1
                FROM lineage_edges e JOIN prov p ON e.source_id = p.target_id
                WHERE p.depth < ? {edge_filter}
                LIMIT ?
            )
            SELECT DISTINCT n.node_id, n.kind, n.ref, n.payload
            FROM prov JOIN lineage_nodes n ON n.node_id = prov.target_id
            LIMIT ?
            """,
            params,
        ).fetchall()
        return self._rows_to_dicts(rows)

    def cut_by_depth(
        self, ref: str, kind: str | None = None, depth: int = 5,
        edge_type: EdgeTypeFilter = None, *, downstream: bool = False,
        limit: int | None = None,
    ) -> bool:
        """Does the depth limit leave nodes out of :meth:`provenance`?

        With *downstream*, the same question about :meth:`blast_radius`.
        *limit* bounds both walks; the answer holds when the walk itself is under it.
        """
        walk = self.blast_radius if downstream else self.provenance
        return len(walk(ref, kind, depth + 1, edge_type, limit=limit)) > len(
            walk(ref, kind, depth, edge_type, limit=limit)
        )

    def replay_chain(
        self, run_id: str, max_steps: int = 100, *, limit: int | None = None
    ) -> list[dict[str, Any]]:
        """The runs *run_id* was replayed from, following ``replayed_from`` edges.

        At most *max_steps* steps (:meth:`replay_chain_cut` says whether that left any
        out); each row also carries its ``step``. A run replayed from several runs has a
        row per path, so the rows can double at each step: *limit* keeps the nearest.
        """
        start = self._node_id_for_ref(run_id, "run")
        if start is None:
            return []
        rows = self._conn.execute(
            """
            WITH RECURSIVE chain AS (
                SELECT source_id, target_id, 1 AS step,
                       ',' || source_id || ',' || target_id || ',' AS path
                FROM lineage_edges
                WHERE edge_type = 'replayed_from' AND source_id = ?
                UNION ALL
                SELECT e.source_id, e.target_id, c.step + 1,
                       c.path || e.target_id || ','
                FROM lineage_edges e JOIN chain c ON e.source_id = c.target_id
                WHERE e.edge_type = 'replayed_from' AND c.step < ?
                  AND instr(c.path, ',' || e.target_id || ',') = 0
                LIMIT ?
            )
            SELECT n.node_id, n.kind, n.ref, n.payload, c.step
            FROM chain c JOIN lineage_nodes n ON n.node_id = c.target_id
            ORDER BY c.step
            """,
            (start, max_steps, -1 if limit is None else limit),
        ).fetchall()
        return self._rows_to_dicts(rows)

    def replay_chain_cut(
        self, run_id: str, max_steps: int = 100, *, limit: int | None = None
    ) -> bool:
        """Does :meth:`replay_chain` stop before the end of the chain?

        *limit* bounds both walks; the answer holds when the chain itself is under it.
        """
        return len(self.replay_chain(run_id, max_steps + 1, limit=limit)) > len(
            self.replay_chain(run_id, max_steps, limit=limit)
        )

    def insert_edge(self, edge: LineageEdge) -> None:
        """Persist *edge* and its implied nodes idempotently using ``INSERT OR IGNORE``."""
        with self._conn:
            self.insert_edge_uncommitted(self._conn, edge)

    @staticmethod
    def ensure_schema(conn: sqlite3.Connection) -> None:
        """Create the lineage tables on *conn*. Commits any open transaction."""
        conn.executescript(_DDL)

    @staticmethod
    def insert_edge_uncommitted(conn: sqlite3.Connection, edge: LineageEdge) -> None:
        """:meth:`insert_edge` on the caller's connection; the caller commits."""
        src_node = _make_node_from_edge_dict(edge.source)
        tgt_node = _make_node_from_edge_dict(edge.target)
        for node in {src_node.node_id: src_node, tgt_node.node_id: tgt_node}.values():
            conn.execute(
                """
                INSERT OR IGNORE INTO lineage_nodes
                    (node_id, kind, ref, first_seen_capsule_run_id, payload)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    node.node_id,
                    node.kind,
                    node.ref,
                    node.first_seen_capsule_run_id,
                    json.dumps(node.payload),
                ),
            )
        conn.execute(
            """
            INSERT OR IGNORE INTO lineage_edges
                (edge_id, edge_type, source_id, target_id,
                 capsule_run_id, confidence, created_at, payload)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                edge.edge_id,
                edge.edge_type,
                src_node.node_id,
                tgt_node.node_id,
                edge.capsule_run_id,
                edge.confidence,
                edge.created_at,
                json.dumps(edge.as_dict()),
            ),
        )

    def build_hot_index(self, max_nodes: int = 100_000) -> Any:
        """Construct an optional hot in-memory impact index from this store.

        Additive, opt-in (ADR-0083, gap-013): nothing calls this by default. The
        returned :class:`~novafabric.lineage._index.HotLineageIndex` is a derived,
        rebuildable cache whose ``query_blast_radius`` matches :meth:`blast_radius`.
        The durable store remains the single source of truth.
        """
        from novafabric.lineage._index import build_hot_index

        return build_hot_index(self, max_nodes=max_nodes)

    def time_travel(
        self, ref: str, asof: str, kind: str | None = None, limit: int = 5000,
        depth: int = 1,
    ) -> list[dict[str, Any]]:
        """Edges near *ref* created at or before *asof*, oldest first (at most *limit*).

        *depth* 1 is the edges touching *ref*. Each further hop goes on in the same
        direction, upstream or downstream, over edges that existed at *asof*.

        *asof* is ISO-8601, compared as an instant (any offset; none means UTC).
        Raises :class:`ValueError` when it is not a timestamp.
        """
        cutoff = _utc_instant(asof)
        self._conn.create_function("nova_instant", 1, _stored_instant, deterministic=True)
        node_id = self._node_id_for_ref(ref, kind)
        if node_id is None:
            return []
        rows = self._conn.execute(
            """
            WITH RECURSIVE up(node, hop) AS (
                SELECT ?, 0
                UNION
                SELECT e.target_id, up.hop + 1
                FROM lineage_edges e JOIN up ON e.source_id = up.node
                WHERE up.hop < ? AND nova_instant(e.created_at) <= ?
            ), down(node, hop) AS (
                SELECT ?, 0
                UNION
                SELECT e.source_id, down.hop + 1
                FROM lineage_edges e JOIN down ON e.target_id = down.node
                WHERE down.hop < ? AND nova_instant(e.created_at) <= ?
            )
            SELECT e.edge_id, e.edge_type, e.confidence, e.created_at,
                   ns.node_id AS source_node_id, ns.kind AS source_kind, ns.ref AS source_ref,
                   nt.node_id AS target_node_id, nt.kind AS target_kind, nt.ref AS target_ref
            FROM lineage_edges e
            JOIN lineage_nodes ns ON ns.node_id = e.source_id
            JOIN lineage_nodes nt ON nt.node_id = e.target_id
            WHERE (e.source_id IN (SELECT node FROM up)
                   OR e.target_id IN (SELECT node FROM down))
              AND nova_instant(e.created_at) <= ?
            ORDER BY nova_instant(e.created_at), e.edge_id
            LIMIT ?
            """,
            (node_id, depth - 1, cutoff, node_id, depth - 1, cutoff, cutoff, limit),
        ).fetchall()
        return self._rows_to_dicts(rows)
