"""A set says which data it does not hold, instead of staying quiet about it."""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.backup.create import BackupCreateResult, create_backup
from novafabric.backup.models import CoverageEntry
from novafabric.object_capsule_store.backend_router import InMemoryWormAdapter
from novafabric.registry.store import get_connection, init_schema

STORES = "home-stores-not-backed-up"
MISSING = "capsule-store-missing"


def _home(path: Path) -> Path:
    path.mkdir(parents=True)
    conn = get_connection(path / "registry.db")
    init_schema(conn)
    conn.close()
    return path


def _file(path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x", encoding="utf-8")


def _create(tmp_path: Path, home: Path, **kw: object) -> BackupCreateResult:
    return create_backup(
        tmp_path / "set.tar.gz",
        home=home,
        audit_log_path=tmp_path / "no-audit.jsonl",
        **kw,  # type: ignore[arg-type]
    )


def _rows(result: BackupCreateResult, component: str) -> list[CoverageEntry]:
    return [c for c in result.manifest.coverage if c.component == component]


def test_data_stores_that_are_not_archived_are_named(tmp_path: Path) -> None:
    home = _home(tmp_path / "home")
    for rel in (
        "sessions/s1/session.json",
        "evidence/run.zip",
        "dashboards/mine.json",
        "replays/r1/capsule.yaml",
        "legal_hold/r1/capsule.yaml",
        "jobs.db",
    ):
        _file(home / rel)

    [row] = _rows(_create(tmp_path, home), STORES)

    assert row.status == "excluded"
    for name in ("sessions", "evidence", "dashboards", "replays", "legal_hold", "jobs.db"):
        assert name in (row.detail or "")


def test_empty_directories_and_archived_receipts_are_not_named(tmp_path: Path) -> None:
    home = _home(tmp_path / "home")
    (home / "sessions" / "empty").mkdir(parents=True)
    _file(home / "evidence" / "erasure" / "item.receipt.json")

    assert _rows(_create(tmp_path, home), STORES) == []


def test_a_configured_capsule_store_that_is_not_there_is_named(tmp_path: Path) -> None:
    home = _home(tmp_path / "home")
    _file(home / "capsules" / "old" / "capsule.yaml")

    result = _create(tmp_path, home, capsule_dir=tmp_path / "unmounted")

    [row] = _rows(result, MISSING)
    assert row.status == "skipped"
    assert "unmounted" in (row.detail or "")


def test_the_default_capsule_store_not_yet_created_is_not_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _home(tmp_path / "home")
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(home / "capsules"))

    assert _rows(_create(tmp_path, home), MISSING) == []


def test_a_tenant_with_no_chain_is_named(tmp_path: Path) -> None:
    result = _create(
        tmp_path,
        _home(tmp_path / "home"),
        profile="manifest",
        tenants=["typo-tenant"],
        adapter=InMemoryWormAdapter(),
    )

    [row] = _rows(result, "object-store")
    assert "typo-tenant" in (row.detail or "")
