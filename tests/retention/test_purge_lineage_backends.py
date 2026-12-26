"""With an opt-in, a purge removes the run from a PostgreSQL and a JanusGraph lineage store.

No server is used. The PostgreSQL statements run on an in-memory DuckDB, and the Gremlin
steps on a small graph kept here. The same removals against real servers are in
``tests/lineage/test_postgres_backend.py`` and ``tests/lineage/test_janusgraph_backend.py``.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.lineage import _janusgraph_erase, _postgres_erase
from novafabric.retention.derived import drop_derived_rows, graph_entry, not_erased
from novafabric.retention.external import (
    JANUSGRAPH_LINEAGE,
    POSTGRES_LINEAGE,
    POSTGRES_METADATA,
    SHARED_LINEAGE_ENV,
    ExternalStores,
)
from novafabric.retention.holds import place_hold
from retention.test_purge_uncovered_stores import _APPLY, _SETTINGS
from retention.test_sweep_keeps_data import _PURGE, _setup

RUN, CHILD = "run-a", "run-b"
_DSN = "postgresql://nova:hunter2@db.invalid/nova"
_URL = "ws://nova:hunter2@graph.invalid:8182/gremlin"


@pytest.fixture(autouse=True)
def _own_settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _SETTINGS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv(SHARED_LINEAGE_ENV, "1")
    monkeypatch.delenv("NOVAFABRIC_METADATA_DSN", raising=False)
    monkeypatch.chdir(tmp_path)
    # A fake metadata database here has no lineage tables.
    monkeypatch.setattr(_postgres_erase, "may_hold_runs", lambda *a, **k: set())


class _Eraser:
    """Stands in for one ``forget_runs``: records the calls, answers or raises."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, list[str]]] = []
        self.in_doubt: set[str] = set()
        self.fails: Exception | None = None
        self.has_metadata: bool | None = None

    def __call__(self, target: str, run_ids: list[str], **bounds: float) -> Any:
        assert bounds and all(value > 0 for value in bounds.values())
        self.calls.append((target, run_ids))
        if self.fails is not None:
            raise self.fails
        if self.has_metadata is None:
            return self.in_doubt
        return _postgres_erase.Erased(self.in_doubt, self.has_metadata)


_Case = tuple[str, _Eraser, str]


@pytest.fixture(params=[POSTGRES_LINEAGE, JANUSGRAPH_LINEAGE])
def case(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> _Case:
    """A configured store: its name, its stand-in eraser and the address it was given."""
    eraser = _Eraser()
    if request.param == POSTGRES_LINEAGE:
        eraser.has_metadata = False
        monkeypatch.setenv("NOVAFABRIC_POSTGRES_DSN", _DSN)
        monkeypatch.setattr(_postgres_erase, "forget_runs", eraser)
        return request.param, eraser, "db.invalid"
    monkeypatch.setenv("NOVA_JANUSGRAPH_URL", _URL)
    monkeypatch.setattr(_janusgraph_erase, "forget_runs", eraser)
    return request.param, eraser, "graph.invalid"


def _capsule(tmp_path: Path, name: str = RUN, manifest: str | None = None) -> Path:
    path = tmp_path / "capsules" / name
    path.mkdir(parents=True)
    (path / "capsule.yaml").write_text(manifest or f"run_id: {name}\n")
    return path


def _purge(path: Path) -> list[str]:
    stores = ExternalStores()
    left: list[str] = []
    drop_derived_rows(path.name, path, graph=graph_entry(path), left=left, external=stores)
    path.rename(path.parent.with_name("aside"))
    stores.purge([path.name])
    return not_erased(kept=left, cleared=stores.cleared(path.name))


def _lineage_audit(tmp_path: Path) -> list[dict[str, Any]]:
    """The audit entries about the shared lineage stores."""
    log = tmp_path / "audit.jsonl"
    lines = log.read_text().splitlines() if log.exists() else []
    return [
        entry
        for entry in map(json.loads, lines)
        if entry.get("details", {}).get("scope") == "shared_lineage"
    ]


# ── What is audited ─────────────────────────────────────────────────────────


def test_a_removal_is_audited(tmp_path: Path, case: _Case) -> None:
    store, _, _ = case

    _purge(_capsule(tmp_path))

    [entry] = _lineage_audit(tmp_path)
    assert entry["event_type"] == "run.index_delete"
    assert entry["resource_id"] == RUN
    assert entry["actor"] == "system"
    assert entry["details"] == {
        "scope": "shared_lineage",
        "cleared": [store],
        "may_remain": [],
        "via": "capsule_delete",
    }


@pytest.mark.parametrize("how", ["in_doubt", "fails", "unclear_manifest"])
def test_an_unconfirmed_removal_is_audited_as_such(
    tmp_path: Path, case: _Case, how: str
) -> None:
    store, eraser, _ = case
    manifest = None
    if how == "in_doubt":
        eraser.in_doubt = {RUN}
    elif how == "fails":
        eraser.fails = OSError(f"cannot reach {_DSN} {_URL}")
    else:
        manifest = "created_at: [never closed\n"

    _purge(_capsule(tmp_path, manifest=manifest))

    [entry] = _lineage_audit(tmp_path)
    assert entry["details"]["cleared"] == []
    assert entry["details"]["may_remain"] == [store]
    assert "hunter2" not in (tmp_path / "audit.jsonl").read_text()


def test_nothing_is_audited_when_no_store_is_asked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: _Case
) -> None:
    monkeypatch.delenv(SHARED_LINEAGE_ENV)

    _purge(_capsule(tmp_path))

    assert _lineage_audit(tmp_path) == []


