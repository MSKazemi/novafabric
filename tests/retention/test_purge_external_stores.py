"""A purge removes the run from a PostgreSQL metadata store and a KuzuDB lineage file.

The metadata store is a fake here; ``tests/metadata_store/test_purge_postgres_run.py``
uses a real one. The KuzuDB tests use a real file and worker process.
"""

from __future__ import annotations

import json
import shutil
import socket
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest

from novafabric.kg.isolated import IsolatedGraphQuery
from novafabric.lineage import _postgres_erase
from novafabric.metadata_store import postgres
from novafabric.retention import external
from novafabric.retention.derived import drop_derived_rows, graph_entry, not_erased
from novafabric.retention.external import (
    KUZU_LINEAGE,
    POSTGRES_LINEAGE,
    POSTGRES_METADATA,
    ExternalStores,
)
from novafabric.retention.holds import place_hold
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
    # The fake database has no lineage tables.
    monkeypatch.setattr(_postgres_erase, "may_hold_runs", lambda *a, **k: set())
    return _FakeStore


def _capsule(tmp_path: Path, name: str, manifest: str | None = None) -> Path:
    path = tmp_path / "capsules" / name
    path.mkdir(parents=True)
    (path / "capsule.yaml").write_text(manifest or f"run_id: {name}\n")
    return path


def _purge(path: Path, stores: ExternalStores | None = None) -> list[str]:
    """Delete the capsule at *path* as the routes do; return what ``not_erased`` names.

    The capsule is then put back, so that a test can delete it again.
    """
    stores = stores or ExternalStores()
    left: list[str] = []
    drop_derived_rows(path.name, path, graph=graph_entry(path), left=left, external=stores)
    aside = path.parent.with_name("aside")
    path.rename(aside)
    try:
        stores.purge([path.name])
    finally:
        aside.rename(path)
    kept = [*left, *stores.found(path.name)]
    return not_erased(kept=kept, cleared=stores.cleared(path.name))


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
    """The real store and driver: a closed port, and one that never answers.

    Lineage that the unreachable database may hold is named too.
    """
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

        assert _purge(_capsule(tmp_path, RUN)) == [POSTGRES_LINEAGE, POSTGRES_METADATA]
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


@pytest.mark.parametrize("other_file", [False, True], ids=["alone", "with-a-profile-file"])
def test_a_missing_file_of_nova_kuzu_path_stays_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, other_file: bool
) -> None:
    missing = tmp_path / "unmounted" / "lineage.kuzu"
    monkeypatch.setenv("NOVA_KUZU_PATH", str(missing))
    if other_file:
        path = tmp_path / "profile.kuzu"
        monkeypatch.setenv("NOVA_KUZU_DB_PATH", str(path))
        _consume(path, [_event("PRODUCED", RUN, "out")])

    assert _purge(_capsule(tmp_path, RUN)) == [KUZU_LINEAGE]
    if other_file:
        assert _rows(path, _EDGES) == []
    assert not missing.exists()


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


# ── Which runs may go ───────────────────────────────────────────────────────


def test_a_directory_that_names_another_run_purges_neither_id(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pg: type[_FakeStore]
) -> None:
    """The run it names may be a capsule kept in another store."""
    from retention import test_purge_uncovered_stores as commands

    path = tmp_path / ".nova/kg/lineage.kuzu"
    _consume(path, [_event("PRODUCED", RUN, "a"), _event("PRODUCED", KEPT, "b")])
    before = set(pg.rows), _rows(path, _EDGES)
    capsule = _capsule(tmp_path, RUN, f"run_id: {KEPT}\ncreated_at: '2020-01-01T00:00:00Z'\n")
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(capsule.parent))

    res: Any = commands._run("capsule", "delete", RUN, "-r", "prod", "--age-days", "400")

    assert res.exit_code == 4, res.output
    assert not capsule.exists()
    assert (pg.rows, _rows(path, _EDGES)) == before
    assert set(_audited(tmp_path)[-1][1]) == {KUZU_LINEAGE, POSTGRES_METADATA}


def test_a_run_that_another_capsule_of_the_store_has_keeps_its_lineage(tmp_path: Path) -> None:
    path = tmp_path / ".nova/kg/lineage.kuzu"
    _consume(path, [_event("PRODUCED", RUN, "a")])
    _capsule(tmp_path, "copy", f"run_id: {RUN}\n")

    assert _purge(_capsule(tmp_path, RUN)) == [KUZU_LINEAGE]
    assert _rows(path, _EDGES) == [(RUN, "PRODUCED", "a")]


