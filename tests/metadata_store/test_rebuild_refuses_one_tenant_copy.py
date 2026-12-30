"""`v002` / `v004` refuse a `runs` rebuild that would copy only one tenant's rows.

Both revisions copy `runs` into a new table and drop the old one. The copy reads
through forced row-level security. A migrating role that does not bypass it, with
the tenant setting set for its session (a role or database default, PGOPTIONS, a
pooled session), copied that one tenant's rows, dropped every other tenant's with
the old table, and reported success. The guard refuses before anything changes.
"""

from __future__ import annotations

import importlib.util
import sys
import types
import uuid
from pathlib import Path
from typing import Any

import pytest
from _docker_image import started_container

from novafabric.metadata_store.migrations._copy_guard import guard_sql

# The Postgres tests below are tiered as container tests by their `postgres_url`
# fixture (tests/conftest.py CONTAINER_FIXTURES) and share the store's xdist group.
pytestmark = pytest.mark.xdist_group("metadata-store-postgres")

_VERSIONS = (
    Path(__file__).resolve().parents[2]
    / "src/novafabric/metadata_store/migrations/postgres/versions"
)


def _load(filename: str) -> Any:
    spec = importlib.util.spec_from_file_location(f"_guard_{filename}", _VERSIONS / filename)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class _RecordingOp:
    def __init__(self) -> None:
        self.statements: list[str] = []

    def execute(self, sql: str) -> None:
        self.statements.append(sql)

    def get_bind(self) -> _RecordingOp:
        return self

    def exec_driver_sql(self, sql: str) -> types.SimpleNamespace:
        """A query, recorded like a statement; it finds no run stored twice."""
        self.statements.append(sql)
        return types.SimpleNamespace(fetchall=list)


# ── the guard text ──────────────────────────────────────────────────────────


def test_guard_checks_rls_then_the_tenant_setting_and_raises() -> None:
    sql = guard_sql("runs")
    assert sql.startswith("DO $$")
    assert "row_security_active('runs')" in sql
    assert "EXCEPTION WHEN undefined_object" in sql  # unset setting: not a refusal
    assert "IF tenant <> '' THEN RAISE EXCEPTION" in sql
    # The message sits inside a SQL literal: an apostrophe would end it early.
    message = sql.split("RAISE EXCEPTION '", 1)[1].split("';", 1)[0]
    assert "'" not in message
    assert "BYPASSRLS" in message


def test_guard_never_writes_the_tenant_setting() -> None:
    lowered = guard_sql("runs").lower()
    assert "set_config" not in lowered
    assert "set local" not in lowered
    assert " set app." not in lowered


@pytest.mark.parametrize("bad", ["runs; DROP TABLE x", "Runs", "", "runs'", "1runs"])
def test_guard_refuses_a_table_name_that_is_not_a_plain_identifier(bad: str) -> None:
    with pytest.raises(ValueError, match="plain table name"):
        guard_sql(bad)


# ── the revisions run it first ──────────────────────────────────────────────


def test_v004_swap_runs_the_guard_before_any_ddl() -> None:
    op = _RecordingOp()
    _load("v004_runs_tenant_in_pk.py")._swap(
        op, pkey_columns="run_id, tenant_id, started_at", dedupe_on="run_id, tenant_id"
    )
    assert op.statements[0] == guard_sql("runs")
    assert sum(s == guard_sql("runs") for s in op.statements) == 1


@pytest.mark.parametrize("step", ["upgrade", "downgrade"])
def test_v002_runs_the_guard_before_any_ddl(monkeypatch: pytest.MonkeyPatch, step: str) -> None:
    op = _RecordingOp()
    # v002 imports `op` from alembic inside the function; give it the recorder.
    monkeypatch.setitem(sys.modules, "alembic", types.SimpleNamespace(op=op))
    getattr(_load("v002_partition_ddl.py"), step)()
    assert op.statements[0] == guard_sql("runs")
    assert sum(s == guard_sql("runs") for s in op.statements) == 1
    # Non-vacuous: the revision really went on to rebuild the table after the guard.
    assert any("DROP TABLE runs" in s for s in op.statements[1:])


# ── against a real Postgres ─────────────────────────────────────────────────


@pytest.fixture(scope="function")
def postgres_url():  # type: ignore[no-untyped-def]
    """A fresh, isolated Postgres per test (this module creates roles and RLS)."""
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


