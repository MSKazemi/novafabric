"""A purge removes the run from a PostgreSQL metadata store and a KuzuDB lineage file.

The metadata store is a fake here; ``tests/metadata_store/test_purge_postgres_run.py``
uses a real one. The KuzuDB tests use a real file and worker process.
"""

from __future__ import annotations

import json
import socket
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from novafabric.metadata_store import postgres
from novafabric.retention import external
from novafabric.retention.derived import drop_derived_rows, graph_entry, not_erased
from novafabric.retention.external import KUZU_LINEAGE, POSTGRES_METADATA, ExternalStores
from retention.test_purge_uncovered_stores import _SETTINGS

TENANT = UUID("11111111-1111-4111-8111-111111111111")
OTHER = UUID("22222222-2222-4222-8222-222222222222")
RUN = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
KEPT = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
_DSN = "postgresql://db.invalid/nova"


@pytest.fixture(autouse=True)
def _own_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (*_SETTINGS, "NOVAFABRIC_METADATA_DSN", external.TENANT_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.chdir(tmp_path)  # the KuzuDB default path is relative


class _FakeStore:
    """The part of the metadata store a purge uses, with rows kept per tenant."""

    rows: set[tuple[UUID, UUID]] = set()
    fails: Exception | None = None
    opened: list[UUID] = []

    def __init__(self, dsn: str, *, statement_timeout_ms: int) -> None:
        assert "connect_timeout=" in dsn and statement_timeout_ms > 0

    @contextmanager
    def begin_tenant_context(self, tenant_id: UUID) -> Iterator[_FakeStore]:
        self.opened.append(tenant_id)
        if self.fails is not None:
            raise self.fails
        yield self

    def delete_run(self, run_id: UUID, tenant_id: UUID) -> int:
        found = (run_id, tenant_id) in self.rows
        self.rows.discard((run_id, tenant_id))
        return int(found)


@pytest.fixture()
def pg(monkeypatch: pytest.MonkeyPatch) -> type[_FakeStore]:
    monkeypatch.setenv("NOVAFABRIC_METADATA_BACKEND", "postgres")
    monkeypatch.setenv("NOVAFABRIC_METADATA_DSN", _DSN)
    monkeypatch.setenv(external.TENANT_ENV, str(TENANT))
    rows = {(UUID(i), tenant) for i in (RUN, KEPT) for tenant in (TENANT, OTHER)}
    monkeypatch.setattr(_FakeStore, "rows", rows)
    monkeypatch.setattr(_FakeStore, "fails", None)
    monkeypatch.setattr(_FakeStore, "opened", [])
    monkeypatch.setattr(postgres, "PostgresMetadataStore", _FakeStore)
    return _FakeStore


def _capsule(tmp_path: Path, name: str, manifest: str | None = None) -> Path:
    path = tmp_path / "capsules" / name
    path.mkdir(parents=True)
    (path / "capsule.yaml").write_text(manifest or f"run_id: {name}\n")
    return path


def _purge(path: Path, stores: ExternalStores | None = None) -> list[str]:
    """Drop the rows of the capsule at *path*; return what ``not_erased`` then names."""
    stores = stores or ExternalStores()
    left: list[str] = []
    drop_derived_rows(path.name, path, graph=graph_entry(path), left=left, external=stores)
    return not_erased(kept=left, cleared=stores.cleared(path.name))


def test_the_tenants_rows_of_the_run_go_and_the_store_is_not_named(
    tmp_path: Path, pg: type[_FakeStore]
) -> None:
    assert _purge(_capsule(tmp_path, RUN)) == []

    assert pg.rows == {(UUID(RUN), OTHER), (UUID(KEPT), TENANT), (UUID(KEPT), OTHER)}
    entry = json.loads((tmp_path / "audit.jsonl").read_text().splitlines()[-1])
    assert entry["event_type"] == "run.index_delete"
    assert entry["resource_id"] == RUN


def test_with_an_unclear_manifest_the_known_rows_go_and_the_store_is_named(
    tmp_path: Path, pg: type[_FakeStore]
) -> None:
    capsule = _capsule(tmp_path, RUN, "created_at: [never closed\n")

    assert _purge(capsule) == [POSTGRES_METADATA]  # once: the run may have another id
    assert (UUID(RUN), TENANT) not in pg.rows


@pytest.mark.parametrize("tenant", [None, "", "not-a-uuid"])
def test_without_a_usable_tenant_nothing_is_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pg: type[_FakeStore], tenant: str | None
) -> None:
    if tenant is None:
        monkeypatch.delenv(external.TENANT_ENV)
    else:
        monkeypatch.setenv(external.TENANT_ENV, tenant)

    assert _purge(_capsule(tmp_path, RUN)) == [POSTGRES_METADATA]
    assert pg.opened == []