def _lock(tmp_path: Path, run_id: str, days: int = 30) -> None:
    from novafabric.storage._local_worm import LocalWormAdapter

    db = tmp_path / "home" / "registries" / "prod" / "worm.db"
    LocalWormAdapter(db).put(run_id, b"x", retention_days=days)


@pytest.mark.parametrize("stop", ["lock", "hold", "unreadable", "back"])
def test_what_protects_the_run_since_the_delete_stops_the_purge(
    tmp_path: Path, pg: type[_FakeStore], stop: str
) -> None:
    path = _capsule(tmp_path, RUN)
    stores = ExternalStores()
    drop_derived_rows(RUN, path, graph=graph_entry(path), external=stores)
    before = set(pg.rows)
    if stop != "back":
        shutil.rmtree(path)
    if stop == "lock":
        _lock(tmp_path, RUN)
    elif stop == "hold":
        place_hold("legal", reason="case", actor="t")
    elif stop == "unreadable":
        _lock(tmp_path, KEPT)
        (tmp_path / "home/registries/prod/worm.db").write_text("damaged " * 200)

    stores.purge([RUN])

    assert stores.cleared(RUN) == []
    assert pg.rows == before


_TAGGED = (
    f"run_id: {RUN}\ncreated_at: '2020-01-01T00:00:00+00:00'\nmetadata:\n  tags: trade\n"
)
_BINDING = """version: 1
registry: keeper
retention_days: 0
bindings:
  - id: keep-trade
    match:
      tag: {tag}
    window: P3650D
    action: purge
    legal_hold: true
"""


def _bind(tmp_path: Path, text: str) -> None:
    path = tmp_path / "home" / "registries" / "keeper" / "retention-policy.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


@pytest.mark.parametrize(
    ("manifest", "policy"),
    [
        (_TAGGED, _BINDING.format(tag="trade")),
        (_TAGGED, "bindings: [never closed\n"),
        # What the binding would match on cannot be told from this manifest.
        (f"run_id: {RUN}\n", _BINDING.format(tag="trade")),
    ],
    ids=["matches", "unreadable-policy", "unevaluable-manifest"],
)
def test_a_binding_hold_placed_since_the_delete_stops_the_purge(
    tmp_path: Path,
    pg: type[_FakeStore],
    caplog: pytest.LogCaptureFixture,
    manifest: str,
    policy: str,
) -> None:
    path = _capsule(tmp_path, RUN, manifest)
    stores = ExternalStores()
    drop_derived_rows(RUN, path, graph=graph_entry(path), external=stores)
    before = set(pg.rows)
    shutil.rmtree(path)
    _bind(tmp_path, policy)

    stores.purge([RUN])

    assert stores.cleared(RUN) == []
    assert pg.rows == before
    assert "keep their rows" in caplog.text
    assert RUN in caplog.text


def test_a_binding_that_cannot_be_read_is_logged_with_what_to_repair(
    tmp_path: Path, pg: type[_FakeStore], caplog: pytest.LogCaptureFixture
) -> None:
    path = _capsule(tmp_path, RUN, _TAGGED)
    stores = ExternalStores()
    drop_derived_rows(RUN, path, graph=graph_entry(path), external=stores)
    shutil.rmtree(path)
    _bind(tmp_path, _BINDING.format(tag="trade").replace("P3650D", "bogus"))

    stores.purge([RUN])

    assert stores.cleared(RUN) == []
    for part in ("retention-policy.yaml", "keep-trade", "window", RUN):
        assert part in caplog.text
    assert "legal hold of retention binding" not in caplog.text  # none is known to hold


def test_a_binding_that_does_not_match_the_run_lets_the_purge_go_on(
    tmp_path: Path, pg: type[_FakeStore]
) -> None:
    _bind(tmp_path, _BINDING.format(tag="research"))

    assert _purge(_capsule(tmp_path, RUN, _TAGGED)) == []
    assert (UUID(RUN), TENANT) not in pg.rows