@pytest.mark.parametrize(
    ("metadata_dsn", "found"),
    [("service=registry", []), ("service=meta", [POSTGRES_METADATA])],
)
def test_two_services_are_two_databases(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, metadata_dsn: str, found: list[str]
) -> None:
    eraser = _Eraser()
    eraser.has_metadata = True
    monkeypatch.setenv("NOVA_DSN", "service=registry")
    monkeypatch.setenv("NOVAFABRIC_METADATA_BACKEND", "postgres")
    monkeypatch.setenv("NOVAFABRIC_METADATA_DSN", metadata_dsn)
    monkeypatch.setattr(_postgres_erase, "forget_runs", eraser)
    path = _capsule(tmp_path)
    stores = ExternalStores(caller_deletes_metadata=True)
    drop_derived_rows(path.name, path, graph=graph_entry(path), external=stores)
    path.rename(path.parent.with_name("aside"))
    stores.purge([RUN])

    assert stores.found(RUN) == found


# ── What is reported ────────────────────────────────────────────────────────


def test_a_cleared_store_is_not_named(tmp_path: Path, case: _Case) -> None:
    _, eraser, host = case

    assert _purge(_capsule(tmp_path)) == []
    [(target, run_ids)] = eraser.calls
    assert host in target
    assert run_ids == [RUN]


@pytest.mark.parametrize("value", [None, "", "0", "true"])
def test_without_the_opt_in_the_store_is_named_and_not_opened(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: _Case, value: str | None
) -> None:
    store, eraser, _ = case
    if value is None:
        monkeypatch.delenv(SHARED_LINEAGE_ENV)
    else:
        monkeypatch.setenv(SHARED_LINEAGE_ENV, value)
    capsule = _setup(tmp_path, monkeypatch, _PURGE)

    assert not ExternalStores().present()
    res = CliRunner().invoke(app, _APPLY)
    assert res.exit_code == 4, res.output
    assert not capsule.exists()
    assert json.loads(res.stdout)["not_erased"] == [store]
    assert eraser.calls == []


def test_metadata_tables_that_no_setting_names_are_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    eraser = _Eraser()
    eraser.has_metadata = True
    monkeypatch.setenv("NOVA_DSN", _DSN)
    monkeypatch.setattr(_postgres_erase, "forget_runs", eraser)
    _setup(tmp_path, monkeypatch, _PURGE)

    res = CliRunner().invoke(app, _APPLY)
    assert res.exit_code == 4, res.output
    assert json.loads(res.stdout)["not_erased"] == [POSTGRES_METADATA]


