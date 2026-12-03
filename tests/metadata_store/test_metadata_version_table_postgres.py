"""The MetadataStore track's own version table on Postgres, where the tracks collide.

In server mode the Helm chart and the compose stack point ``NOVAFABRIC_METADATA_DSN``
and ``NOVAFABRIC_POSTGRES_DSN`` at the same database. These tests run both tracks
the way the container init does (MetadataStore track first, then the registry
track) against a throwaway database per test, and check the states upgrade-guide
§4b describes: fresh, stamped by an earlier build (the move happens), already
moved (no-op), ambiguous (refused), and a server-mode database the server
bootstrapped itself (the migrations take it over without losing rows).

Needs the ``postgres_url`` container fixture (``NOVA_TEST_POSTGRES_DSN`` or
testcontainers); skipped without one.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from urllib.parse import urlparse, urlunparse

import pytest

psycopg = pytest.importorskip("psycopg")

from novafabric.metadata_store.cli import run_alembic_upgrade  # noqa: E402
from novafabric.migrations.registry_track import (  # noqa: E402
    script_head,
    upgrade_registry_to_head,
)
from novafabric.server import schema_skew  # noqa: E402

from .test_metadata_version_table import REVERSE_MOVE_SQL, _metadata_head  # noqa: E402

#: Everything the registry track creates (upgrade-guide §4b's second query).
_REGISTRY_TABLES = (
    "schema_version",
    "assets",
    "eval_results",
    "lineage_nodes",
    "lineage_edges",
    "approvals",
)


@pytest.fixture()
def fresh_dsn(postgres_url: str) -> Iterator[str]:
    """A new, empty database on the session's server; dropped afterwards."""
    from psycopg import sql

    name = f"nova_vt_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(postgres_url, autocommit=True) as conn:
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    try:
        yield urlunparse(urlparse(postgres_url)._replace(path=f"/{name}"))
    finally:
        with psycopg.connect(postgres_url, autocommit=True) as conn:
            conn.execute(
                sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name))
            )


def _metadata(dsn: str) -> tuple[bool, str]:
    return run_alembic_upgrade("postgres", dsn=dsn)


def _registry(dsn: str) -> None:
    upgrade_registry_to_head("postgres", dsn)


def _stamps(dsn: str, table: str) -> list[str] | None:
    with psycopg.connect(dsn) as conn:
        exists = conn.execute("SELECT to_regclass(%s)", (table,)).fetchone()
        if exists is None or exists[0] is None:
            return None
        return sorted(r[0] for r in conn.execute(f"SELECT version_num FROM {table}"))  # noqa: S608


def _registry_tables(dsn: str) -> list[str]:
    with psycopg.connect(dsn) as conn:
        rows = conn.execute(
            "SELECT table_name FROM information_schema.tables "
            "WHERE table_schema = 'public' AND table_name = ANY(%s)",
            (list(_REGISTRY_TABLES),),
        ).fetchall()
    return sorted(r[0] for r in rows)


def _guard(dsn: str) -> schema_skew.SkewReport:
    return schema_skew.compare_revisions("postgres", dsn)


def _legacy(dsn: str) -> None:
    """The state an earlier chart/entrypoint left: MetadataStore head in alembic_version."""
    ok, detail = _metadata(dsn)
    assert ok, detail
    with psycopg.connect(dsn) as conn:
        for statement in REVERSE_MOVE_SQL:
            conn.execute(statement)
    assert _stamps(dsn, "alembic_version") == [_metadata_head("postgres")]
    assert _stamps(dsn, "alembic_version_metadata") is None


@pytest.mark.parametrize("order", ["metadata-first", "registry-first"])
def test_fresh_database_both_tracks_either_order_pass_the_guard(fresh_dsn: str, order: str) -> None:
    if order == "metadata-first":
        ok, detail = _metadata(fresh_dsn)
        assert ok, detail
        _registry(fresh_dsn)
    else:
        _registry(fresh_dsn)
        ok, detail = _metadata(fresh_dsn)
        assert ok, detail
    assert _stamps(fresh_dsn, "alembic_version") == [script_head("postgres")]
    assert _stamps(fresh_dsn, "alembic_version_metadata") == [_metadata_head("postgres")]
    report = _guard(fresh_dsn)
    assert report.status == schema_skew.STATUS_OK, report


