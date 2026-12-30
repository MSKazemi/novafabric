"""Migration `v004` — widening the `runs` key, and the downgrade back (RFC-0001).

`v004` rebuilds a partitioned table and copies every row. That is the riskiest
kind of migration to get wrong. The narrower `(run_id, started_at)` key cannot hold
two tenants that share a `run_id` at the same timestamp, so its `downgrade()` then
refuses and changes nothing. Both directions are exercised here against a real
Postgres, because a migration verified only by reading it is not verified.

Follows `test_partition_ddl.py`: a **function-scoped** container per test, so DDL
that rewrites `runs` cannot pollute the shared session container other modules
use.
"""

from __future__ import annotations

import sys
import types
import uuid
from typing import Any

import psycopg
import pytest
from _docker_image import started_container

pytestmark = pytest.mark.xdist_group("metadata-store-postgres")


@pytest.fixture(scope="function")
def postgres_url():
    """A fresh, isolated Postgres per test — this module rewrites `runs`."""
    try:
        from testcontainers.community.postgres import PostgresContainer
    except ImportError:
        pytest.skip("testcontainers not installed")

    with started_container(
        "Postgres container", lambda: PostgresContainer("postgres:16-alpine")
    ) as container:
        url: str = container.get_connection_url()
        yield url.replace("postgresql+psycopg2://", "postgresql://").replace(
            "postgresql+psycopg://", "postgresql://"
        )


class _Op:
    """Minimal stand-in for Alembic's `op`, so the migration runs unmodified.

    The revision calls `op.execute`, and reads through `op.get_bind()`. Binding both to
    psycopg lets the real migration code be tested rather than a paraphrase of it.
    """

    def __init__(self, conn: Any) -> None:
        self._conn = conn

    def execute(self, sql: str) -> None:
        self._conn.execute(sql)

    def get_bind(self) -> Any:
        return types.SimpleNamespace(exec_driver_sql=self._conn.execute)


