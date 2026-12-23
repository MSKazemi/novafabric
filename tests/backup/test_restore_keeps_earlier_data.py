"""A forced restore never overwrites what an earlier one kept, and a backup never
copies the audit log in the middle of an append."""

from __future__ import annotations

import fcntl
import os
import tempfile
import threading
from datetime import datetime, timezone
from pathlib import Path

import pytest

from novafabric.audit import AuditEventType, AuditLog
from novafabric.backup import create_backup, restore, restore_backup
from novafabric.registry.store import get_connection, init_schema


class _SameSecond(datetime):
    """Every restore in a test lands in the same wall-clock second."""

    @classmethod
    def now(cls, tz: object = None) -> "_SameSecond":
        return cls(2026, 1, 1, tzinfo=timezone.utc)


def _source_home(tmp_path: Path) -> Path:
    source = tmp_path / "source-home"
    source.mkdir()
    conn = get_connection(source / "registry.db")
    init_schema(conn)
    conn.close()
    (source / "runs" / "run-001").mkdir(parents=True)
    (source / "runs" / "run-001" / "capsule.yaml").write_text("run_id: run-001\n")
    return source


def _backup_set(tmp_path: Path) -> Path:
    source = _source_home(tmp_path)
    return create_backup(tmp_path / "set.tar.gz", home=source).archive_path


def test_two_force_restores_in_one_second_keep_both_copies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    backup_set = _backup_set(tmp_path)
    monkeypatch.setattr(restore, "datetime", _SameSecond)
    target = tmp_path / "target"
    target.mkdir()

    kept: list[Path] = []
    for data in ("first: data\n", "second: data\n", "third: data\n"):
        (target / "runs").mkdir(exist_ok=True)
        (target / "runs" / "marker").write_text(data)
        result = restore_backup(backup_set, home=target, force=True)
        assert result.ok is True
        assert result.moved_aside is not None
        kept.append(Path(result.moved_aside))

    assert len(set(kept)) == 3
    assert [(d / "runs" / "marker").read_text() for d in kept] == [
        "first: data\n",
        "second: data\n",
        "third: data\n",
    ]


def test_an_aside_directory_that_cannot_be_made_moves_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    backup_set = _backup_set(tmp_path)
    target = tmp_path / "target"
    target.mkdir()
    (target / "runs").mkdir()
    (target / "runs" / "marker").write_text("live: data\n")

    def refuse(self: Path, *args: object, **kwargs: object) -> None:
        raise PermissionError(f"read-only: {self}")

    monkeypatch.setattr(Path, "mkdir", refuse)
    with pytest.raises(PermissionError):
        restore_backup(backup_set, home=target, force=True)

    assert (target / "runs" / "marker").read_text() == "live: data\n"


def test_audit_log_copy_waits_for_an_append_in_progress(tmp_path: Path) -> None:
    path = tmp_path / "audit.jsonl"
    log = AuditLog(path)
    log.append(AuditEventType.ERASURE_REQUEST, "operator", "a", {})
    dest = tmp_path / "copy.jsonl"

    fd = os.open(path, os.O_WRONLY | os.O_APPEND)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)  # a writer, half way through its line
        os.write(fd, b'{"half":')
        copier = threading.Thread(target=log.copy_to, args=(dest,))
        copier.start()
        copier.join(0.3)
        assert copier.is_alive(), "copied while a writer held the log"
        os.write(fd, b' "done"}\n')
        fcntl.flock(fd, fcntl.LOCK_UN)
        copier.join(10)
    finally:
        os.close(fd)

    assert not copier.is_alive()
    assert dest.read_bytes() == path.read_bytes()
    assert dest.read_bytes().endswith(b'{"half": "done"}\n')


def test_audit_log_copy_of_a_missing_log_fails_and_writes_nothing(tmp_path: Path) -> None:
    dest = tmp_path / "copy.jsonl"
    with pytest.raises(FileNotFoundError):
        AuditLog(tmp_path / "audit.jsonl").copy_to(dest)
    assert not dest.exists()


def test_backup_takes_the_audit_log_through_its_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    source = _source_home(tmp_path)
    path = Path(tempfile.mkdtemp(dir=tmp_path)) / "audit.jsonl"
    AuditLog(path).append(AuditEventType.ERASURE_REQUEST, "operator", "a", {})
    copied: list[Path] = []
    real = AuditLog.copy_to

    def spy(self: AuditLog, dest: Path) -> None:
        copied.append(dest)
        real(self, dest)

    monkeypatch.setattr(AuditLog, "copy_to", spy)
    create_backup(tmp_path / "set.tar.gz", home=source, audit_log_path=path)

    assert len(copied) == 1