@pytest.mark.parametrize(
    ("metadata_dsn", "found"),
    [("host=db.invalid dbname=nova user=app", []), ("host=b.invalid", [POSTGRES_METADATA])],
)
def test_the_configured_metadata_store_is_reported_only_by_itself(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, metadata_dsn: str, found: list[str]
) -> None:
    eraser = _Eraser()
    eraser.has_metadata = True
    monkeypatch.setenv("NOVA_DSN", _DSN)
    monkeypatch.setenv("NOVAFABRIC_METADATA_BACKEND", "postgres")
    monkeypatch.setenv("NOVAFABRIC_METADATA_DSN", metadata_dsn)
    monkeypatch.setattr(_postgres_erase, "forget_runs", eraser)
    path = _capsule(tmp_path)
    stores = ExternalStores(caller_deletes_metadata=True)
    drop_derived_rows(path.name, path, graph=graph_entry(path), external=stores)
    path.rename(path.parent.with_name("aside"))
    stores.purge([RUN])

    assert stores.found(RUN) == found
    left = not_erased(
        metadata_rows_removed=1, kept=stores.found(RUN), cleared=stores.cleared(RUN)
    )
    assert left == found


def test_a_run_the_store_may_still_hold_is_named(tmp_path: Path, case: _Case) -> None:
    store, eraser, _ = case
    eraser.in_doubt = {RUN}

    assert _purge(_capsule(tmp_path)) == [store]


def test_a_failure_is_named_and_shows_no_address(
    tmp_path: Path, case: _Case, caplog: pytest.LogCaptureFixture
) -> None:
    store, eraser, _ = case
    eraser.fails = OSError(f"cannot reach {_DSN} {_URL}")

    assert _purge(_capsule(tmp_path)) == [store]
    assert "OSError" in caplog.text
    assert "hunter2" not in caplog.text


def test_an_unclear_manifest_keeps_the_store_named(tmp_path: Path, case: _Case) -> None:
    store, eraser, _ = case

    assert _purge(_capsule(tmp_path, manifest="created_at: [never closed\n")) == [store]
    assert eraser.calls


def test_a_run_that_another_capsule_has_is_not_removed(tmp_path: Path, case: _Case) -> None:
    store, eraser, _ = case
    _capsule(tmp_path, "copy", f"run_id: {RUN}\n")

    assert _purge(_capsule(tmp_path)) == [store]
    assert eraser.calls == []


def test_a_legal_hold_keeps_the_rows(tmp_path: Path, case: _Case) -> None:
    store, eraser, _ = case
    path = _capsule(tmp_path)
    (tmp_path / "home/registries/prod").mkdir(parents=True)
    place_hold("legal", reason="case", actor="t")

    assert _purge(path) == [store]
    assert eraser.calls == []


def test_retention_apply_exits_zero_only_when_the_store_was_cleared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: _Case
) -> None:
    store, eraser, _ = case
    capsule = _setup(tmp_path, monkeypatch, _PURGE)

    res = CliRunner().invoke(app, _APPLY)
    assert res.exit_code == 0, res.output
    assert not capsule.exists()
    assert "not_erased" not in json.loads(res.stdout)
    assert len(eraser.calls) == 1

    eraser.fails = OSError()
    again = tmp_path / "again"
    again.mkdir()
    _setup(again, monkeypatch, _PURGE)
    res = CliRunner().invoke(app, _APPLY)
    assert res.exit_code == 4, res.output
    assert json.loads(res.stdout)["not_erased"] == [store]


def test_every_postgres_address_must_be_cleared(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_POSTGRES_DSN", _DSN)
    monkeypatch.setenv("NOVA_DSN", "postgresql://copy.invalid/nova")
    asked: list[str] = []

    def _forget(dsn: str, run_ids: list[str], **_: int) -> _postgres_erase.Erased:
        asked.append(dsn)
        return _postgres_erase.Erased(set(run_ids) if "copy.invalid" in dsn else set(), False)

    monkeypatch.setattr(_postgres_erase, "forget_runs", _forget)

    assert _purge(_capsule(tmp_path)) == [POSTGRES_LINEAGE]
    assert len(asked) == 2


@pytest.mark.parametrize(
    ("settings", "store"),
    [
        ({"NOVA_LINEAGE_BACKEND": "janusgraph"}, JANUSGRAPH_LINEAGE),
        ({"NOVAFABRIC_SERVER_BACKEND": "postgres"}, POSTGRES_LINEAGE),
        # Which database the registry is in is not known, only where a copy is.
        ({"NOVAFABRIC_BACKEND": "postgres", "NOVA_DSN": _DSN}, POSTGRES_LINEAGE),
        ({"NOVA_LINEAGE_BACKEND": "age", "NOVA_DSN": _DSN}, "non-sqlite-lineage"),
    ],
)
def test_a_store_without_an_address_stays_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, settings: dict[str, str], store: str
) -> None:
    for name, value in settings.items():
        monkeypatch.setenv(name, value)
    eraser = _Eraser()
    eraser.has_metadata = False
    monkeypatch.setattr(_postgres_erase, "forget_runs", eraser)

    assert _purge(_capsule(tmp_path)) == [store]