def _load_v004():
    import importlib.util
    from pathlib import Path

    path = (
        Path(__file__).resolve().parents[2]
        / "src/novafabric/metadata_store/migrations/postgres/versions"
        / "v004_runs_tenant_in_pk.py"
    )
    spec = importlib.util.spec_from_file_location("_v004", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _swap(v004: Any, conn: Any, **keys: str) -> None:
    """Run the rebuild in one transaction, as Alembic does: it locks the table."""
    with conn.transaction():
        v004._swap(_Op(conn), **keys)


def _downgrade(v004: Any, conn: Any) -> None:
    """The revision's own ``downgrade()``, in one transaction as Alembic runs it."""
    with pytest.MonkeyPatch.context() as patch, conn.transaction():
        patch.setitem(sys.modules, "alembic", types.SimpleNamespace(op=_Op(conn)))
        v004.downgrade()


def _seed_v002_shape(conn: Any) -> None:
    """Create `runs` as v002 leaves it: partitioned, keyed `(run_id, started_at)`."""
    conn.execute("CREATE ROLE novafabric_app")
    conn.execute("CREATE ROLE novafabric_migrator")
    conn.execute(
        """
        CREATE TABLE runs (
            run_id            UUID        NOT NULL,
            tenant_id         UUID        NOT NULL,
            event_type        TEXT,
            global_run_id     UUID,
            started_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            status            TEXT        NOT NULL DEFAULT 'pending',
            world_size        BIGINT,
            expected_children BIGINT,
            children_arrived  BIGINT      NOT NULL DEFAULT 0,
            CONSTRAINT runs_pkey PRIMARY KEY (run_id, started_at)
        ) PARTITION BY RANGE (started_at)
        """
    )
    conn.execute(
        "CREATE TABLE runs_y2026q1 PARTITION OF runs "
        "FOR VALUES FROM ('2026-01-01') TO ('2026-04-01')"
    )


def _pkey_columns(conn: Any) -> list[str]:
    row = conn.execute(
        """
        SELECT a.attname
        FROM pg_index i
        JOIN pg_attribute a ON a.attrelid = i.indrelid AND a.attnum = ANY(i.indkey)
        WHERE i.indrelid = 'runs'::regclass AND i.indisprimary
        ORDER BY array_position(i.indkey, a.attnum)
        """
    ).fetchall()
    return [r[0] for r in row]


def test_v004_upgrade_widens_the_key_and_preserves_rows(postgres_url: str) -> None:
    v004 = _load_v004()
    run_id, tenant_a, tenant_b = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()

    with psycopg.connect(postgres_url, autocommit=True) as conn:
        _seed_v002_shape(conn)
        # Distinct timestamps from the start: under v002's (run_id, started_at)
        # key these two rows would otherwise collide before the migration runs,
        # which is itself the problem RFC-0001 fixed.
        for tenant, when in ((tenant_a, "2026-02-01"), (tenant_b, "2026-02-02")):
            conn.execute(
                "INSERT INTO runs (run_id, tenant_id, started_at) VALUES (%s, %s, %s)",
                (str(run_id), str(tenant), when),
            )

        _swap(v004, conn, pkey_columns="run_id, tenant_id, started_at", dedupe_on="run_id, tenant_id")

        assert _pkey_columns(conn) == ["run_id", "tenant_id", "started_at"]
        kept = conn.execute("SELECT count(*) FROM runs WHERE run_id = %s", (str(run_id),)).fetchone()
        assert kept[0] == 2, "both tenants' rows must survive the rebuild"


@pytest.mark.parametrize("twice", [0, 1, 25])
def test_v004_logs_how_many_rows_it_drops_and_names_the_runs(
    postgres_url: str, caplog: pytest.LogCaptureFixture, twice: int
) -> None:
    v004 = _load_v004()
    tenant, once = uuid.uuid4(), uuid.uuid4()
    runs = sorted((uuid.uuid4() for _ in range(twice)), key=str)
    with psycopg.connect(postgres_url, autocommit=True) as conn:
        _seed_v002_shape(conn)
        rows = [(once, "2026-02-01")]
        rows += [(run, f"2026-02-0{day}") for run in runs for day in (1, 2, 3)]
        for run, when in rows:
            conn.execute(
                "INSERT INTO runs (run_id, tenant_id, started_at) VALUES (%s, %s, %s)",
                (run, tenant, when),
            )

        _swap(v004, conn, pkey_columns="run_id, tenant_id, started_at", dedupe_on="run_id, tenant_id")

        assert conn.execute("SELECT count(*) FROM runs").fetchone()[0] == twice + 1
    if not twice:
        assert "v004 drops" not in caplog.text
        return
    assert f"v004 drops {2 * twice} row(s) from runs" in caplog.text
    assert [run for run in runs if str(run) in caplog.text] == runs[:20]
    assert str(once) not in caplog.text


def test_v004_adds_a_default_partition(postgres_url: str) -> None:
    """Without it, a timestamp outside the declared quarters is rejected."""
    v004 = _load_v004()

    with psycopg.connect(postgres_url, autocommit=True) as conn:
        _seed_v002_shape(conn)
        _swap(v004, conn, pkey_columns="run_id, tenant_id, started_at", dedupe_on="run_id, tenant_id")

        conn.execute(
            "INSERT INTO runs (run_id, tenant_id, started_at) VALUES (%s, %s, %s)",
            (str(uuid.uuid4()), str(uuid.uuid4()), "2019-05-01"),
        )
        out = conn.execute("SELECT count(*) FROM runs WHERE started_at < '2024-01-01'").fetchone()
        assert out[0] == 1


def test_v004_downgrade_returns_to_the_narrow_key(postgres_url: str) -> None:
    v004 = _load_v004()
    with psycopg.connect(postgres_url, autocommit=True) as conn:
        _seed_v002_shape(conn)
        _swap(v004, conn, pkey_columns="run_id, tenant_id, started_at", dedupe_on="run_id, tenant_id")
        for _ in range(2):
            conn.execute(
                "INSERT INTO runs (run_id, tenant_id, started_at) VALUES (%s, %s, %s)",
                (str(uuid.uuid4()), str(uuid.uuid4()), "2026-02-01"),
            )

        _downgrade(v004, conn)

        assert _pkey_columns(conn) == ["run_id", "started_at"]
        assert conn.execute("SELECT count(*) FROM runs").fetchone()[0] == 2


def test_v004_downgrade_names_the_run_that_does_not_fit_and_changes_nothing(
    postgres_url: str,
) -> None:
    """Two tenants sharing a run and a start time: neither row may be dropped."""
    v004 = _load_v004()
    run_id = uuid.uuid4()

    with psycopg.connect(postgres_url, autocommit=True) as conn:
        _seed_v002_shape(conn)
        _swap(v004, conn, pkey_columns="run_id, tenant_id, started_at", dedupe_on="run_id, tenant_id")
        for tenant in (uuid.uuid4(), uuid.uuid4()):
            conn.execute(
                "INSERT INTO runs (run_id, tenant_id, started_at) VALUES (%s, %s, %s)",
                (str(run_id), str(tenant), "2026-02-01"),
            )

        with pytest.raises(psycopg.errors.UniqueViolation, match=str(run_id)):
            _downgrade(v004, conn)

        assert _pkey_columns(conn) == ["run_id", "tenant_id", "started_at"]
        assert conn.execute("SELECT count(*) FROM runs").fetchone()[0] == 2