def _seed_two_tenants_under_forced_rls(conn: Any) -> tuple[str, str]:
    tenant_a, tenant_b = str(uuid.uuid4()), str(uuid.uuid4())
    conn.execute("CREATE ROLE novafabric_app")
    conn.execute("CREATE ROLE novafabric_migrator")
    conn.execute("CREATE ROLE plain_migrator NOLOGIN NOBYPASSRLS")
    conn.execute(
        """
        CREATE TABLE runs (
            run_id UUID NOT NULL, tenant_id UUID NOT NULL, event_type TEXT,
            global_run_id UUID, started_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
            status TEXT NOT NULL DEFAULT 'pending', world_size BIGINT,
            expected_children BIGINT, children_arrived BIGINT NOT NULL DEFAULT 0,
            CONSTRAINT runs_pkey PRIMARY KEY (run_id, started_at)
        ) PARTITION BY RANGE (started_at)
        """
    )
    conn.execute(
        "CREATE TABLE runs_y2026q1 PARTITION OF runs FOR VALUES FROM ('2026-01-01') TO ('2026-04-01')"
    )
    for tenant in (tenant_a, tenant_b):
        conn.execute(
            "INSERT INTO runs (run_id, tenant_id, started_at) VALUES (%s, %s, '2026-02-01')",
            (str(uuid.uuid4()), tenant),
        )
    conn.execute("ALTER TABLE runs ENABLE ROW LEVEL SECURITY")
    conn.execute("ALTER TABLE runs FORCE ROW LEVEL SECURITY")
    conn.execute(
        "CREATE POLICY tenant_isolation ON runs "
        "USING (tenant_id = current_setting('app.current_tenant_id')::uuid) "
        "WITH CHECK (tenant_id = current_setting('app.current_tenant_id')::uuid)"
    )
    conn.execute("GRANT SELECT, INSERT, UPDATE, DELETE ON runs TO plain_migrator")
    return tenant_a, tenant_b


def test_a_rls_bound_role_with_a_tenant_set_is_refused_and_nothing_changes(postgres_url: str) -> None:
    import psycopg

    v004 = _load("v004_runs_tenant_in_pk.py")
    with psycopg.connect(postgres_url, autocommit=True) as conn:
        tenant_a, _ = _seed_two_tenants_under_forced_rls(conn)
        conn.execute("SET ROLE plain_migrator")
        conn.execute(f"SET app.current_tenant_id = '{tenant_a}'")
        # The copy would see one row of two: exactly the silent loss being refused.
        assert conn.execute("SELECT count(*) FROM runs").fetchone()[0] == 1
        with pytest.raises(psycopg.errors.RaiseException, match="Refusing to rebuild runs"):
            v004._swap(
                _RecordingOpOn(conn),
                pkey_columns="run_id, tenant_id, started_at",
                dedupe_on="run_id, tenant_id",
            )
        conn.execute("RESET ROLE")
        assert conn.execute("SELECT count(*) FROM runs").fetchone()[0] == 2
        assert conn.execute("SELECT to_regclass('runs_rekeyed')").fetchone()[0] is None


def test_the_guard_passes_when_the_setting_is_unset_or_rls_does_not_apply(postgres_url: str) -> None:
    import psycopg

    with psycopg.connect(postgres_url, autocommit=True) as conn:
        tenant_a, _ = _seed_two_tenants_under_forced_rls(conn)
        # RLS-bound role, setting never defined: the guard passes (the copy itself
        # then fails loudly on the first row, as before).
        conn.execute("SET ROLE plain_migrator")
        conn.execute(guard_sql("runs"))
        conn.execute("RESET ROLE")
        # Superuser (bypasses RLS) with a tenant set: every row is visible, so it passes.
        conn.execute(f"SET app.current_tenant_id = '{tenant_a}'")
        conn.execute(guard_sql("runs"))
        assert conn.execute("SELECT count(*) FROM runs").fetchone()[0] == 2


class _RecordingOpOn:
    """`op.execute` bound to a psycopg connection, as test_v004_rekey_migration does."""

    def __init__(self, conn: Any) -> None:
        self._conn = conn

    def execute(self, sql: str) -> None:
        self._conn.execute(sql)
