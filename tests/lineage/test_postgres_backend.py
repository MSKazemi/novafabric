# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""PostgresLineageStore — behavioural parity with the reference SqliteLineageStore.

The Postgres backend must give byte-for-byte the same query answers as the
SQLite reference on the same graph (ADR-0053 Phase 6). This tier uses a real
Postgres via testcontainers; it skips when Docker/testcontainers is unavailable.
The 10M-edge p99<500ms promotion benchmark is a separate, infra-heavy gate and
is NOT asserted here — this proves *correctness*, not scale.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from _docker_image import started_container

from lineage import contract
from novafabric.lineage._types import LineageEdge
from novafabric.lineage.backends.sqlite import SqliteLineageStore


@pytest.fixture(scope="module")
def postgres_dsn():
    try:
        from testcontainers.community.postgres import PostgresContainer
    except ImportError:
        pytest.skip("testcontainers not installed — skipping Postgres lineage tests")
    with started_container(
        "Postgres container", lambda: PostgresContainer("postgres:16-alpine")
    ) as container:
        url = container.get_connection_url()
        url = url.replace("postgresql+psycopg2://", "postgresql+psycopg://")
        yield url.replace("postgresql+psycopg://", "postgresql://")


def _run(rid: str) -> dict:
    return {"kind": "run", "run_id": rid}


def _asset(ref: str) -> dict:
    return {"kind": "asset", "asset_ref": ref, "registry": "local"}


def _graph_edges() -> list[LineageEdge]:
    """A small graph: a replay chain D->C->B->A plus a run->asset production."""
    return [
        LineageEdge(edge_type="consumed", source=_run("01RUNA"),
                    target=_asset("model:foo@1.0.0"), confidence="high",
                    capsule_run_id="01RUNA"),
        LineageEdge(edge_type="replayed_from", source=_run("01RUNB"),
                    target=_run("01RUNA"), confidence="high", capsule_run_id="01RUNB"),
        LineageEdge(edge_type="replayed_from", source=_run("01RUNC"),
                    target=_run("01RUNB"), confidence="high", capsule_run_id="01RUNC"),
        LineageEdge(edge_type="replayed_from", source=_run("01RUND"),
                    target=_run("01RUNC"), confidence="high", capsule_run_id="01RUND"),
    ]


def _refs(rows: list[dict]) -> set[str]:
    return {r["ref"] for r in rows}


def _load(store) -> None:
    for edge in _graph_edges():
        store.insert(edge)


@pytest.fixture
def pg_store(postgres_dsn):
    from novafabric.lineage.backends.postgres import PostgresLineageStore

    store = PostgresLineageStore(postgres_dsn)
    # Isolate each test: the module-scoped container shares one DB, and
    # LineageEdge.edge_id is a fresh ULID per construction, so without a reset
    # re-`_load` across tests would pile up duplicate-payload edges (parity with
    # the SQLite fixture, which gets a fresh tmp_path DB each test).
    store._conn.execute("TRUNCATE lineage_edges, lineage_nodes")
    _load(store)
    return store


@pytest.fixture
def sqlite_store(tmp_path: Path):
    store = SqliteLineageStore(db_path=tmp_path / "lineage.db")
    _load(store)
    return store


class TestPostgresParity:
    def test_provenance_matches_sqlite(self, pg_store, sqlite_store) -> None:
        assert _refs(pg_store.provenance("01RUNA", depth=5)) == _refs(
            sqlite_store.provenance("01RUNA", depth=5)
        )

    def test_blast_radius_matches_sqlite(self, pg_store, sqlite_store) -> None:
        assert _refs(pg_store.blast_radius("01RUNA", max_depth=5)) == _refs(
            sqlite_store.blast_radius("01RUNA", max_depth=5)
        )

    def test_replay_chain_matches_sqlite(self, pg_store, sqlite_store) -> None:
        pg = pg_store.replay_chain("01RUND")
        sq = sqlite_store.replay_chain("01RUND")
        # same nodes, same order (replay_chain is step-ordered)
        assert [r["ref"] for r in pg] == [r["ref"] for r in sq]
        assert [r["ref"] for r in pg] == ["01RUNC", "01RUNB", "01RUNA"]

    def test_blast_radius_depth_bound(self, pg_store, sqlite_store) -> None:
        assert _refs(pg_store.blast_radius("01RUNA", max_depth=1)) == _refs(
            sqlite_store.blast_radius("01RUNA", max_depth=1)
        )


class TestPostgresBehaviour:
    def test_unknown_run_returns_empty(self, pg_store) -> None:
        assert pg_store.provenance("nope", depth=5) == []
        assert pg_store.blast_radius("nope", max_depth=5) == []
        assert pg_store.replay_chain("nope") == []

    def test_insert_is_idempotent(self, pg_store) -> None:
        # Re-inserting the same edges must not duplicate nodes/edges.
        before = pg_store.blast_radius("01RUNA", max_depth=5)
        _load(pg_store)
        after = pg_store.blast_radius("01RUNA", max_depth=5)
        assert _refs(before) == _refs(after)

    def test_statement_timeout_cancels_a_slow_read(self, postgres_dsn) -> None:
        """On a real server the bound cancels the read and the named error surfaces."""
        from novafabric.lineage.backends.postgres import (
            LineageQueryTimeoutError,
            PostgresLineageStore,
        )

        store = PostgresLineageStore(postgres_dsn, statement_timeout_ms=100)
        try:
            with pytest.raises(LineageQueryTimeoutError) as info:
                store._read("SELECT pg_sleep(2)", ())
            assert "pg_sleep" not in str(info.value)
            # The bound was transaction-scoped: the session is unchanged afterwards,
            # and the connection is still usable.
            row = store._conn.execute("SHOW statement_timeout").fetchone()
            assert row is not None and row[0] == "0"
            assert store.provenance("nope", depth=1) == []
        finally:
            store.close()

    def test_statement_timeout_zero_lets_a_slow_read_finish(self, postgres_dsn) -> None:
        from novafabric.lineage.backends.postgres import PostgresLineageStore

        store = PostgresLineageStore(postgres_dsn, statement_timeout_ms=0)
        try:
            assert store._read("SELECT pg_sleep(0.3), 1", ())[0][1] == 1
        finally:
            store.close()