def test_a_store_without_a_row_of_the_run_is_still_named(
    tmp_path: Path, pg: type[_FakeStore]
) -> None:
    pg.rows.discard((UUID(RUN), TENANT))  # as with a wrong tenant

    assert _purge(_capsule(tmp_path, RUN)) == [POSTGRES_METADATA]
    assert (UUID(RUN), OTHER) in pg.rows


def test_a_run_id_that_is_not_a_uuid_is_not_looked_for(
    tmp_path: Path, pg: type[_FakeStore]
) -> None:
    assert _purge(_capsule(tmp_path, "cap-old")) == [POSTGRES_METADATA]
    assert pg.opened == []


def test_a_refusing_store_is_named_not_raised_and_soon_left_alone(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pg: type[_FakeStore],
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(pg, "fails", PermissionError("denied for " + _DSN))
    stores = ExternalStores()
    path = _capsule(tmp_path, RUN)

    assert [_purge(path, stores) for _ in range(5)] == [[POSTGRES_METADATA]] * 5
    assert len(pg.opened) == external._MAX_FAILURES
    assert "PermissionError" in caplog.text
    assert _DSN not in caplog.text


def test_an_answer_resets_the_failure_count(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pg: type[_FakeStore]
) -> None:
    stores, path = ExternalStores(), _capsule(tmp_path, RUN)
    for fails in (OSError(), OSError(), None, OSError(), OSError()):
        monkeypatch.setattr(pg, "fails", fails)
        _purge(path, stores)
    monkeypatch.setattr(pg, "fails", None)
    pg.rows.add((UUID(RUN), TENANT))

    assert _purge(path, stores) == []


def test_rows_of_a_run_that_another_capsule_has_or_may_have_stay(
    tmp_path: Path, pg: type[_FakeStore]
) -> None:
    before = set(pg.rows)
    path = _capsule(tmp_path, RUN)
    copy = _capsule(tmp_path, "copy", f"run_id: {RUN}\n")

    assert _purge(path) == [POSTGRES_METADATA]
    (copy / "capsule.yaml").write_text("{ damaged " + RUN)
    assert _purge(path) == [POSTGRES_METADATA]
    assert pg.rows == before


def test_a_caller_that_deletes_its_own_rows_is_not_waited_for(
    tmp_path: Path, pg: type[_FakeStore]
) -> None:
    _purge(_capsule(tmp_path, RUN), ExternalStores(caller_deletes_metadata=True))

    assert pg.opened == []


@pytest.mark.parametrize("listening", [False, True], ids=["refused", "silent"])
def test_an_unreachable_server_is_named_within_the_bound(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, listening: bool
) -> None:
    """The real store and driver: a closed port, and one that never answers."""
    monkeypatch.setattr(external, "_CONNECT_TIMEOUT_S", 2)
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        if listening:
            server.listen()
        port = server.getsockname()[1]
        monkeypatch.setenv("NOVAFABRIC_METADATA_BACKEND", "postgres")
        monkeypatch.setenv(external.TENANT_ENV, str(TENANT))
        monkeypatch.setenv("NOVAFABRIC_METADATA_DSN", f"postgresql://127.0.0.1:{port}/nova")
        started = time.monotonic()

        assert _purge(_capsule(tmp_path, RUN)) == [POSTGRES_METADATA]
        assert time.monotonic() - started < 15


@pytest.mark.parametrize(
    ("query", "bound"),
    [
        ("", "5"),
        ("?connect_timeout=0", "5"),
        ("?connect_timeout=2", "2"),
        ("?connect_timeout=90", "5"),
    ],
)
def test_only_a_tighter_connect_timeout_is_kept(query: str, bound: str) -> None:
    from psycopg.conninfo import conninfo_to_dict

    assert str(conninfo_to_dict(external._bounded_dsn(_DSN + query))["connect_timeout"]) == bound


# ── KuzuDB lineage: a real file ─────────────────────────────────────────────


def _event(kind: str, src: str, dst: str) -> dict[str, Any]:
    return {"src": src, "dst": dst, "edge_type": kind, "source_event_id": f"{kind}-{src}-{dst}"}


def _in_kuzu(path: Path, work: Any) -> Any:
    kuzu = pytest.importorskip("kuzu")
    path.parent.mkdir(parents=True, exist_ok=True)
    db = kuzu.Database(str(path))
    conn = kuzu.Connection(db)
    try:
        return work(conn)
    finally:
        conn.close()
        db.close()


def _rows(path: Path, query: str) -> list[tuple[Any, ...]]:
    def read(conn: Any) -> list[tuple[Any, ...]]:
        result, rows = conn.execute(query), []
        while result.has_next():
            rows.append(tuple(result.get_next()))
        return sorted(rows)

    return list(_in_kuzu(path, read))


def _consume(path: Path, edges: list[dict[str, Any]]) -> None:
    """Write *edges* as ``nova lineage consume`` does."""
    pytest.importorskip("pyarrow")
    from novafabric.lineage.consumer import LineageConsumer

    consumer = LineageConsumer(kuzu_path=str(path))
    _in_kuzu(path, lambda conn: consumer.bulk_insert_edges(edges, conn))


_EDGES = "MATCH (a:LineageNode)-[e:LineageEdge]->(b:LineageNode) RETURN a.id, e.edge_type, b.id"
_NODES = "MATCH (n:LineageNode) RETURN n.id"


@pytest.mark.parametrize("setting", [None, "NOVA_KUZU_PATH", "NOVA_KUZU_DB_PATH"])
def test_the_run_leaves_the_consumers_lineage_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, setting: str | None
) -> None:
    path = tmp_path / (".nova/kg/lineage.kuzu" if setting is None else "other/graph.kuzu")
    if setting is not None:
        monkeypatch.setenv(setting, str(path))
    _consume(
        path,
        [
            _event("SPAWNED_BY", "parent", RUN),
            _event("PRODUCED", RUN, "only-mine"),
            _event("CONSUMED_BY", "shared", RUN),
            _event("CONSUMED_BY", "shared", KEPT),
            _event("PRODUCED", KEPT, RUN + "-suffix"),
        ],
    )

    assert _purge(_capsule(tmp_path, RUN)) == []

    assert _rows(path, _EDGES) == [
        (KEPT, "PRODUCED", RUN + "-suffix"),
        ("shared", "CONSUMED_BY", KEPT),
    ]
    assert _rows(path, _NODES) == [(RUN + "-suffix",), (KEPT,), ("shared",)]


