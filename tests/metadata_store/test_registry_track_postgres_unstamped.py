"""The Postgres registry track takes over a database whose tables already exist.

``nova migrate-to-postgres`` and the Postgres lineage store create the registry tables
(``assets``, ``eval_results``, ``lineage_nodes``, ``lineage_edges`` and their indexes) with
``CREATE ... IF NOT EXISTS`` and no Alembic stamp. The SQLite track (s0001/s0002) always used
``IF NOT EXISTS``; the Postgres track (p0001/p0002) used plain ``CREATE TABLE``, so
``nova db upgrade --track registry --backend postgres`` on such a database failed with
``DuplicateTable`` and rolled back, and the database could never be stamped.

The offline-SQL tests need no database. The others need the ``postgres_url`` container
fixture (``NOVA_TEST_POSTGRES_DSN`` or testcontainers) and are skipped without one.
"""

from __future__ import annotations

import io
import uuid
from collections.abc import Iterator
from typing import Any
from urllib.parse import urlparse, urlunparse

import pytest

from novafabric.migrations.registry_track import (
    registry_alembic_config,
    script_head,
    upgrade_registry_to_head,
)

#: Every table the registry track creates up to p0002.
_TABLES = ("schema_version", "assets", "eval_results", "lineage_nodes", "lineage_edges", "approvals")
#: Every index p0001 creates.
_INDEXES = (
    "lineage_edges_source",
    "lineage_edges_target",
    "lineage_edges_capsule",
    "lineage_nodes_ref",
    "lineage_nodes_kind_ref",
)


def _offline_sql(target: str) -> str:
    """The SQL ``alembic upgrade <target> --sql`` emits for the Postgres track."""
    from alembic import command

    cfg = registry_alembic_config("postgres", url="postgresql://nova@localhost/nova")
    buf = io.StringIO()
    cfg.output_buffer = buf
    command.upgrade(cfg, target, sql=True)
    return buf.getvalue()


def test_offline_sql_creates_every_table_if_not_exists() -> None:
    sql = _offline_sql("p0002")
    for table in _TABLES:
        assert f"CREATE TABLE IF NOT EXISTS {table} " in sql, table
        assert f"CREATE TABLE {table} " not in sql, table


def test_offline_sql_creates_every_index_if_not_exists() -> None:
    sql = _offline_sql("p0002")
    for index in _INDEXES:
        assert f"CREATE INDEX IF NOT EXISTS {index} " in sql, index
        assert f"CREATE INDEX {index} " not in sql, index


def test_offline_sql_keeps_the_constraints() -> None:
    """IF NOT EXISTS must not drop the unique and foreign-key constraints of a fresh table."""
    sql = _offline_sql("p0001")
    assert "UNIQUE (name, version)" in sql
    assert "UNIQUE (kind, ref)" in sql
    assert "FOREIGN KEY(asset_id) REFERENCES assets (id)" in sql


# ── Live Postgres ───────────────────────────────────────────────────────────


@pytest.fixture()
def fresh_dsn(postgres_url: str) -> Iterator[str]:
    """A new, empty database on the session's server; dropped afterwards."""
    psycopg = pytest.importorskip("psycopg")
    from psycopg import sql

    name = f"nova_rt_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(postgres_url, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        yield urlunparse(urlparse(postgres_url)._replace(path=f"/{name}"))
    finally:
        with psycopg.connect(postgres_url, autocommit=True) as conn:
            conn.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name))
            )


def _connect(dsn: str) -> Any:
    psycopg = pytest.importorskip("psycopg")
    return psycopg.connect(dsn, autocommit=True)


def _stamp(dsn: str) -> list[str]:
    with _connect(dsn) as conn:
        return [r[0] for r in conn.execute("SELECT version_num FROM alembic_version")]


def _columns(dsn: str, table: str) -> set[str]:
    with _connect(dsn) as conn:
        rows = conn.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_schema = current_schema() AND table_name = %s",
            (table,),
        ).fetchall()
    return {r[0] for r in rows}


