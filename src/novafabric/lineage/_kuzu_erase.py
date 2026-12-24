"""Remove purged runs from a KuzuDB lineage file. Experimental.

Two writers fill such a file, each with its own tables: ``nova lineage consume``
(``LineageNode``/``LineageEdge``) and :class:`~novafabric.lineage.backends.kuzu.KuzuLineageStore`
(``Node``/``LEDGE``). Open the file in a worker process only
(:mod:`novafabric.kg.worker`): a damaged one can end the process.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import suppress
from pathlib import Path
from typing import Any

from novafabric._sqlite_util import refuse_database_in_sealed_capsule

#: Edge type of ``nova lineage consume`` -> the end that is the run whose event it is.
_RECORDED_BY = {"SPAWNED_BY": "b", "PRODUCED": "a", "CONSUMED_BY": "b"}

#: (node table, its key, edge table) of each writer.
_CONSUMER = ("LineageNode", "id", "LineageEdge")
_LIBRARY = ("Node", "node_id", "LEDGE")


class KuzuLineageEraser:
    """One KuzuDB lineage file, open for removing runs. Creates no file and no table."""

    def __init__(self, db_path: str | Path) -> None:
        path = Path(db_path)
        refuse_database_in_sealed_capsule(path)
        if not path.is_file():
            raise FileNotFoundError(f"no KuzuDB lineage file at {path}")
        import kuzu  # noqa: PLC0415 — an optional extra

        self._db = kuzu.Database(str(path))
        self._conn = kuzu.Connection(self._db)

    def close(self) -> None:
        """Close the connection, then the database."""
        self._conn.close()
        self._db.close()

    def forget_runs(self, run_ids: list[str]) -> None:
        """Remove the edges *run_ids* recorded, then their nodes that no edge uses.

        An edge that another run recorded stays, with the nodes it uses: a child's
        ``SPAWNED_BY`` edge still names its purged parent. All of it is one
        transaction: a failure changes nothing.

        Raises:
            ValueError: the file has a table, or an edge of these runs has a type,
                that this does not know how to clear.
        """
        tables = {str(row[0]) for row in self._rows("CALL show_tables() RETURN name")}
        unknown = tables - {*_CONSUMER, *_LIBRARY}
        if unknown:
            raise ValueError(f"unknown tables {sorted(unknown)}: nothing was removed")
        self._conn.execute("BEGIN TRANSACTION")
        try:
            for run_id in run_ids:
                if _CONSUMER[2] in tables:
                    self._forget_consumed(run_id)
                if _LIBRARY[2] in tables:
                    self._forget(_LIBRARY, "e.capsule_run_id = $run", run_id)
        except BaseException:
            with suppress(RuntimeError):  # Kuzu may have rolled back already
                self._conn.execute("ROLLBACK")
            raise
        self._conn.execute("COMMIT")

    def _forget_consumed(self, run_id: str) -> None:
        """These edges do not name the run that recorded them: its type tells the end."""
        other = list(
            self._rows(
                "MATCH (a:LineageNode)-[e:LineageEdge]->(b:LineageNode) "
                "WHERE (a.id = $run OR b.id = $run) AND NOT e.edge_type IN $types "
                "RETURN DISTINCT e.edge_type",
                {"run": run_id, "types": sorted(_RECORDED_BY)},
            )
        )
        if other:
            raise ValueError(f"edges of unknown type {other[0][0]!r}: nothing was removed")
        for edge_type, end in _RECORDED_BY.items():
            # The type is one of the constants above, never input.
            where = f"e.edge_type = '{edge_type}' AND {end}.id = $run"
            self._forget(_CONSUMER, where, run_id)

    def _forget(self, names: tuple[str, str, str], where: str, run_id: str) -> None:
        """Delete the edges that match *where*, and their ends left without an edge."""
        node, key, edge = names
        match = f"MATCH (a:{node})-[e:{edge}]->(b:{node}) WHERE {where} "
        ends = {
            end
            for row in self._rows(f"{match}RETURN a.{key}, b.{key}", {"run": run_id})
            for end in row
        }
        self._conn.execute(f"{match}DELETE e", {"run": run_id})
        for end in sorted(ends):
            self._conn.execute(
                f"MATCH (n:{node}) WHERE n.{key} = $id "
                f"AND NOT EXISTS {{ MATCH (n)-[:{edge}]-(:{node}) }} DELETE n",
                {"id": end},
            )

    def _rows(self, query: str, params: dict[str, Any] | None = None) -> Iterator[list[Any]]:
        result: Any = self._conn.execute(query, params or {})
        while result.has_next():
            yield result.get_next()