def test_a_binding_hold_placed_between_a_delete_command_and_its_purge_keeps_the_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pg: type[_FakeStore]
) -> None:
    """The command moves the capsule aside before the run is queued for these stores."""
    from typer.testing import CliRunner

    from novafabric.cli.main import app

    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / "capsules"))
    capsule = _capsule(tmp_path, RUN, _TAGGED)
    real = ExternalStores.purge

    def held_first(self: ExternalStores, deleted: list[str]) -> None:
        _bind(tmp_path, _BINDING.format(tag="trade"))
        real(self, deleted)

    monkeypatch.setattr(ExternalStores, "purge", held_first)
    before = set(pg.rows)

    res = CliRunner().invoke(app, ["capsule", "delete", RUN, "-r", "prod"])

    assert not capsule.exists(), res.output
    assert res.exit_code == 4, res.output  # deleted, but not erased everywhere
    assert pg.rows == before


def test_a_lock_on_another_run_stops_only_a_run_that_is_unclear(
    tmp_path: Path, pg: type[_FakeStore]
) -> None:
    _lock(tmp_path, KEPT)

    _purge(_capsule(tmp_path, RUN, "created_at: [never closed\n"))
    assert (UUID(RUN), TENANT) in pg.rows

    shutil.rmtree(tmp_path / "capsules")
    assert _purge(_capsule(tmp_path, RUN)) == []
    assert (UUID(RUN), TENANT) not in pg.rows


# ── Batches ─────────────────────────────────────────────────────────────────


@pytest.fixture()
def workers(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    """The run ids of each KuzuDB worker that is started."""
    calls: list[list[str]] = []
    real = IsolatedGraphQuery.call

    def call(self: Any, db_path: Any, op: str, args: Any = None) -> Any:
        calls.append(list(args["run_ids"]))
        return real(self, db_path, op, args)

    monkeypatch.setattr(IsolatedGraphQuery, "call", call)
    return calls


def test_one_run_with_an_unknown_edge_does_not_keep_the_batch(
    tmp_path: Path, workers: list[list[str]]
) -> None:
    path = tmp_path / ".nova/kg/lineage.kuzu"
    _consume(
        path,
        [_event("PRODUCED", RUN, "a"), _event("PRODUCED", KEPT, "b"), _event("MENTIONS", "x", KEPT)],
    )
    stores = ExternalStores()
    for run_id in (RUN, KEPT):
        capsule = _capsule(tmp_path, run_id)
        drop_derived_rows(run_id, capsule, graph=graph_entry(capsule), external=stores)
        shutil.rmtree(capsule)

    stores.purge([RUN, KEPT])

    assert workers == [sorted([RUN, KEPT])]
    assert (stores.cleared(RUN), stores.cleared(KEPT)) == ([KUZU_LINEAGE], [])
    assert _rows(path, _EDGES) == [(KEPT, "PRODUCED", "b"), ("x", "MENTIONS", KEPT)]


def test_a_queued_run_whose_delete_did_not_stand_keeps_its_rows(
    tmp_path: Path, pg: type[_FakeStore]
) -> None:
    stores = ExternalStores()
    for run_id in (RUN, KEPT):
        capsule = _capsule(tmp_path, run_id)
        drop_derived_rows(run_id, capsule, graph=graph_entry(capsule), external=stores)
        shutil.rmtree(capsule)

    stores.purge([RUN])
    stores.purge([KEPT])  # forgotten by the first call

    assert (stores.cleared(RUN), stores.cleared(KEPT)) == ([POSTGRES_METADATA], [])
    assert (UUID(KEPT), TENANT) in pg.rows


@pytest.mark.parametrize("group", [200, 2])
def test_a_bulk_delete_starts_one_worker_per_group_and_keeps_what_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, workers: list[list[str]], group: int
) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.server import capsule_delete, deps
    from novafabric.server.app import create_app
    from novafabric.server.config import ServerConfig
    from retention import test_delete_routes_clear_rows as routes

    monkeypatch.setattr(external, "_GROUP", group, raising=False)
    names = [f"cap-{i}" for i in range(4)]
    path = tmp_path / ".nova/kg/lineage.kuzu"
    _consume(path, [_event("PRODUCED", name, f"out-{name}") for name in names])
    for name in names:
        _capsule(tmp_path, name)
    real = capsule_delete._remove_index_and_capsule

    def fails_after_the_rows(capsule_dir: Path, run_id: str, *args: Any) -> int:
        if run_id != "cap-1":
            return real(capsule_dir, run_id, *args)
        drop_rows = args[4]

        def then_fail() -> None:
            drop_rows()
            raise OSError("late failure")

        return real(capsule_dir, run_id, *args[:4], then_fail, *args[5:])

    monkeypatch.setattr(capsule_delete, "_remove_index_and_capsule", fails_after_the_rows)
    config = ServerConfig.model_validate({"db_path": str(tmp_path / "server.db")})
    config.local_token = routes.TOKEN
    app = create_app(config)
    app.dependency_overrides[deps.get_capsule_dir] = lambda: tmp_path / "capsules"
    with TestClient(app, base_url="http://127.0.0.1:4321") as client:
        res = client.post(
            "/v0/capsules/bulk-delete", json={"run_ids": names}, headers=routes.HEADERS
        )

    body = res.json()
    assert [r["outcome"] for r in body["results"]] == ["deleted", "error", "deleted", "deleted"]
    assert "not_erased" not in body
    gone = ["cap-0", "cap-2", "cap-3"]
    assert workers == ([gone] if group == 200 else [gone[:2], gone[2:]])
    assert _rows(path, _EDGES) == [("cap-1", "PRODUCED", "out-cap-1")]
    assert (tmp_path / "capsules" / "cap-1").is_dir()