def test_an_edge_that_a_child_run_recorded_stays(tmp_path: Path) -> None:
    path = tmp_path / ".nova/kg/lineage.kuzu"
    _consume(path, [_event("SPAWNED_BY", RUN, "child"), _event("PRODUCED", RUN, "out")])

    assert _purge(_capsule(tmp_path, RUN)) == []

    assert _rows(path, _EDGES) == [(RUN, "SPAWNED_BY", "child")]
    assert _rows(path, _NODES) == [(RUN,), ("child",)]


def test_the_run_leaves_a_library_lineage_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pytest.importorskip("kuzu")
    from novafabric.lineage._types import LineageEdge
    from novafabric.lineage.backends.kuzu import KuzuLineageStore

    path = tmp_path / "library.kuzu"
    monkeypatch.setenv("NOVA_KUZU_PATH", str(path))
    store = KuzuLineageStore(path)
    for run_id, model in ((RUN, "local:mine"), (RUN, "local:both"), (KEPT, "local:both")):
        store.insert(
            LineageEdge(
                edge_id=f"{run_id}-{model}",
                source={"kind": "run", "run_id": run_id},
                target={"kind": "model", "ref": model},
                edge_type="consumed",
                confidence="observed",
                capsule_run_id=run_id,
            )
        )
    store._conn.close()
    store._db.close()

    assert _purge(_capsule(tmp_path, RUN)) == []

    assert _rows(path, "MATCH (:Node)-[e:LEDGE]->(:Node) RETURN e.capsule_run_id") == [(KEPT,)]
    assert _rows(path, "MATCH (n:Node) RETURN n.ref") == [(KEPT,), ("local:both",)]


