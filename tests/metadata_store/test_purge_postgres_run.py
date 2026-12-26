"""A purge deletes one tenant's rows of the run as the application role.

The purge logs in as a role that is not a superuser and has only the rights of
``novafabric_app``: a superuser skips row-level security and every missing grant.
"""

from __future__ import annotations

import shutil
import time
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

from novafabric.lineage._types import LineageEdge
from novafabric.lineage.backends.postgres import PostgresLineageStore
from novafabric.metadata_store.postgres import PostgresMetadataStore
from novafabric.retention import external
from novafabric.retention.derived import drop_derived_rows, graph_entry, not_erased
from novafabric.retention.external import POSTGRES_LINEAGE, POSTGRES_METADATA, ExternalStores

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
    return not_erased(kept=stores.found(path.name), cleared=stores.cleared(path.name))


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


# ── lineage tables in the metadata database ─────────────────────────────────


def _edge(run_id: UUID) -> LineageEdge:
    return LineageEdge(
        edge_id=f"e-{run_id}",
        source={"kind": "run", "run_id": str(run_id)},
        target={"kind": "asset", "asset_ref": f"model:{run_id}@1", "registry": "local"},
        edge_type="consumed",
        confidence="observed",
        capsule_run_id=str(run_id),
    )


@pytest.fixture()
def lineage(postgres_url: str) -> Iterator[PostgresLineageStore]:
    """The lineage tables, in the database that holds the metadata; dropped afterwards."""
    store = PostgresLineageStore(postgres_url)
    yield store
    store.close()
    with psycopg.connect(postgres_url, autocommit=True) as admin:
        admin.execute("DROP TABLE lineage_edges, lineage_nodes")


def _grant_read(postgres_url: str) -> None:
    with psycopg.connect(postgres_url, autocommit=True) as admin:
        admin.execute("GRANT SELECT ON lineage_edges, lineage_nodes TO novafabric_app")


def _lineage_runs(postgres_url: str) -> set[str]:
    with psycopg.connect(postgres_url) as conn:
        rows = conn.execute("SELECT capsule_run_id FROM lineage_edges").fetchall()
    return {str(row[0]) for row in rows}