# ── PostgreSQL: the statements ──────────────────────────────────────────────


class _Duck:
    """A psycopg-like connection on DuckDB; *tables* answers the catalog query."""

    def __init__(self, tables: list[tuple[str, bool]]) -> None:
        duckdb = pytest.importorskip("duckdb")
        self._db = duckdb.connect()
        self._tables = tables
        self._db.execute(
            "CREATE TABLE lineage_nodes (node_id TEXT, kind TEXT, ref TEXT, "
            "first_seen_capsule_run_id TEXT)"
        )
        self._db.execute(
            "CREATE TABLE lineage_edges "
            "(source_id TEXT, target_id TEXT, capsule_run_id TEXT, payload TEXT)"
        )

    def execute(self, sql: str, params: tuple[Any, ...] = ()) -> Any:
        if "pg_class" in sql:
            return _Rows(self._tables)
        if sql.startswith("LOCK TABLE"):
            return None
        return self._db.execute(sql.replace("%s", "?"), list(params))

    def rows(self, sql: str) -> list[Any]:
        return sorted(row[0] for row in self._db.execute(sql).fetchall())


class _Rows:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def fetchall(self) -> list[Any]:
        return self._rows


_BOTH = [("lineage_edges", True), ("lineage_nodes", True)]


def _seeded(tables: list[tuple[str, bool]] = _BOTH) -> _Duck:
    """``run-a`` used ``own`` and ``shared``; its child ``run-b`` used ``shared``."""
    conn = _Duck(tables)
    for node, kind, seen in (
        (RUN, "run", RUN), (CHILD, "run", CHILD), ("own", "asset", RUN), ("shared", "asset", RUN),
        ("theirs", "asset", CHILD),
    ):
        conn.execute("INSERT INTO lineage_nodes VALUES (?, ?, ?, ?)", (node, kind, node, seen))
    for source, target, run in (
        (RUN, "own", RUN), (RUN, "shared", RUN), (CHILD, "shared", CHILD), (RUN, "theirs", RUN),
    ):
        _add(conn, source, target, run)
    return conn


def _add(conn: _Duck, source: str, target: str, run: str, payload: str | None = None) -> None:
    payload = json.dumps({"capsule_run_id": run}) if payload is None else payload
    conn.execute("INSERT INTO lineage_edges VALUES (?, ?, ?, ?)", (source, target, run, payload))


def test_pg_only_the_runs_edges_and_unused_nodes_go() -> None:
    conn = _seeded()

    assert _postgres_erase._forget(conn, [RUN]) == set()

    assert conn.rows("SELECT capsule_run_id FROM lineage_edges") == [CHILD]
    # "theirs" was introduced by the other run, as in the local graph.
    assert conn.rows("SELECT ref FROM lineage_nodes") == [CHILD, "shared", "theirs"]
    assert conn.rows(
        f"SELECT ref FROM lineage_nodes WHERE first_seen_capsule_run_id = '{RUN}'"
    ) == []


@pytest.mark.parametrize("extra", [("lineage_edges", False), ("LNode", True)])
def test_pg_lineage_that_is_out_of_reach_keeps_the_run_in_doubt(extra: tuple[str, bool]) -> None:
    conn = _seeded([*_BOTH, extra])

    assert _postgres_erase._forget(conn, [RUN]) == {RUN}
    assert conn.rows("SELECT capsule_run_id FROM lineage_edges") == [CHILD]


def test_pg_a_database_without_lineage_tables_holds_no_run() -> None:
    assert _postgres_erase._forget(_Duck([]), [RUN]) == set()
    assert _postgres_erase._forget(_Duck([("LNode", True)]), [RUN]) == {RUN}