@pytest.mark.parametrize("extra", ["table", "edge"])
def test_a_file_with_something_unknown_is_left_whole_and_named(tmp_path: Path, extra: str) -> None:
    path = tmp_path / ".nova/kg/lineage.kuzu"
    edges = [_event("PRODUCED", RUN, "out")]
    if extra == "edge":
        edges.append(_event("MENTIONS", KEPT, RUN))
    _consume(path, edges)
    if extra == "table":
        ddl = "CREATE NODE TABLE Run(run_id STRING, PRIMARY KEY(run_id))"
        _in_kuzu(path, lambda conn: conn.execute(ddl))
    before = _rows(path, _EDGES)

    assert _purge(_capsule(tmp_path, RUN)) == [KUZU_LINEAGE]
    assert _rows(path, _EDGES) == before


def test_a_lineage_file_in_use_is_named(tmp_path: Path) -> None:
    path = tmp_path / ".nova/kg/lineage.kuzu"
    _consume(path, [_event("PRODUCED", RUN, "out")])

    # A running `nova lineage consume` holds the file for as long as it runs.
    left = _in_kuzu(path, lambda _conn: _purge(_capsule(tmp_path, RUN)))

    assert left == [KUZU_LINEAGE]
    assert _rows(path, _EDGES) == [(RUN, "PRODUCED", "out")]


def test_a_named_file_that_is_not_here_stays_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_KUZU_DB_PATH", str(tmp_path / "container-only.kuzu"))
    path = tmp_path / ".nova/kg/lineage.kuzu"
    _consume(path, [_event("PRODUCED", RUN, "out")])

    assert _purge(_capsule(tmp_path, RUN)) == [KUZU_LINEAGE]
    assert _rows(path, _EDGES) == []
    assert not (tmp_path / "container-only.kuzu").exists()


def test_other_backends_are_still_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pg: type[_FakeStore]
) -> None:
    monkeypatch.setenv("NOVA_JANUSGRAPH_URL", "ws://graph.invalid:8182/gremlin")

    assert _purge(_capsule(tmp_path, RUN)) == ["janusgraph-lineage"]


# ── The commands and routes ─────────────────────────────────────────────────


@pytest.mark.parametrize("route", ["dashboard", "v0", "bulk"])
def test_a_delete_route_clears_the_lineage_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    pytest.importorskip("fastapi")
    from retention import test_delete_routes_clear_rows as routes

    capsules = routes._seed(tmp_path, monkeypatch)
    path = tmp_path / ".nova/kg/lineage.kuzu"
    _consume(path, [_event("PRODUCED", routes.RUN, "a"), _event("PRODUCED", routes.KEPT, "b")])

    res = routes._delete(tmp_path, capsules, route)

    assert res.status_code == 200, res.text
    assert "not_erased" not in res.json()
    assert _rows(path, _EDGES) == [(routes.KEPT, "PRODUCED", "b")]


@pytest.mark.parametrize("command", ["apply", "delete"])
def test_a_command_that_cleared_the_lineage_file_exits_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str
) -> None:
    from retention import test_purge_uncovered_stores as commands

    capsule = commands._setup(tmp_path, monkeypatch, commands._PURGE)
    path = tmp_path / ".nova/kg/lineage.kuzu"
    _consume(path, [_event("PRODUCED", "cap-old", "out")])
    args = commands._APPLY
    if command == "delete":
        commands._date_manifest(capsule)
        args = ["capsule", "delete", "cap-old", "-r", "prod", "--age-days", "400"]

    res: Any = commands._run(*args)

    assert res.exit_code == 0, res.output
    assert not capsule.exists()
    assert _rows(path, _EDGES) == []


def test_a_route_with_a_tenant_leaves_metadata_rows_to_the_index_delete(
    tmp_path: Path, pg: type[_FakeStore]
) -> None:
    """Its open transaction has locked them: a second one would wait for it."""
    pytest.importorskip("fastapi")
    from types import SimpleNamespace

    from novafabric.server.routes.capsules import _external_stores

    path = _capsule(tmp_path, RUN)
    _purge(path, _external_stores(SimpleNamespace(subject="a", tenant_id=str(OTHER)), OTHER))
    assert pg.opened == []

    _purge(path, _external_stores(SimpleNamespace(subject="a", tenant_id=None), None))
    assert pg.opened == [TENANT]