class TestPurge:
    """What a retention purge removes (``novafabric.lineage._postgres_erase``)."""

    @staticmethod
    def _forget(dsn: str, *run_ids: str) -> set[str]:
        from novafabric.lineage._postgres_erase import forget_runs

        erased = forget_runs(
            dsn, list(run_ids), statement_timeout_ms=5000, lock_timeout_ms=500
        )
        assert not erased.has_metadata
        return erased.in_doubt

    @staticmethod
    def _state(store) -> tuple[set[str], set[str]]:
        edges = store._conn.execute("SELECT capsule_run_id FROM lineage_edges").fetchall()
        nodes = store._conn.execute("SELECT ref FROM lineage_nodes").fetchall()
        return {r[0] for r in edges}, {r[0] for r in nodes}

    def test_only_the_runs_own_edges_and_unused_nodes_go(self, postgres_dsn, pg_store) -> None:
        # The end of the chain: no other run names it.
        assert self._forget(postgres_dsn, "01RUND") == set()
        edges, nodes = self._state(pg_store)
        assert edges == {"01RUNA", "01RUNB", "01RUNC"}
        assert "01RUND" not in nodes and "01RUNC" in nodes

        # A child's edge still names its purged parent.
        assert self._forget(postgres_dsn, "01RUNA") == set()
        edges, nodes = self._state(pg_store)
        assert edges == {"01RUNB", "01RUNC"}
        assert nodes == {"01RUNA", "01RUNB", "01RUNC"}

    def test_the_result_matches_the_local_graph(self, postgres_dsn, pg_store, tmp_path) -> None:
        import sqlite3

        from novafabric.lineage._store import remove_run_lineage

        path = tmp_path / "local.db"
        local = SqliteLineageStore(db_path=path)
        _load(local)
        conn = sqlite3.connect(path)
        for run_id in ("01RUNB", "01RUND"):
            remove_run_lineage(conn, run_id)
        conn.commit()
        self._forget(postgres_dsn, "01RUNB", "01RUND")

        edges, nodes = self._state(pg_store)
        assert edges == {r[0] for r in conn.execute("SELECT capsule_run_id FROM lineage_edges")}
        assert nodes == {r[0] for r in conn.execute("SELECT ref FROM lineage_nodes")}
        conn.close()

    def test_tables_out_of_reach_keep_the_run_in_doubt(self, postgres_dsn, pg_store) -> None:
        pg_store._conn.execute("CREATE SCHEMA other CREATE TABLE lineage_edges (x int)")
        try:
            assert self._forget(postgres_dsn, "01RUND") == {"01RUND"}
        finally:
            pg_store._conn.execute("DROP SCHEMA other CASCADE")

    def test_an_edge_of_an_old_folder_name_keeps_the_run_in_doubt(
        self, postgres_dsn, pg_store
    ) -> None:
        pg_store._conn.execute(
            "UPDATE lineage_edges SET capsule_run_id = 'folder' WHERE capsule_run_id = '01RUND'"
        )
        assert self._forget(postgres_dsn, "01RUND") == {"01RUND"}

    def test_metadata_tables_are_seen(self, postgres_dsn, pg_store) -> None:
        from novafabric.lineage._postgres_erase import forget_runs

        pg_store._conn.execute("CREATE TABLE capsules (run_id uuid)")
        try:
            erased = forget_runs(
                postgres_dsn, ["01RUND"], statement_timeout_ms=5000, lock_timeout_ms=500
            )
            assert erased.has_metadata
        finally:
            pg_store._conn.execute("DROP TABLE capsules")

    def test_an_import_that_has_not_committed_is_waited_for(self, postgres_dsn, pg_store) -> None:
        import psycopg

        with psycopg.connect(postgres_dsn) as writer:
            writer.execute(
                "INSERT INTO lineage_nodes VALUES ('n', 'asset', 'n', NULL, '{}')"
            )
            with pytest.raises(psycopg.errors.LockNotAvailable):
                self._forget(postgres_dsn, "01RUND")
            writer.rollback()

    def test_a_locked_row_changes_nothing(self, postgres_dsn, pg_store) -> None:
        import psycopg

        before = self._state(pg_store)
        with psycopg.connect(postgres_dsn) as holder:
            holder.execute("SELECT 1 FROM lineage_edges FOR UPDATE")
            with pytest.raises(psycopg.errors.LockNotAvailable):
                self._forget(postgres_dsn, "01RUND")
        assert self._state(pg_store) == before


# ---------------------------------------------------------------------------
# The shared backend contract
# ---------------------------------------------------------------------------
# The parity classes above compare Postgres to SQLite. That is a good check but
# an incomplete one: a differential assertion cannot say which side is wrong when
# the two disagree, and it cannot run at all on a machine with one backend. The
# contract states the expected answers absolutely, and is the same contract the
# embedded backends run on a laptop with no container.


class TestPostgresLineageContract:
    @pytest.mark.parametrize("check", contract.contract_params())
    def test_contract(self, check: str, pg_store) -> None:
        contract.CONTRACT_CHECKS[check](pg_store)
