"""Nova's own direct database opens change nothing in a sealed capsule.

A write refuses a path inside one. A read reads without writing: opening a WAL
database read-write makes side files beside it, even to run one ``SELECT``.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest
from _seal_capsule import seal_in_place
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from novafabric.capsule._manifest_write import SealedCapsuleError
from novafabric.cli.main import app
from novafabric.promote.policy_store import PolicyStore

runner = CliRunner()

SCHEMA = {
    "registry.db": """
        CREATE TABLE eval_results (suite_name TEXT, passed INTEGER, score_json TEXT,
                                   run_at TEXT);
        INSERT INTO eval_results VALUES
            ('s', 1, '{"score": 1.0, "novafabric_version": "1"}', '2026-01-02');
        CREATE TABLE policy_checks (policy_id TEXT, run_id TEXT, result TEXT,
                                    message TEXT, checked_at TEXT);
        INSERT INTO policy_checks VALUES ('p', 'r', 'pass', 'ok', '2026-01-02');
        CREATE TABLE seal_proposals (capsule_id TEXT, proposer TEXT, status TEXT,
                                     proposed_at TEXT);
        INSERT INTO seal_proposals VALUES ('c', 'a', 'open', '2026-01-02');
    """,
    "alias.db": """
        CREATE TABLE alias_table (alias TEXT, canonical TEXT, entity_type TEXT,
                                  confidence REAL, source TEXT, created_at TEXT);
        INSERT INTO alias_table VALUES ('a', 'b', 'model', 1.0, 'manual', '2026-01-02');
    """,
    "dek.db": """
        CREATE TABLE data_subject_deks (subject_id TEXT, dek_hex TEXT);
        INSERT INTO data_subject_deks VALUES ('s', '00');
    """,
}


@pytest.fixture
def capsule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A sealed capsule that already holds WAL databases, closed cleanly."""
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    cap = tmp_path / "capsule"
    state = cap / "state"
    state.mkdir(parents=True)
    (cap / "capsule.yaml").write_text("run_id: r1\nstatus: success\n")
    (cap / "trace.jsonl").write_text('{"span":"root"}\n')
    for name, script in SCHEMA.items():
        conn = sqlite3.connect(state / name)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript(script)
        conn.close()
    policy = PolicyStore(state / "seal.db")
    policy.put('{"rules": []}')
    policy.close()
    seal_in_place(cap, tmp_path / "work")
    return cap


def _stamp(root: Path) -> dict[str, tuple[int, bytes | None]]:
    """Contents and times: a side file made and removed still moves a directory's time."""
    return {
        p.relative_to(root).as_posix(): (
            p.stat().st_mtime_ns,
            p.read_bytes() if p.is_file() else None,
        )
        for p in sorted([root, *root.rglob("*")])
    }


@pytest.fixture
def untouched(capsule: Path) -> Iterator[None]:
    before = _stamp(capsule)
    yield
    assert _stamp(capsule) == before
    result = runner.invoke(app, ["verify", str(capsule)])
    assert result.exit_code == 0, result.output


def _serve(tmp_path: Path) -> TestClient:
    from novafabric.serve.app import create_app

    return TestClient(
        create_app(capsule_dir=tmp_path / "runs", token="t"),
        headers={"host": "127.0.0.1:4321", "Authorization": "Bearer t"},
    )