def _sweep(tmp_path: Path, names: list[str], hold_check: Any = lambda _d: None) -> Any:
    from datetime import datetime, timezone

    from novafabric.audit import AuditLog
    from novafabric.retention.actions import SweepExecutor
    from novafabric.retention.models import (
        Decision,
        PlannedDecision,
        RetentionAction,
        SweepItem,
    )

    old = datetime(2020, 1, 1, tzinfo=timezone.utc)
    plan = [
        PlannedDecision(
            item=SweepItem(item_id=n, item_kind="capsule", created_at=old, path=_capsule(tmp_path, n)),
            decision=Decision.DUE,
            action=RetentionAction.PURGE,
            binding_id="b",
            matched_binding_ids=["b"],
            due_at=old,
            reason="due",
        )
        for n in names
    ]
    executor = SweepExecutor(
        registry="prod",
        principal="t",
        audit_log=AuditLog(tmp_path / "audit.jsonl"),
        hold_check=hold_check,
    )
    return lambda: executor.execute(plan, dry_run=False)


def _audited(tmp_path: Path) -> list[tuple[str, Any]]:
    entries = [json.loads(line) for line in (tmp_path / "audit.jsonl").read_text().splitlines()]
    return [(e["resource_id"], e["details"].get("not_erased")) for e in entries]


def test_a_sweep_starts_one_worker_and_records_each_result(
    tmp_path: Path, workers: list[list[str]], caplog: pytest.LogCaptureFixture
) -> None:
    path = tmp_path / ".nova/kg/lineage.kuzu"
    names = ["cap-0", "cap-1", "cap-2"]
    _consume(
        path,
        [*(_event("PRODUCED", n, f"out-{n}") for n in names), _event("MENTIONS", "x", "cap-1")],
    )
    seen: list[str] = []

    def held_later(decision: Any) -> str | None:
        """As a lock in a ``--worm-db`` placed on cap-2 after its delete."""
        seen.append(decision.item.item_id)
        return "worm_hold" if seen.count("cap-2") > 1 else None

    records = _sweep(tmp_path, names, held_later)()

    assert workers == [["cap-0", "cap-1"]]
    assert "cap-2 keeps its rows" in caplog.text and "worm_hold" in caplog.text
    expected = [("cap-0", None), ("cap-1", [KUZU_LINEAGE]), ("cap-2", [KUZU_LINEAGE])]
    assert [(r.item_id, r.not_erased) for r in records] == expected
    assert _audited(tmp_path) == expected


# ── An audit entry that cannot be written ───────────────────────────────────


def test_a_lost_audit_entry_does_not_cost_a_sweep_the_rest_of_its_group(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, workers: list[list[str]]
) -> None:
    from novafabric.audit import AuditLog

    monkeypatch.setattr(external, "_GROUP", 3)
    names = [f"cap-{i}" for i in range(4)]
    _consume(tmp_path / ".nova/kg/lineage.kuzu", [_event("PRODUCED", n, "out") for n in names])
    real = AuditLog.append

    def fails_twice(self: Any, **entry: Any) -> Any:
        if entry["resource_id"] in ("cap-0", "cap-1"):
            raise OSError(f"no space for {entry['resource_id']}")
        return real(self, **entry)

    monkeypatch.setattr(AuditLog, "append", fails_twice)
    with pytest.raises(OSError, match="cap-0"):  # the first error
        _sweep(tmp_path, names)()

    assert _audited(tmp_path) == [("cap-2", None)]
    # The sweep stops: nothing more is destroyed without a record.
    assert (tmp_path / "capsules" / "cap-3").is_dir()