@pytest.mark.parametrize(
    ("recorded_by", "payload"),
    [
        ("", None),
        ("old-folder", json.dumps({"capsule_run_id": RUN})),
        ("old-folder", "{ damaged"),
    ],
)
@pytest.mark.parametrize("node", [RUN, f"artifact:{RUN}:out.csv"])
def test_pg_an_edge_that_may_be_the_runs_keeps_it_in_doubt(
    node: str, recorded_by: str, payload: str | None
) -> None:
    conn = _seeded()
    kind = "run" if node == RUN else "artifact"
    if kind == "artifact":
        conn.execute("INSERT INTO lineage_nodes VALUES (?, ?, ?, NULL)", (node, kind, node))
    _add(conn, node, "own", recorded_by, payload)

    assert _postgres_erase._forget(conn, [RUN, "run-z", "run"]) == {RUN}


def test_pg_a_childs_edge_leaves_no_doubt_about_its_parent() -> None:
    conn = _seeded()
    _add(conn, CHILD, RUN, CHILD)

    assert _postgres_erase._forget(conn, [RUN]) == set()
    assert RUN in conn.rows("SELECT ref FROM lineage_nodes")


def test_pg_the_node_of_another_run_stays() -> None:
    conn = _seeded()
    conn.execute("INSERT INTO lineage_nodes VALUES ('live', 'run', 'live', NULL)")
    _add(conn, RUN, "live", RUN)

    assert _postgres_erase._forget(conn, [RUN]) == set()
    assert "live" in conn.rows("SELECT ref FROM lineage_nodes")


# ── JanusGraph: the steps ───────────────────────────────────────────────────


class _Graph:
    """Runs the bytecode of the few Gremlin steps the purge uses, on dicts."""

    def __init__(self) -> None:
        self.vertices: dict[int, dict[str, Any]] = {}
        self.edges: dict[int, dict[str, Any]] = {}
        self.timeouts: list[int] = []

    def edge(self, source: int, target: int, **properties: str) -> None:
        self.edges[100 + len(self.edges)] = {"ends": (source, target), **properties}

    def submit(self, bytecode: Any) -> Any:
        from gremlin_python.driver.remote_connection import RemoteTraversal
        from gremlin_python.process.traversal import Traverser

        for _name, strategy in bytecode.source_instructions:
            self.timeouts.append(strategy.configuration["evaluationTimeout"])
        found = self._run(bytecode, [])
        return RemoteTraversal(iter([Traverser(value) for value in found]))

    def _run(self, bytecode: Any, items: list[Any]) -> list[Any]:
        for name, *args in bytecode.step_instructions:
            items = list(getattr(self, f"_{name}")(items, *args))
        return items

    def _item(self, key: int) -> dict[str, Any]:
        return self.vertices.get(key) or self.edges[key]

    def _V(self, _: list[Any], *ids: Any) -> Iterable[int]:
        return [i for i in self.vertices if not ids or i in ids]

    def _E(self, _: list[Any]) -> Iterable[int]:
        return list(self.edges)

    def _has(self, items: list[int], key: str, wanted: Any) -> Iterable[int]:
        values = getattr(wanted, "value", [wanted])
        return [i for i in items if key in self._item(i) and self._item(i)[key] in values]

    def _hasNot(self, items: list[int], key: str) -> Iterable[int]:
        return [i for i in items if key not in self._item(i)]

    def _outV(self, items: list[int]) -> Iterable[int]:
        return [self.edges[i]["ends"][0] for i in items]

    def _outE(self, items: list[int]) -> Iterable[int]:
        return [e for i in items for e, edge in self.edges.items() if i == edge["ends"][0]]

    def _inE(self, items: list[int]) -> Iterable[int]:
        return [e for i in items for e, edge in self.edges.items() if i == edge["ends"][1]]

    def _bothV(self, items: list[int]) -> Iterable[int]:
        return [end for i in items for end in self.edges[i]["ends"]]

    def _bothE(self, items: list[int]) -> Iterable[int]:
        return [e for i in items for e, edge in self.edges.items() if i in edge["ends"]]

    def _dedup(self, items: list[int]) -> Iterable[int]:
        return dict.fromkeys(items)

    def _id(self, items: list[int]) -> Iterable[int]:
        return items

    def _not(self, items: list[int], inner: Any) -> Iterable[int]:
        return [i for i in items if not self._run(inner, [i])]

    def _where(self, items: list[int], inner: Any) -> Iterable[int]:
        return [i for i in items if self._run(inner, [i])]

    def _or(self, items: list[int], *inner: Any) -> Iterable[int]:
        return [i for i in items if any(self._run(one, [i]) for one in inner)]

    def _values(self, items: list[int], key: str) -> Iterable[Any]:
        return [self._item(i)[key] for i in items if key in self._item(i)]

    def _drop(self, items: list[int]) -> Iterable[int]:
        for i in items:
            self.vertices.pop(i, None)
            self.edges.pop(i, None)
        return []  # and no step for iterate(), which JanusGraph 1.1 refuses


