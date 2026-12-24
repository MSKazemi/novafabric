"""A purge deletes one tenant's rows of the run as the application role.

The purge logs in as a role that is not a superuser and has only the rights of
``novafabric_app``: a superuser skips row-level security and every missing grant.
"""

from __future__ import annotations

import shutil
import time
import uuid
from collections.abc import Iterator
from pathlib import Path
from uuid import UUID

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from novafabric.metadata_store.postgres import PostgresMetadataStore
from novafabric.retention import external
from novafabric.retention.derived import drop_derived_rows, graph_entry, not_erased
from novafabric.retention.external import POSTGRES_METADATA, ExternalStores

_TABLES = ("runs", "capsules", "signatures")


@pytest.fixture()
def app_dsn(postgres_url: str, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[str]:
    """The DSN of a login role that inherits ``novafabric_app``, set for the purge."""
    PostgresMetadataStore(dsn=postgres_url).bootstrap()
    name, word = f"purge_{uuid.uuid4().hex[:12]}", uuid.uuid4().hex
    role = sql.Identifier(name)
    with psycopg.connect(postgres_url, autocommit=True) as admin:
        admin.execute(
            sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER NOBYPASSRLS PASSWORD {}").format(
                role, sql.Literal(word)
            )
        )
        admin.execute(sql.SQL("GRANT novafabric_app TO {}").format(role))
    dsn = make_conninfo(postgres_url, user=name, password=word)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_METADATA_BACKEND", "postgres")
    monkeypatch.setenv("NOVAFABRIC_METADATA_DSN", dsn)
    monkeypatch.chdir(tmp_path)
    yield dsn
    with psycopg.connect(postgres_url, autocommit=True) as admin:
        admin.execute(sql.SQL("DROP ROLE {}").format(role))


def _seed(admin_dsn: str, run_id: UUID, tenant: UUID) -> None:
    store = PostgresMetadataStore(dsn=admin_dsn)
    with store.begin_tenant_context(tenant) as ctx:
        ctx.register_run(run_id, tenant, event_type="capsule.upload")
        ctx.record_signature(run_id, tenant, f"sig-{tenant}", {"k": "v"})
        ctx._conn().execute(
            "INSERT INTO capsules (capsule_uri, run_id, tenant_id) VALUES (%s, %s, %s)",
            (f"file:///{run_id}/{tenant}", str(run_id), str(tenant)),
        )


def _counts(admin_dsn: str, run_id: UUID, tenant: UUID) -> list[int]:
    """Rows of the run in each table, read as the superuser: RLS cannot hide one."""
    found = []
    with psycopg.connect(admin_dsn) as conn:
        for table in _TABLES:
            query = sql.SQL("SELECT count(*) FROM {} WHERE run_id = %s AND tenant_id = %s")
            row = conn.execute(
                query.format(sql.Identifier(table)), (str(run_id), str(tenant))
            ).fetchone()
            assert row is not None
            found.append(int(row[0]))
    return found


def _purge(tmp_path: Path, run_id: UUID) -> list[str]:
    path = tmp_path / "capsules" / str(run_id)
    path.mkdir(parents=True)
    (path / "capsule.yaml").write_text(f"run_id: {run_id}\n")
    stores = ExternalStores()
    drop_derived_rows(path.name, path, graph=graph_entry(path), external=stores)
    shutil.rmtree(path)
    stores.purge([path.name])
    return not_erased(cleared=stores.cleared(path.name))


def test_pg_purge_removes_only_the_tenants_rows_of_the_run(
    postgres_url: str, app_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id, kept, tenant, other = (uuid.uuid4() for _ in range(4))
    for run, owner in ((run_id, tenant), (run_id, other), (kept, tenant)):
        _seed(postgres_url, run, owner)
    monkeypatch.setenv(external.TENANT_ENV, str(tenant))
    with psycopg.connect(app_dsn) as conn:
        row = conn.execute(
            "SELECT rolsuper OR rolbypassrls FROM pg_roles WHERE rolname = current_user"
        ).fetchone()
        assert row == (False,)

    assert _purge(tmp_path, run_id) == []

    assert _counts(postgres_url, run_id, tenant) == [0, 0, 0]
    assert _counts(postgres_url, run_id, other) == [1, 1, 1]
    assert _counts(postgres_url, kept, tenant) == [1, 1, 1]


@pytest.mark.parametrize("table", _TABLES)
def test_pg_a_missing_delete_grant_is_named_and_removes_nothing(
    postgres_url: str, app_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, table: str
) -> None:
    run_id, tenant = uuid.uuid4(), uuid.uuid4()
    _seed(postgres_url, run_id, tenant)
    monkeypatch.setenv(external.TENANT_ENV, str(tenant))
    name = sql.Identifier(table)
    with psycopg.connect(postgres_url, autocommit=True) as admin:
        admin.execute(sql.SQL("REVOKE DELETE ON {} FROM novafabric_app").format(name))
        try:
            left = _purge(tmp_path, run_id)
        finally:
            admin.execute(sql.SQL("GRANT DELETE ON {} TO novafabric_app").format(name))

    assert left == [POSTGRES_METADATA]
    assert _counts(postgres_url, run_id, tenant) == [1, 1, 1]


def test_pg_the_wrong_tenant_removes_nothing_and_is_named(
    postgres_url: str, app_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id, tenant = uuid.uuid4(), uuid.uuid4()
    _seed(postgres_url, run_id, tenant)
    monkeypatch.setenv(external.TENANT_ENV, str(uuid.uuid4()))

    assert _purge(tmp_path, run_id) == [POSTGRES_METADATA]
    assert _counts(postgres_url, run_id, tenant) == [1, 1, 1]


def test_pg_a_locked_row_is_not_waited_for_past_the_bound(
    postgres_url: str, app_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id, tenant = uuid.uuid4(), uuid.uuid4()
    _seed(postgres_url, run_id, tenant)
    monkeypatch.setenv(external.TENANT_ENV, str(tenant))
    monkeypatch.setattr(external, "_STATEMENT_TIMEOUT_MS", 500)
    with psycopg.connect(postgres_url) as holder:
        holder.execute("SELECT 1 FROM runs WHERE run_id = %s FOR UPDATE", (str(run_id),))
        started = time.monotonic()

        assert _purge(tmp_path, run_id) == [POSTGRES_METADATA]
        assert time.monotonic() - started < 20
        holder.rollback()

    assert _counts(postgres_url, run_id, tenant) == [1, 1, 1]
