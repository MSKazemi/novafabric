"""The registry stays consistent when a write is interrupted or raced.

Each competing writer runs at the exact point where another process could: after
the operation under test has read the asset, before it writes.
"""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Any

import pytest

from novafabric.lineage._store import LineageStore
from novafabric.registry import labels, prompts, service, store
from novafabric.spec.models import AssetStatus, PromptSpec


@pytest.fixture
def db(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    return tmp_path / "reg.db"


def _rows(db: Path, sql: str) -> list[tuple[Any, ...]]:
    conn = store.get_connection(db)
    try:
        return [tuple(r) for r in conn.execute(sql)]
    finally:
        conn.close()


def _register(db: Path, body: str, *path: AssetStatus) -> None:
    record, _ = prompts.register_prompt_version("greet", body, db_path=db)
    for status in path:
        service.promote_asset("greet", str(record["version"]), status, actor="ops", db_path=db)


def test_an_interrupted_history_backfill_runs_again(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _register(db, "one", AssetStatus.staging, AssetStatus.production)
    conn = store.get_connection(db)
    try:
        conn.execute("DROP TABLE asset_status_history")  # a registry that predates it
        conn.commit()

        def locked(*_args: Any, **_kwargs: Any) -> None:
            raise sqlite3.OperationalError("database is locked")

        with monkeypatch.context() as patch:
            patch.setattr(store, "record_status_change", locked)
            with pytest.raises(sqlite3.OperationalError):
                store.init_schema(conn, force=True)
        store.init_schema(conn, force=True)
    finally:
        conn.close()

    assert _rows(db, "SELECT version, to_status, via FROM asset_status_history") == [
        ("1", "production", "backfill")
    ]


def test_promote_does_not_overwrite_a_concurrent_status_change(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _register(db, "one", AssetStatus.staging)
    real_gates = service._check_promote_gates

    def gates_then_competing_archive(*args: Any, **kwargs: Any) -> None:
        real_gates(*args, **kwargs)
        monkeypatch.setattr(service, "_check_promote_gates", real_gates)
        service.promote_asset("greet", "1", AssetStatus.archived, actor="other", db_path=db)

    monkeypatch.setattr(service, "_check_promote_gates", gates_then_competing_archive)
    with pytest.raises(service.InvalidLifecycleTransitionError, match="changed"):
        service.promote_asset("greet", "1", AssetStatus.production, actor="ops", db_path=db)

    assert _rows(db, "SELECT status, promoted_by FROM assets") == [("archived", "other")]
    assert _rows(
        db, "SELECT COUNT(*) FROM asset_status_history WHERE to_status = 'production'"
    ) == [(0,)]


def test_rollback_keeps_production_when_the_target_is_removed_concurrently(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _register(db, "one", AssetStatus.staging, AssetStatus.production, AssetStatus.archived)
    _register(db, "two", AssetStatus.staging, AssetStatus.production)
    real_now = service._now

    def unregister_target_then_now() -> str:
        monkeypatch.setattr(service, "_now", real_now)
        service.unregister_asset("greet", "1", actor="other", db_path=db)
        return real_now()

    # The first clock read in a rollback comes after the gate, before the transaction.
    monkeypatch.setattr(service, "_now", unregister_target_then_now)
    with pytest.raises(service.RollbackError, match="changed"):
        service.rollback_asset("greet", "1", actor="ops", db_path=db)

    assert _rows(db, "SELECT version, status FROM assets") == [("2", "production")]


def test_concurrent_set_label_records_the_version_it_actually_replaced(
    db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for body in ("one", "two", "three"):
        _register(db, body)
    labels.set_label("greet", "production", "1", db_path=db)
    real_hash = labels._content_hash
    competitor = threading.Thread(
        target=labels.set_label, args=("greet", "production", "3"), kwargs={"db_path": db}
    )

    def hash_while_a_competitor_moves(row: sqlite3.Row) -> str | None:
        monkeypatch.setattr(labels, "_content_hash", real_hash)
        competitor.start()
        competitor.join(timeout=0.5)  # still blocked here when the move holds the lock
        return real_hash(row)

    monkeypatch.setattr(labels, "_content_hash", hash_while_a_competitor_moves)
    labels.set_label("greet", "production", "2", db_path=db)
    competitor.join()

    assert _rows(
        db,
        "SELECT previous_version, target_version FROM asset_label_history ORDER BY rowid",
    ) == [(None, "1"), ("1", "2"), ("2", "3")]


def test_an_interrupted_register_leaves_no_asset_and_no_dependency_edges(db: Path) -> None:
    spec = PromptSpec(
        novafabric_spec_version="0.1.0",
        name="child",
        version="1.0.0",
        dependencies=["dep-a@1.0.0", "dep-b@1.0.0"],
    )
    with LineageStore(db) as lineage:
        lineage._conn.execute(
            "CREATE TRIGGER fail_second_edge BEFORE INSERT ON lineage_edges "
            "WHEN NEW.payload LIKE '%dep-b@%' "
            "BEGIN SELECT RAISE(ABORT, 'interrupted'); END"
        )
        lineage._conn.commit()

    with pytest.raises(sqlite3.DatabaseError, match="interrupted"):
        service.register_asset(spec, db.parent / "child.yaml", db_path=db)

    for table in ("assets", "asset_status_history", "lineage_edges", "lineage_nodes"):
        assert _rows(db, f"SELECT COUNT(*) FROM {table}") == [(0,)], table

    with LineageStore(db) as lineage:
        lineage._conn.execute("DROP TRIGGER fail_second_edge")
        lineage._conn.commit()
    service.register_asset(spec, db.parent / "child.yaml", db_path=db)
    assert _rows(db, "SELECT COUNT(*) FROM lineage_edges") == [(2,)]