def test_database_stamped_by_an_earlier_container_is_moved_then_repaired(fresh_dsn: str) -> None:
    """The §4b state (``v005`` in alembic_version, no registry tables) heals itself."""
    _legacy(fresh_dsn)
    assert _registry_tables(fresh_dsn) == []
    assert _guard(fresh_dsn).status == schema_skew.STATUS_AHEAD  # the old crash loop

    ok, detail = _metadata(fresh_dsn)  # the container's first step: the move
    assert ok, detail
    assert _stamps(fresh_dsn, "alembic_version") == []
    assert _stamps(fresh_dsn, "alembic_version_metadata") == [_metadata_head("postgres")]

    _registry(fresh_dsn)  # second step: the registry track from base
    assert _registry_tables(fresh_dsn) == sorted(_REGISTRY_TABLES)
    assert _guard(fresh_dsn).status == schema_skew.STATUS_OK


def test_an_already_moved_database_is_a_no_op(fresh_dsn: str) -> None:
    for _ in range(2):
        ok, detail = _metadata(fresh_dsn)
        assert ok, detail
        _registry(fresh_dsn)
    assert _stamps(fresh_dsn, "alembic_version") == [script_head("postgres")]
    assert _stamps(fresh_dsn, "alembic_version_metadata") == [_metadata_head("postgres")]


def test_an_ambiguous_database_is_refused_and_left_unchanged(fresh_dsn: str) -> None:
    ok, detail = _metadata(fresh_dsn)
    assert ok, detail
    head = _metadata_head("postgres")
    with psycopg.connect(fresh_dsn) as conn:
        conn.execute("CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL PRIMARY KEY)")
        conn.execute("INSERT INTO alembic_version VALUES (%s)", (head,))

    ok, detail = _metadata(fresh_dsn)
    assert not ok
    assert "Refusing to migrate" in detail
    assert _stamps(fresh_dsn, "alembic_version") == [head]
    assert _stamps(fresh_dsn, "alembic_version_metadata") == [head]


def test_a_server_bootstrapped_database_is_taken_over_without_losing_rows(
    fresh_dsn: str,
) -> None:
    """The fixed chart's state: registry stamp, MetadataStore tables from bootstrap()."""
    from novafabric.metadata_store.postgres import PostgresMetadataStore

    _registry(fresh_dsn)
    store = PostgresMetadataStore(fresh_dsn)
    store.bootstrap()
    tenant = uuid.uuid4()
    run_ids = [uuid.uuid4() for _ in range(3)]
    with store.begin_tenant_context(tenant) as scoped:
        for run_id in run_ids:
            scoped.register_run(run_id, tenant)

    ok, detail = _metadata(fresh_dsn)
    assert ok, detail
    _registry(fresh_dsn)

    assert _stamps(fresh_dsn, "alembic_version") == [script_head("postgres")]
    assert _stamps(fresh_dsn, "alembic_version_metadata") == [_metadata_head("postgres")]
    with psycopg.connect(fresh_dsn) as conn:
        kind = conn.execute("SELECT relkind FROM pg_class WHERE relname = 'runs'").fetchone()
        assert kind == ("p",)  # partitioned by the migrations, unlike bootstrap()'s table
    with store.begin_tenant_context(tenant) as scoped:
        for run_id in run_ids:
            assert scoped.lookup_run(run_id, tenant) is not None
    assert _guard(fresh_dsn).status == schema_skew.STATUS_OK


@pytest.mark.parametrize("start", ["fresh", "legacy"])
@pytest.mark.parametrize("attempt", range(3))
def test_two_concurrent_init_containers_both_succeed(
    fresh_dsn: str, start: str, attempt: int
) -> None:
    """The advisory lock serializes two MetadataStore runs started together.

    Without it, the loser of the race failed on ``CREATE TABLE
    alembic_version_metadata`` (UniqueViolation) even though the final state
    was right. Each run is a separate ``alembic`` child process, as in two init
    containers.
    """
    from concurrent.futures import ThreadPoolExecutor

    if start == "legacy":
        _legacy(fresh_dsn)
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(lambda _: _metadata(fresh_dsn), range(2)))
    for ok, detail in results:
        assert ok, detail
    assert _stamps(fresh_dsn, "alembic_version_metadata") == [_metadata_head("postgres")]
    assert _stamps(fresh_dsn, "alembic_version") in ([], None)