def test_pg_lineage_in_the_metadata_database_is_named(
    postgres_url: str,
    app_dsn: str,
    lineage: PostgresLineageStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No lineage setting names the database, so only the delete can see the tables."""
    run_id, tenant = uuid.uuid4(), uuid.uuid4()
    _seed(postgres_url, run_id, tenant)
    lineage.insert(_edge(run_id))
    _grant_read(postgres_url)
    monkeypatch.setenv(external.TENANT_ENV, str(tenant))

    assert _purge(tmp_path, run_id) == [POSTGRES_LINEAGE]

    assert _counts(postgres_url, run_id, tenant) == [0, 0, 0]
    assert _lineage_runs(postgres_url) == {str(run_id)}


def test_pg_lineage_of_other_runs_there_is_not_named(
    postgres_url: str,
    app_dsn: str,
    lineage: PostgresLineageStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_id, tenant = uuid.uuid4(), uuid.uuid4()
    _seed(postgres_url, run_id, tenant)
    lineage.insert(_edge(uuid.uuid4()))
    _grant_read(postgres_url)
    monkeypatch.setenv(external.TENANT_ENV, str(tenant))

    assert _purge(tmp_path, run_id) == []


def test_pg_lineage_there_that_the_role_cannot_read_is_named(
    postgres_url: str,
    app_dsn: str,
    lineage: PostgresLineageStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_id, tenant = uuid.uuid4(), uuid.uuid4()
    _seed(postgres_url, run_id, tenant)
    monkeypatch.setenv(external.TENANT_ENV, str(tenant))

    assert _purge(tmp_path, run_id) == [POSTGRES_LINEAGE]


def test_pg_the_opt_in_clears_lineage_in_the_same_database(
    postgres_url: str,
    app_dsn: str,
    lineage: PostgresLineageStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_id, other, tenant = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    _seed(postgres_url, run_id, tenant)
    lineage.insert(_edge(run_id))
    lineage.insert(_edge(other))
    monkeypatch.setenv(external.TENANT_ENV, str(tenant))
    monkeypatch.setenv("NOVA_DSN", postgres_url)
    monkeypatch.setenv(external.SHARED_LINEAGE_ENV, "1")

    assert _purge(tmp_path, run_id) == []

    assert _counts(postgres_url, run_id, tenant) == [0, 0, 0]
    assert _lineage_runs(postgres_url) == {str(other)}


def _sql(postgres_url: str, statement: str, *params: str) -> None:
    with psycopg.connect(postgres_url, autocommit=True) as admin:
        admin.execute(statement, params)


@pytest.mark.parametrize(
    ("column", "payload"),
    [
        ("", None),
        ("old-folder", None),
        ("old-folder", "{ damaged"),
    ],
    ids=["no-recording-run", "payload-names-the-run", "unreadable-payload"],
)
def test_pg_an_edge_an_old_import_stored_there_is_named(
    postgres_url: str,
    app_dsn: str,
    lineage: PostgresLineageStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    column: str,
    payload: str | None,
) -> None:
    """The column has the capsule's folder name, or nothing; the record names the run."""
    run_id, tenant = uuid.uuid4(), uuid.uuid4()
    _seed(postgres_url, run_id, tenant)
    lineage.insert(_edge(run_id))
    _sql(postgres_url, "UPDATE lineage_edges SET capsule_run_id = %s", column)
    _sql(postgres_url, "UPDATE lineage_nodes SET first_seen_capsule_run_id = %s", column)
    if payload is not None:
        _sql(postgres_url, "UPDATE lineage_edges SET payload = %s", payload)
    _grant_read(postgres_url)
    monkeypatch.setenv(external.TENANT_ENV, str(tenant))

    assert _purge(tmp_path, run_id) == [POSTGRES_LINEAGE]


def test_pg_a_childs_edge_there_does_not_name_its_parent(
    postgres_url: str,
    app_dsn: str,
    lineage: PostgresLineageStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parent, child, tenant = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    _seed(postgres_url, parent, tenant)
    lineage.insert(
        LineageEdge(
            edge_id=f"e-{child}",
            source={"kind": "run", "run_id": str(child)},
            target={"kind": "run", "run_id": str(parent)},
            edge_type="replayed_from",
            confidence="observed",
            capsule_run_id=str(child),
        )
    )
    _grant_read(postgres_url)
    monkeypatch.setenv(external.TENANT_ENV, str(tenant))

    assert _purge(tmp_path, parent) == []


# ── server mode ─────────────────────────────────────────────────────────────


def _server_delete(
    app_dsn: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    run_id: UUID,
    tenant: UUID,
    *,
    manifest_run: UUID | None = None,
) -> dict[str, Any]:
    """``DELETE /v0/capsules/{run_id}`` by a caller of *tenant*, on this metadata store."""
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.server import deps
    from novafabric.server.app import create_app
    from novafabric.server.auth import AuthContext, verify_token
    from novafabric.server.config import ServerConfig
    from novafabric.server.routes import capsules as capsule_routes

    @dataclass
    class _TenantAuth(AuthContext):
        tenant_id: str | None = None

    store = PostgresMetadataStore(dsn=app_dsn)
    monkeypatch.setattr(capsule_routes, "get_metadata_store_dep", lambda: store)
    capsules = tmp_path / "capsules"
    (capsules / str(run_id)).mkdir(parents=True)
    (capsules / str(run_id) / "capsule.yaml").write_text(f"run_id: {manifest_run or run_id}\n")
    app = create_app(ServerConfig(db_path=str(tmp_path / "registry.db"), insecure_no_auth=True))
    app.dependency_overrides[deps.get_capsule_dir] = lambda: capsules
    app.dependency_overrides[verify_token] = lambda: _TenantAuth(
        subject="admin@example.com", roles=["admin"], tenant_id=str(tenant)
    )
    with TestClient(app) as client:
        response = client.delete(f"/v0/capsules/{run_id}")
    assert response.status_code == 200, response.text
    assert not (capsules / str(run_id)).exists()
    body: dict[str, Any] = response.json()
    return body


def test_pg_a_server_delete_removes_the_callers_metadata_rows(
    postgres_url: str, app_dsn: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_id, tenant, other = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    _seed(postgres_url, run_id, tenant)
    _seed(postgres_url, run_id, other)

    body = _server_delete(app_dsn, tmp_path, monkeypatch, run_id, tenant)

    assert "not_erased" not in body
    assert _counts(postgres_url, run_id, tenant) == [0, 0, 0]
    assert _counts(postgres_url, run_id, other) == [1, 1, 1]


def test_pg_a_server_delete_names_the_lineage_it_leaves(
    postgres_url: str,
    app_dsn: str,
    lineage: PostgresLineageStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_id, tenant = uuid.uuid4(), uuid.uuid4()
    _seed(postgres_url, run_id, tenant)
    lineage.insert(_edge(run_id))
    _grant_read(postgres_url)

    body = _server_delete(app_dsn, tmp_path, monkeypatch, run_id, tenant)

    assert body["not_erased"] == [POSTGRES_LINEAGE]
    assert _counts(postgres_url, run_id, tenant) == [0, 0, 0]


def test_pg_a_server_delete_looks_up_the_manifests_run_too(
    postgres_url: str,
    app_dsn: str,
    lineage: PostgresLineageStore,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    folder, run_id, tenant = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    _seed(postgres_url, folder, tenant)
    lineage.insert(_edge(run_id))
    _grant_read(postgres_url)

    body = _server_delete(app_dsn, tmp_path, monkeypatch, folder, tenant, manifest_run=run_id)

    assert body["not_erased"] == [POSTGRES_METADATA, POSTGRES_LINEAGE]
