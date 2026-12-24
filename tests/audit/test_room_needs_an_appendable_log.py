"""A change is refused when the audit log cannot take its entry, not only when it is full.

There was space beside a log that is a directory or a read-only file, so the check before
the change passed, the capsule was changed or deleted, and only then the entry failed.
"""

from __future__ import annotations

import errno
import os
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

from novafabric.audit import AuditEventType, AuditLog, audit_room
from novafabric.audit._rewrite import RewriteNotRecordableError, recorded_rewrite
from novafabric.server.capsule_delete import DeleteFailedError, execute_delete

needs_permissions = pytest.mark.skipif(
    not hasattr(os, "geteuid") or os.geteuid() == 0, reason="root may write a read-only file"
)


def _directory(log: Path) -> None:
    log.mkdir()


def _read_only(log: Path) -> None:
    log.write_text("")
    log.chmod(0o400)


def _write_only(log: Path) -> None:
    """An append also reads the last entry, to chain to it."""
    log.write_text("")
    log.chmod(0o200)


def _link_to_a_read_only_file(log: Path) -> None:
    target = log.with_name("target.jsonl")
    _read_only(target)
    log.symlink_to(target)


def _pipe(log: Path) -> None:
    os.mkfifo(log)


UNUSABLE = [
    pytest.param(_directory, errno.EISDIR, id="directory"),
    pytest.param(_read_only, errno.EACCES, id="read-only", marks=needs_permissions),
    pytest.param(_write_only, errno.EACCES, id="write-only", marks=needs_permissions),
    pytest.param(
        _link_to_a_read_only_file, errno.EACCES, id="link-to-read-only", marks=needs_permissions
    ),
    pytest.param(
        _pipe, errno.EINVAL, id="pipe",
        marks=pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no named pipes"),
    ),
]  # fmt: skip


@pytest.fixture
def log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The configured log, not made yet, in a folder that takes new files."""
    path = tmp_path / "log" / "audit.jsonl"
    path.parent.mkdir()
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(path))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    return path


@pytest.fixture
def capsule(tmp_path: Path) -> Path:
    path = tmp_path / "home" / "capsules" / "run-1"
    path.mkdir(parents=True)
    (path / "capsule.yaml").write_text(yaml.safe_dump({"run_id": "run-1"}))
    return path


@pytest.mark.parametrize(("make", "number"), UNUSABLE)
def test_an_unusable_log_is_found_before_the_change(
    log: Path, make: Callable[[Path], None], number: int
) -> None:
    make(log)
    before = sorted(log.parent.iterdir())
    with pytest.raises(OSError, match="audit.jsonl") as caught, audit_room(log):
        pytest.fail("the block ran")
    assert caught.value.errno == number
    assert sorted(log.parent.iterdir()) == before
    with pytest.raises(OSError):  # the refusal is right: no entry can be written
        AuditLog(log).append(event_type=AuditEventType.PROMOTE, actor="t", resource_id="r")


@pytest.mark.parametrize(("make", "number"), UNUSABLE)
def test_a_rewrite_is_not_started(
    log: Path, capsule: Path, make: Callable[[Path], None], number: int
) -> None:
    make(log)
    with (
        pytest.raises(RewriteNotRecordableError, match="cannot take the entry"),
        recorded_rewrite(capsule, command="c", actor="t"),
    ):
        pytest.fail("the block ran")


@pytest.mark.parametrize(("make", "number"), UNUSABLE)
def test_a_delete_leaves_the_capsule_whole(
    log: Path, capsule: Path, make: Callable[[Path], None], number: int
) -> None:
    make(log)
    with pytest.raises(DeleteFailedError, match="was not deleted"):
        execute_delete(capsule.parent, capsule.name, None, audit_path=log)
    assert (capsule / "capsule.yaml").is_file()


def test_a_usable_log_is_not_changed_by_the_check(log: Path) -> None:
    with audit_room(log):
        assert not log.exists()  # a log that is not there yet is made by its first entry
    AuditLog(log).append(event_type=AuditEventType.PROMOTE, actor="t", resource_id="r")
    before = log.read_bytes()
    with audit_room(log):
        pass
    assert log.read_bytes() == before
    AuditLog(log).append(event_type=AuditEventType.PROMOTE, actor="t", resource_id="r")
    assert AuditLog(log).verify() == []