@pytest.mark.usefixtures("untouched")
def test_the_serve_policy_route_reads_without_writing(
    capsule: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", str(capsule / "state" / "seal.db"))

    response = _serve(tmp_path).get("/api/seal/policy")

    assert response.status_code == 200, response.text
    assert response.json()["configured"] is True
    assert response.json()["created_at"]


@pytest.mark.usefixtures("untouched")
def test_the_server_policy_route_reads_without_writing(
    capsule: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.server.app import create_app
    from novafabric.server.config import ServerConfig

    monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", str(capsule / "state" / "seal.db"))
    config = ServerConfig(db_path=str(tmp_path / "server.db"), insecure_no_auth=True)

    with TestClient(create_app(config)) as client:
        response = client.get("/v0/seal/policy")

    assert response.status_code == 200, response.text
    assert response.json()["created_at"]


@pytest.mark.usefixtures("untouched")
def test_the_alias_listing_reads_without_writing(
    capsule: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_KG_ALIAS_DB", str(capsule / "state" / "alias.db"))

    response = _serve(tmp_path).get("/api/kg/aliases")

    assert response.status_code == 200, response.text
    assert response.json()["count"] == 1


@pytest.mark.usefixtures("untouched")
@pytest.mark.parametrize(
    ("report", "args"),
    [
        ("report_eval_regression", ()),
        ("report_policy_audit", ()),
        ("report_seal_verification", ()),
        ("report_release_comparison", ("1", "1")),
    ],
)
def test_a_report_reads_without_writing(
    report: str, args: tuple[str, ...], capsule: Path
) -> None:
    from novafabric.serve import reports

    _, rows = getattr(reports, report)(capsule / "state" / "registry.db", *args)

    assert rows


@pytest.mark.usefixtures("untouched")
def test_the_run_cache_is_not_built_inside_a_capsule(capsule: Path) -> None:
    from novafabric.serve.reports import _cache_conn

    assert _cache_conn(capsule / "state" / "registry.db") is None


@pytest.mark.usefixtures("untouched")
def test_the_usage_export_refuses_a_registry_inside_a_capsule(capsule: Path) -> None:
    from novafabric.server.usage_export import (
        UsageStoreUnavailableError,
        open_usage_db_read_only,
    )

    with pytest.raises(UsageStoreUnavailableError, match="sealed capsule"):
        open_usage_db_read_only(capsule / "state" / "registry.db")


@pytest.mark.usefixtures("untouched")
def test_no_usage_connection_is_held_on_a_database_inside_a_capsule(capsule: Path) -> None:
    from novafabric.server import usage

    db = capsule / "state" / "registry.db"
    usage.close_anchors()
    usage._ensure_anchor(db)

    held = str(db) in usage._anchors
    usage.close_anchors()
    assert not held


@pytest.mark.usefixtures("untouched")
def test_a_restore_into_a_sealed_capsule_is_refused(capsule: Path, tmp_path: Path) -> None:
    from novafabric.backup.restore import RestoreError, restore_backup

    with pytest.raises(RestoreError, match="sealed capsule"):
        restore_backup(tmp_path / "set.tar.gz", home=capsule / "home")


@pytest.mark.usefixtures("untouched")
def test_a_key_is_not_destroyed_inside_a_capsule(capsule: Path) -> None:
    from novafabric.backup import restore

    dek_db = capsule / "state" / "dek.db"

    with pytest.raises(SealedCapsuleError):
        restore._force_shred_dek(dek_db, "s")
    assert "sealed capsule" in str(restore._try_force_shred(dek_db, "s", None)[0])


@pytest.mark.usefixtures("untouched")
@pytest.mark.parametrize("inside", ["source", "destination"])
def test_a_snapshot_refuses_either_end_inside_a_capsule(
    inside: str, capsule: Path, tmp_path: Path
) -> None:
    from novafabric.backup.coverage import CoverageError, sqlite_snapshot

    plain = tmp_path / "plain.db"
    sqlite3.connect(plain).close()
    src, dst = plain, tmp_path / "copy.db"
    if inside == "source":
        src = capsule / "state" / "registry.db"
    else:
        dst = capsule / "state" / "copy.db"

    with pytest.raises(CoverageError, match="sealed capsule"):
        sqlite_snapshot(src, dst)


@pytest.mark.usefixtures("untouched")
def test_a_metadata_rebuild_refuses_a_target_inside_a_capsule(capsule: Path) -> None:
    from novafabric.object_capsule_store.backend_router import InMemoryWormAdapter
    from novafabric.object_capsule_store.rebuild import rebuild_metadata_db

    with pytest.raises(SealedCapsuleError):
        rebuild_metadata_db(InMemoryWormAdapter(), "", str(capsule / "state" / "new.db"))


@pytest.mark.usefixtures("untouched")
def test_the_metadata_migration_refuses_a_source_inside_a_capsule(capsule: Path) -> None:
    result = runner.invoke(
        app,
        [
            "db", "migrate-to-postgres",
            "--source", str(capsule / "state" / "registry.db"),
            "--target", "postgresql://u@127.0.0.1:1/x",
        ],
    )

    assert result.exit_code == 2, result.output
    assert "sealed capsule" in " ".join(result.output.split())