@pytest.mark.parametrize("group", [200, 2])
def test_a_bulk_delete_reports_a_lost_audit_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, workers: list[list[str]], group: int
) -> None:
    """In the last group (200) and in an earlier one (2)."""
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve import audit
    from novafabric.server import deps
    from novafabric.server.app import create_app
    from novafabric.server.config import ServerConfig
    from retention import test_delete_routes_clear_rows as routes

    monkeypatch.setattr(external, "_GROUP", group)
    names = ["cap-0", "cap-1", "cap-2"]
    # Another run's edge names cap-1, so the lineage file keeps it: not_erased.
    _consume(
        tmp_path / ".nova/kg/lineage.kuzu",
        [*(_event("PRODUCED", n, f"out-{n}") for n in names), _event("MENTIONS", "x", "cap-1")],
    )
    for name in names:
        _capsule(tmp_path, name)
    real, written = audit.append, []

    def fails_once(**entry: Any) -> Any:
        if entry["args"].get("run_id") == "cap-0":
            raise OSError("/secret/place is full")
        written.append(entry["args"].get("run_id", "summary"))
        return real(**entry)

    monkeypatch.setattr(audit, "append", fails_once)
    config = ServerConfig.model_validate({"db_path": str(tmp_path / "server.db")})
    config.local_token = routes.TOKEN
    app = create_app(config)
    app.dependency_overrides[deps.get_capsule_dir] = lambda: tmp_path / "capsules"
    with TestClient(app, base_url="http://127.0.0.1:4321") as client:
        res = client.post(
            "/v0/capsules/bulk-delete", json={"run_ids": names}, headers=routes.HEADERS
        )

    assert res.status_code == 200, res.text
    body = res.json()
    assert "/secret/place" not in res.text
    last = "deleted" if group == 200 else "audit_unavailable"
    assert [r.get("code", r["outcome"]) for r in body["results"]] == [
        "audit_append_failed", "deleted", last,
    ]
    assert written == (["cap-1", "cap-2", "summary"] if group == 200 else ["cap-1", "summary"])
    assert (tmp_path / "capsules" / "cap-2").is_dir() == (group == 2)
    assert body["audit_errors"] == 1
    assert body["not_erased"] == [KUZU_LINEAGE]
    summary = body["summary"]
    assert (summary["deleted"], summary["errors"]) == ((2, 1) if group == 200 else (1, 2))


# ── Ctrl-C while a store is waited for ──────────────────────────────────────


def _interrupt(*_args: Any, **_kwargs: Any) -> Any:
    raise KeyboardInterrupt


def test_ctrl_c_in_the_wait_does_not_bring_the_capsule_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from retention import test_purge_uncovered_stores as commands

    capsule = commands._setup(tmp_path, monkeypatch, commands._PURGE)
    commands._date_manifest(capsule)
    _consume(tmp_path / ".nova/kg/lineage.kuzu", [_event("PRODUCED", "cap-old", "out")])
    monkeypatch.setattr(IsolatedGraphQuery, "call", _interrupt)

    res: Any = commands._run("capsule", "delete", "cap-old", "-r", "prod", "--age-days", "400")

    assert not capsule.exists()
    assert res.exit_code == 4, res.output  # deleted, erasure incomplete
    assert _audited(tmp_path)[-1] == ("cap-old", [KUZU_LINEAGE])


def test_ctrl_c_in_a_sweeps_wait_leaves_every_purge_on_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    names = ["cap-0", "cap-1"]
    _consume(tmp_path / ".nova/kg/lineage.kuzu", [_event("PRODUCED", n, "out") for n in names])
    monkeypatch.setattr(IsolatedGraphQuery, "call", _interrupt)
    sweep = _sweep(tmp_path, names)

    with pytest.raises(KeyboardInterrupt):
        sweep()

    assert not any((tmp_path / "capsules" / n).exists() for n in names)
    assert _audited(tmp_path) == [(n, [KUZU_LINEAGE]) for n in names]


