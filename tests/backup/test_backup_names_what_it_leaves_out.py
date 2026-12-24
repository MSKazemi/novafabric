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
        "promote/r1/approval/p1.json",
    ):
        _file(home / rel)

    [row] = _rows(_create(tmp_path, home), STORES)

    assert row.status == "excluded"
    for name in ("sessions", "evidence", "dashboards", "replays", "legal_hold", "jobs.db", "promote"):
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


_META = "metadata-postgres"
_PW = "not-a-" + "real-pw"


def _metadata_in_postgres(monkeypatch: pytest.MonkeyPatch, dsn: str) -> None:
    monkeypatch.setenv("NOVAFABRIC_METADATA_BACKEND", "postgres")
    monkeypatch.setenv("NOVAFABRIC_METADATA_DSN", dsn)


def test_a_metadata_store_in_postgres_is_named_in_a_local_set(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _metadata_in_postgres(monkeypatch, f"postgresql://nova:{_PW}@metadb/runs")

    result = _create(tmp_path, _home(tmp_path / "home"))

    [row] = _rows(result, _META)
    assert row.status == "skipped"
    assert "metadb/runs" in (row.detail or "") and "NOT in this set" in (row.detail or "")
    assert _PW not in result.manifest.model_dump_json()


def test_a_pg_set_names_a_metadata_store_in_another_database_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.backup import create

    def _dump(dsn: str, dump_path: Path) -> tuple[None, None]:
        dump_path.write_bytes(b"PGDMP")
        return None, None

    monkeypatch.setattr(create, "_dump_with_consistent_counts", _dump)
    dumped = f"postgresql://nova:{_PW}@db/registry"
    home = _home(tmp_path / "home")

    _metadata_in_postgres(monkeypatch, f"postgresql://nova:{_PW}@db/runs")
    [row] = _rows(_create(tmp_path, home, profile="pg", dsn=dumped), _META)
    assert "db/runs" in (row.detail or "") and "db/registry" in (row.detail or "")

    _metadata_in_postgres(monkeypatch, dumped)
    (tmp_path / "set.tar.gz").unlink()
    assert _rows(_create(tmp_path, home, profile="pg", dsn=dumped), _META) == []


def test_no_row_when_the_metadata_store_is_the_local_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_METADATA_DSN", "postgresql://db/unused")

    assert _rows(_create(tmp_path, _home(tmp_path / "home")), _META) == []


def test_a_seal_log_in_postgres_is_not_said_to_be_covered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", "postgresql://db/seals")

    [row] = _rows(_create(tmp_path, _home(tmp_path / "home")), "seal-merkle")

    assert row.status == "skipped"
    assert "NOT in this set unless the pg profile dumped that same database" in (row.detail or "")


OUTSIDE = "stores-outside-home-not-backed-up"


@pytest.mark.parametrize(
    ("variable", "rel"),
    [
        ("NOVAFABRIC_EVIDENCE_DIR", "run.zip"),
        ("NOVAFABRIC_SESSION_DIR", "s1/session.json"),
        ("NOVAFABRIC_INCIDENTS_DB_PATH", None),
        ("NOVAFABRIC_DB_PATH", None),
    ],
)
def test_a_store_moved_out_of_the_home_is_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, variable: str, rel: str | None
) -> None:
    home = _home(tmp_path / "home")
    moved = tmp_path / "moved"
    monkeypatch.setenv(variable, str(moved))
    assert _rows(_create(tmp_path, home), OUTSIDE) == []  # nothing there yet
    (tmp_path / "set.tar.gz").unlink()
    _file(moved / rel if rel else moved)

    [row] = _rows(_create(tmp_path, home), OUTSIDE)

    assert row.status == "excluded"
    assert str(moved) in (row.detail or "") and variable in (row.detail or "")


def test_a_variable_that_names_the_home_s_own_place_gives_no_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _home(tmp_path / "home")
    monkeypatch.setenv("NOVAFABRIC_DB_PATH", str(home / "registry.db"))
    monkeypatch.setenv("NOVAFABRIC_JOBS_DB", f"postgresql://nova:{_PW}@db/jobs")

    result = _create(tmp_path, home)

    assert _rows(result, OUTSIDE) == []
    assert _PW not in result.manifest.model_dump_json()


def test_signed_promotion_bundles_beside_the_default_home_are_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.delenv("NOVAFABRIC_HOME", raising=False)
    data = tmp_path / "xdg"
    monkeypatch.setenv("XDG_DATA_HOME", str(data))
    home = _home(tmp_path / ".novafabric")
    _file(data / "novafabric" / "promote" / "r1" / "approval" / "p1.json")

    [row] = _rows(_create(tmp_path, home), OUTSIDE)
    assert str(data / "novafabric" / "promote") in (row.detail or "")

    # The bundles belong to the default home: a set of another home does not name them.
    (tmp_path / "set.tar.gz").unlink()
    assert _rows(_create(tmp_path, _home(tmp_path / "other")), OUTSIDE) == []