def _populate_like_migrate_to_postgres(dsn: str) -> None:
    """The unstamped state ``nova migrate-to-postgres`` leaves, with one row per table."""
    from novafabric.storage._migration import _ensure_postgres_schema

    with _connect(dsn) as conn:
        for table in ("assets", "eval_results", "lineage_nodes", "lineage_edges"):
            _ensure_postgres_schema(conn, table)
        conn.execute(
            "INSERT INTO assets (id, name, asset_type, version, spec_json, created_at) "
            "VALUES ('a1', 'agent', 'agent', '1.0.0', '{}', '2026-01-01T00:00:00Z')"
        )
        conn.execute(
            "INSERT INTO lineage_nodes (node_id, kind, ref, payload) "
            "VALUES ('n1', 'model', 'm', '{}'), ('n2', 'run', 'r', '{}')"
        )
        conn.execute(
            "INSERT INTO lineage_edges "
            "(edge_id, edge_type, source_id, target_id, capsule_run_id, created_at, payload) "
            "VALUES ('e1', 'used', 'n1', 'n2', 'run-1', '2026-01-01T00:00:00Z', '{}')"
        )


def test_unstamped_database_from_migrate_to_postgres_is_taken_over(fresh_dsn: str) -> None:
    from novafabric.server import schema_skew

    _populate_like_migrate_to_postgres(fresh_dsn)
    assert schema_skew.compare_revisions("postgres", fresh_dsn).status == (
        schema_skew.STATUS_UNSTAMPED
    )

    upgrade_registry_to_head("postgres", fresh_dsn)

    assert _stamp(fresh_dsn) == [script_head("postgres")]
    with _connect(fresh_dsn) as conn:
        assert conn.execute("SELECT name FROM assets WHERE id = 'a1'").fetchone() == ("agent",)
        assert conn.execute(
            "SELECT site_id FROM lineage_edges WHERE edge_id = 'e1'"
        ).fetchone() == ("local",)
        assert conn.execute("SELECT version FROM schema_version").fetchall() == [(1,)]
    assert "note" in _columns(fresh_dsn, "approvals")
    assert schema_skew.compare_revisions("postgres", fresh_dsn).status == schema_skew.STATUS_OK


def test_tables_from_the_postgres_lineage_store_are_taken_over(fresh_dsn: str) -> None:
    """The lineage store's DDL also creates the five indexes p0001 names."""
    from novafabric.lineage.backends.postgres import PostgresLineageStore

    PostgresLineageStore(fresh_dsn).close()

    upgrade_registry_to_head("postgres", fresh_dsn)

    assert _stamp(fresh_dsn) == [script_head("postgres")]
    assert "site_id" in _columns(fresh_dsn, "lineage_edges")


def test_a_second_upgrade_of_a_taken_over_database_is_a_no_op(fresh_dsn: str) -> None:
    _populate_like_migrate_to_postgres(fresh_dsn)
    upgrade_registry_to_head("postgres", fresh_dsn)
    upgrade_registry_to_head("postgres", fresh_dsn)
    assert _stamp(fresh_dsn) == [script_head("postgres")]


def test_a_fresh_database_still_enforces_the_constraints(fresh_dsn: str) -> None:
    """IF NOT EXISTS changes nothing on an empty database: duplicates and orphans are refused."""
    psycopg = pytest.importorskip("psycopg")
    upgrade_registry_to_head("postgres", fresh_dsn)

    insert_asset = (
        "INSERT INTO assets (id, name, asset_type, version, spec_json, created_at) "
        "VALUES (%s, 'agent', 'agent', '1.0.0', '{}', '2026-01-01T00:00:00Z')"
    )
    with _connect(fresh_dsn) as conn:
        conn.execute(insert_asset, ("a1",))
        with pytest.raises(psycopg.errors.UniqueViolation):
            conn.execute(insert_asset, ("a2",))
        with pytest.raises(psycopg.errors.ForeignKeyViolation):
            conn.execute(
                "INSERT INTO eval_results (id, asset_id, suite_name, passed, run_at) "
                "VALUES ('r1', 'no-such-asset', 's', 1, '2026-01-01T00:00:00Z')"
            )