def test_a_metadata_database_that_cannot_be_looked_into_for_lineage_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pg: type[_FakeStore]
) -> None:
    def _fail(*args: Any, **kwargs: Any) -> set[str]:
        raise OSError("connection lost")

    monkeypatch.setattr(_postgres_erase, "may_hold_runs", _fail)

    assert _purge(_capsule(tmp_path, RUN)) == [POSTGRES_LINEAGE]


def test_a_dsn_that_does_not_parse_does_not_stop_the_delete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pg: type[_FakeStore]
) -> None:
    monkeypatch.setenv("NOVA_DSN", "no such = 'dsn")

    assert _purge(_capsule(tmp_path, RUN)) == [POSTGRES_LINEAGE]


def test_a_server_delete_of_a_folder_that_names_another_run_names_the_metadata_store(
    tmp_path: Path, pg: type[_FakeStore]
) -> None:
    """The route removes the folder name's rows; rows under the manifest's run id stay."""
    path = _capsule(tmp_path, RUN, f"run_id: {KEPT}\n")
    left: list[str] = []

    drop_derived_rows(
        RUN, path, graph=graph_entry(path), left=left,
        external=ExternalStores(caller_deletes_metadata=True),
    )

    assert POSTGRES_METADATA in not_erased(metadata_rows_removed=1, kept=left)


def test_an_interrupted_lineage_lookup_still_names_the_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pg: type[_FakeStore]
) -> None:
    def _interrupt(*args: Any, **kwargs: Any) -> set[str]:
        raise KeyboardInterrupt

    monkeypatch.setattr(_postgres_erase, "may_hold_runs", _interrupt)
    path = _capsule(tmp_path, RUN)
    stores = ExternalStores()
    drop_derived_rows(RUN, path, graph=graph_entry(path), external=stores)
    path.rename(path.parent.with_name("aside"))

    with pytest.raises(KeyboardInterrupt):
        stores.purge([RUN])

    assert stores.found(RUN) == [POSTGRES_LINEAGE]


def test_every_id_of_a_capsule_is_looked_up_beside_the_metadata_store(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, pg: type[_FakeStore]
) -> None:
    """A folder named for another run than its manifest: nothing is removed, both are read."""
    asked: list[list[str]] = []

    def _holds(dsn: str, run_ids: list[str], **kwargs: Any) -> set[str]:
        asked.append(run_ids)
        return {KEPT}

    monkeypatch.setattr(_postgres_erase, "may_hold_runs", _holds)

    left = _purge(_capsule(tmp_path, RUN, f"run_id: {KEPT}\n"))

    assert asked == [[RUN, KEPT]]
    assert POSTGRES_LINEAGE in left
    assert (UUID(RUN), TENANT) in pg.rows


@pytest.mark.parametrize(
    ("metadata", "lineage", "same"),
    [
        ("host=db user=app", "host=db user=owner", False),
        ("host=db user=app", "host=db user=app", True),
        ("host=db user=app", "host=db user=owner dbname=app", True),
        ("host=db user=app dbname=nova", "host=db user=owner dbname=nova", True),
    ],
)
def test_a_dsn_without_a_database_name_means_the_database_of_its_user(
    monkeypatch: pytest.MonkeyPatch, metadata: str, lineage: str, same: bool
) -> None:
    for name in ("PGDATABASE", "PGUSER"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NOVAFABRIC_METADATA_BACKEND", "postgres")
    monkeypatch.setenv("NOVAFABRIC_METADATA_DSN", metadata)
    monkeypatch.setenv("NOVA_DSN", lineage)

    assert external.metadata_database_beside_lineage() == ("" if same else metadata)


@pytest.mark.parametrize(("held_in_database", "named"), [({RUN}, True), (set(), False)])
def test_a_hold_placed_after_the_delete_still_looks_for_the_runs_lineage(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pg: type[_FakeStore],
    held_in_database: set[str],
    named: bool,
) -> None:
    """The held run keeps its rows; the record must still say where they are."""
    monkeypatch.setattr(_postgres_erase, "may_hold_runs", lambda *a, **k: held_in_database)
    before = set(pg.rows)
    answers = iter([None])  # free when dispatched, held when the stores are due
    sweep = _sweep(tmp_path, [RUN], lambda _d: next(answers, "legal_hold_active: h1"))

    [record] = sweep()

    assert (POSTGRES_LINEAGE in (record.not_erased or [])) is named
    assert POSTGRES_METADATA in (record.not_erased or [])
    assert pg.rows == before and pg.opened == []
