"""A configured store that a local purge does not clear must be reported.

No PostgreSQL or JanusGraph is used here, and the KuzuDB file is not a real one. What a
purge does clear is in ``test_purge_external_stores.py``.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.retention.derived import not_erased
from retention.test_sweep_keeps_data import _PURGE, _setup

_APPLY = ["retention", "apply", "-r", "prod", "--yes", "--json"]
_STORE = "postgresql-metadata-store"
_SETTINGS = (
    "NOVAFABRIC_METADATA_BACKEND",
    "NOVAFABRIC_METADATA_TENANT_ID",
    "NOVAFABRIC_BACKEND",
    "NOVAFABRIC_SERVER_BACKEND",
    "NOVAFABRIC_POSTGRES_DSN",
    "NOVA_DSN",
    "NOVA_KG_PATH",
    "NOVA_KUZU_PATH",
    "NOVA_KUZU_DB_PATH",
    "NOVA_LINEAGE_BACKEND",
    "NOVA_JANUSGRAPH_URL",
    "NOVA_NATS_URL",
    "NOVA_NATS_STREAM",
    "NOVAFABRIC_SPOOL_STREAM",
    "NOVAFABRIC_SPOOL_DIR",
    "OPENLINEAGE_FILE",
    "OPENLINEAGE_URL",
    "NOVA_EVIDENCE_DUCKDB_PATH",
    "NOVA_CLICKHOUSE_URL",
)


@pytest.fixture(autouse=True)
def _no_ambient_stores(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name in _SETTINGS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)  # the KuzuDB default path is relative


def _run(*args: str) -> object:
    return CliRunner().invoke(app, list(args))


def _date_manifest(capsule: Path) -> None:
    """Date capsule.yaml: an undated capsule counts as 0 days old and is kept."""
    with (capsule / "capsule.yaml").open("a", encoding="utf-8") as fh:
        fh.write("created_at: '2020-01-01T00:00:00+00:00'\n")


def test_a_purge_with_a_postgres_metadata_store_is_reported_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _setup(tmp_path, monkeypatch, _PURGE)
    monkeypatch.setenv("NOVAFABRIC_METADATA_BACKEND", "postgres")

    res = _run(*_APPLY)

    assert res.exit_code == 4, res.output
    assert not capsule.exists()
    out = json.loads(res.stdout)
    assert out["not_erased"] == [_STORE]
    assert [r["not_erased"] for r in out["due"]] == [[_STORE]]
    assert "erasure is incomplete" in res.stderr
    assert _STORE in (tmp_path / "audit.jsonl").read_text()


def test_a_purge_with_the_default_store_is_not_marked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _setup(tmp_path, monkeypatch, _PURGE)
    monkeypatch.delenv("NOVAFABRIC_METADATA_BACKEND", raising=False)

    res = _run(*_APPLY)

    assert res.exit_code == 0, res.output
    out = json.loads(res.stdout)
    assert "not_erased" not in out
    assert "not_erased" not in out["due"][0]


def test_capsule_delete_with_a_postgres_metadata_store_is_reported_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _setup(tmp_path, monkeypatch, _PURGE)
    monkeypatch.setenv("NOVAFABRIC_METADATA_BACKEND", "postgres")

    _date_manifest(capsule)

    res = _run("capsule", "delete", "cap-old", "-r", "prod", "--age-days", "400")

    assert res.exit_code == 4, res.output
    assert not capsule.exists()
    assert "erasure is incomplete" in res.output
    assert _STORE in (tmp_path / "audit.jsonl").read_text()


def test_capsule_delete_with_the_default_store_exits_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _setup(tmp_path, monkeypatch, _PURGE)
    monkeypatch.delenv("NOVAFABRIC_METADATA_BACKEND", raising=False)

    _date_manifest(capsule)

    res = _run("capsule", "delete", "cap-old", "-r", "prod", "--age-days", "400")

    assert res.exit_code == 0, res.output
    assert "incomplete" not in res.output


@pytest.mark.parametrize(
    ("name", "value", "store"),
    [
        ("NOVAFABRIC_BACKEND", "postgres", "postgresql-lineage"),
        ("NOVAFABRIC_SERVER_BACKEND", "Postgres", "postgresql-lineage"),
        ("NOVAFABRIC_POSTGRES_DSN", "postgresql://db/nova", "postgresql-lineage"),
        ("NOVA_DSN", "postgresql://db/nova", "postgresql-lineage"),
        ("NOVA_KG_PATH", "/not-mounted/kg.kuzu", "knowledge-graph"),
        ("NOVA_KUZU_PATH", "/data/lineage.kuzu", "kuzudb-lineage"),
        ("NOVA_KUZU_DB_PATH", "/data/lineage.kuzu", "kuzudb-lineage"),
        ("NOVA_LINEAGE_BACKEND", "kuzudb", "kuzudb-lineage"),
        ("NOVA_LINEAGE_BACKEND", "janusgraph", "janusgraph-lineage"),
        ("NOVA_JANUSGRAPH_URL", "ws://graph:8182/gremlin", "janusgraph-lineage"),
        ("NOVA_LINEAGE_BACKEND", "age", "non-sqlite-lineage"),
        ("NOVA_NATS_URL", "nats://broker.invalid:4222", "nats-jetstream"),
        ("NOVA_NATS_STREAM", "NOVA_EVIDENCE", "nats-jetstream"),
        ("OPENLINEAGE_FILE", "events.jsonl", "openlineage-file"),
        ("OPENLINEAGE_URL", "http://lineage.invalid/api", "openlineage-endpoint"),
        ("NOVA_EVIDENCE_DUCKDB_PATH", "evidence.duckdb", "duckdb-evidence-store"),
        ("NOVA_CLICKHOUSE_URL", "clickhouse://ch.invalid", "clickhouse-evidence-store"),
    ],
)
def test_each_configured_backend_is_named(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str, store: str
) -> None:
    monkeypatch.setenv(name, value)

    assert not_erased() == [store]


def test_a_graph_of_nova_kg_path_that_is_here_is_not_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Present: the delete purges it, so there is nothing to report.
    (tmp_path / "kg.kuzu").write_bytes(b"graph")
    monkeypatch.setenv("NOVA_KG_PATH", str(tmp_path / "kg.kuzu"))

    assert not_erased() == []


def test_a_graph_already_named_is_named_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVA_KG_PATH", "/not-mounted/kg.kuzu")

    assert not_erased(kept=["knowledge-graph"]) == ["knowledge-graph"]


def test_capsule_delete_with_a_missing_graph_is_reported_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _setup(tmp_path, monkeypatch, _PURGE)
    monkeypatch.delenv("NOVAFABRIC_METADATA_BACKEND", raising=False)
    monkeypatch.setenv("NOVA_KG_PATH", str(tmp_path / "not-mounted" / "kg.kuzu"))
    _date_manifest(capsule)

    res = _run("capsule", "delete", "cap-old", "-r", "prod", "--age-days", "400")

    assert res.exit_code == 4, res.output
    assert not capsule.exists()
    assert "knowledge-graph" in (tmp_path / "audit.jsonl").read_text()


def test_sqlite_settings_name_no_store(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_BACKEND", "sqlite")
    monkeypatch.setenv("NOVA_LINEAGE_BACKEND", "sqlite")

    assert not_erased() == []


@pytest.mark.parametrize("configured", [None, "elsewhere.kuzu"])
def test_a_purge_beside_a_file_kuzu_cannot_open_is_reported_incomplete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, configured: str | None
) -> None:
    capsule = _setup(tmp_path, monkeypatch, _PURGE)
    graph = tmp_path / (configured or ".nova/kg/lineage.kuzu")
    graph.parent.mkdir(parents=True, exist_ok=True)
    graph.write_bytes(b"not a KuzuDB file")
    if configured:
        monkeypatch.setenv("NOVA_KUZU_PATH", str(graph))

    res = _run(*_APPLY)

    assert res.exit_code == 4, res.output
    assert not capsule.exists()
    assert json.loads(res.stdout)["not_erased"] == ["kuzudb-lineage"]
    assert graph.read_bytes() == b"not a KuzuDB file"


@pytest.mark.parametrize(
    "name", ["00000001.jsonl", "00000002.jsonl.tmp", "2.7.ab.jsonl.staged", "3.unreadable"]
)
def test_spool_segments_on_disk_are_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    spool = tmp_path / "spool"
    spool.mkdir()
    (spool / "checkpoint.json").write_text("{}")
    monkeypatch.setenv("NOVAFABRIC_SPOOL_DIR", str(spool))
    assert not_erased() == []

    (spool / name).write_text("{}\n")

    assert not_erased() == ["local-spool"]


def test_an_evidence_duckdb_is_named_only_when_it_holds_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    duckdb = pytest.importorskip("duckdb")
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path))
    path = str(tmp_path / "evidence.duckdb")
    with duckdb.connect(path) as conn:  # what a cost report leaves behind
        conn.execute("CREATE TABLE capsule_events (run_id VARCHAR)")
    assert not_erased() == []

    with duckdb.connect(path) as conn:
        conn.execute("INSERT INTO capsule_events VALUES ('r1')")

    assert not_erased() == ["duckdb-evidence-store"]


def test_an_unreadable_evidence_duckdb_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path))
    (tmp_path / "evidence.duckdb").write_bytes(b"not a database")

    assert not_erased() == ["duckdb-evidence-store"]
