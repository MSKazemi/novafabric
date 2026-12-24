"""Restore judges only its own databases, and says when one copy replaced another."""

from __future__ import annotations

from pathlib import Path

from novafabric.backup.create import create_backup
from novafabric.backup.models import BackupMember, RestoreResult
from novafabric.backup.restore import _verify_state_dbs, restore_backup
from novafabric.registry.store import get_connection, init_schema


def _home(path: Path) -> Path:
    path.mkdir(parents=True)
    conn = get_connection(path / "registry.db")
    init_schema(conn)
    conn.close()
    return path


def _file(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _round_trip(tmp_path: Path, home: Path, **kw: object) -> RestoreResult:
    log = tmp_path / "no-audit.jsonl"
    archive = create_backup(
        tmp_path / "set.tar.gz", home=home, audit_log_path=log, **kw  # type: ignore[arg-type]
    ).archive_path
    return restore_backup(archive, home=tmp_path / "restored", audit_log_path=log)


def _detail(result: RestoreResult, name: str) -> str:
    [step] = [s for s in result.steps if s.name == name]
    return step.detail


def test_a_capsule_file_called_db_does_not_fail_the_restore(tmp_path: Path) -> None:
    home = _home(tmp_path / "home")
    _file(home / "capsules" / "01A" / "capsule.yaml", "run_id: 01A\n")
    _file(home / "capsules" / "01A" / "outputs" / "cache.db", "not a database")

    result = _round_trip(tmp_path, home)

    assert result.ok, result.steps
    restored = tmp_path / "restored" / "capsules" / "01A" / "outputs" / "cache.db"
    assert restored.read_text(encoding="utf-8") == "not a database"


def test_a_damaged_state_database_still_fails_the_step(tmp_path: Path) -> None:
    _file(tmp_path / "incidents.db", "not a database")
    member = BackupMember(
        path="incidents.db", sha256="0" * 64, size_bytes=14, kind="state_db"
    )

    result = _verify_state_dbs(tmp_path, [member])

    assert result.ok is False
    assert "incidents.db" in result.detail


def test_two_copies_of_one_capsule_file_are_reported(tmp_path: Path) -> None:
    home = _home(tmp_path / "home")
    external = tmp_path / "store"
    _file(home / "capsules" / "01A" / "capsule.yaml", "old")
    _file(external / "01A" / "capsule.yaml", "new")

    result = _round_trip(tmp_path, home, capsule_dir=external)

    detail = _detail(result, "extract")
    assert "different content" in detail
    assert "01A/capsule.yaml" in detail


def test_identical_copies_are_not_reported(tmp_path: Path) -> None:
    home = _home(tmp_path / "home")
    external = tmp_path / "store"
    _file(home / "capsules" / "01A" / "capsule.yaml", "same")
    _file(external / "01A" / "capsule.yaml", "same")

    result = _round_trip(tmp_path, home, capsule_dir=external)

    assert "different content" not in _detail(result, "extract")