@pytest.fixture()
def graph(monkeypatch: pytest.MonkeyPatch) -> _Graph:
    """``run-a`` used ``own`` (3) and ``shared`` (4); its child ``run-b`` used ``shared``."""
    pytest.importorskip("gremlin_python")
    from gremlin_python.process.anonymous_traversal import traversal

    found = _Graph()
    found.vertices = {
        1: {"run_id": RUN}, 2: {"run_id": CHILD}, 3: {"node_ref": "own"}, 4: {"node_ref": "shared"},
    }
    found.edge(1, 3, capsule_run_id=RUN)
    found.edge(1, 4, capsule_run_id=RUN)
    found.edge(2, 4, capsule_run_id=CHILD)

    def _connect(self: Any, **transport: float) -> None:
        assert transport["read_timeout"] > 0
        self._g = traversal().withRemote(found)

    monkeypatch.setattr(
        "novafabric.lineage.backends.janusgraph.JanusGraphLineageStore._connect", _connect
    )
    return found


def _forget(run_ids: list[str], timeout_s: float = 20) -> set[str]:
    return _janusgraph_erase.forget_runs(_URL, run_ids, timeout_s=timeout_s)


def test_janus_only_the_runs_edges_and_unused_vertices_go(graph: _Graph) -> None:
    assert _forget([RUN]) == set()

    assert set(graph.vertices) == {2, 4}
    assert [e["capsule_run_id"] for e in graph.edges.values()] == [CHILD]
    assert graph.timeouts and all(0 < t <= 20_000 for t in graph.timeouts)


def test_janus_a_parent_that_a_childs_edge_names_stays(graph: _Graph) -> None:
    graph.edge(2, 1, capsule_run_id=CHILD)

    assert _forget([RUN]) == set()
    assert set(graph.vertices) == {1, 2, 4}


def test_janus_a_run_without_an_edge_goes(graph: _Graph) -> None:
    graph.vertices[5] = {"run_id": "run-c"}

    assert _forget(["run-c"]) == set()
    assert 5 not in graph.vertices
    assert len(graph.edges) == 3


@pytest.mark.parametrize("properties", [{}, {"capsule_run_id": ""}])
def test_janus_an_edge_without_its_run_keeps_that_run_in_doubt(
    graph: _Graph, properties: dict[str, str]
) -> None:
    graph.edge(1, 4, **properties)

    assert _forget([RUN]) == {RUN}
    assert 1 in graph.vertices


def test_janus_the_vertex_of_another_run_stays(graph: _Graph) -> None:
    graph.vertices[5] = {"run_id": "live"}
    graph.edge(1, 5, capsule_run_id=RUN)

    assert _forget([RUN]) == set()
    assert 5 in graph.vertices


@pytest.mark.parametrize("ends", [(1, 4), (4, 1)])
def test_janus_an_edge_only_the_run_records_keeps_it_in_doubt(
    graph: _Graph, ends: tuple[int, int]
) -> None:
    graph.edge(*ends, capsule_run_id="old-folder")

    assert _forget([RUN]) == {RUN}


def test_janus_an_unnamed_edge_at_an_artifact_keeps_its_run_in_doubt(graph: _Graph) -> None:
    graph.vertices[5] = {"node_ref": f"artifact:{RUN}:out.csv"}
    graph.edge(5, 4)

    assert _forget([RUN, "run"]) == {RUN}


def test_janus_works_inside_a_running_event_loop(graph: _Graph) -> None:
    async def _route() -> set[str]:
        return _forget([RUN])

    assert asyncio.run(_route()) == set()


def test_janus_a_silent_server_is_not_waited_for(monkeypatch: pytest.MonkeyPatch) -> None:
    pytest.importorskip("gremlin_python")
    wait: Callable[..., None] = lambda self, **_: time.sleep(3)  # noqa: E731
    monkeypatch.setattr(
        "novafabric.lineage.backends.janusgraph.JanusGraphLineageStore._connect", wait
    )
    started = time.monotonic()

    with pytest.raises(TimeoutError):
        _forget([RUN], timeout_s=0.2)
    assert time.monotonic() - started < 2
