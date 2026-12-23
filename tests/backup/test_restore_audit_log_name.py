"""The audit log is restored to the configured file, whatever that file is called."""

from __future__ import annotations

from pathlib import Path

from novafabric.audit import AuditEventType, AuditLog
from novafabric.backup.create import create_backup
from novafabric.backup.restore import restore_backup
from novafabric.registry.store import get_connection, init_schema


def _home(path: Path) -> Path:
    path.mkdir(parents=True)
    conn = get_connection(path / "registry.db")
    init_schema(conn)
    conn.close()
    return path


def _log(path: Path, resource: str) -> Path:
    AuditLog(path).append(AuditEventType.API_KEY_ROTATE, "t", resource)
    return path


def _set_with_audit_log(tmp_path: Path) -> Path:
    log = _log(tmp_path / "src-log" / "nova-audit.log", "backed-up")
    return create_backup(
        tmp_path / "set.tar.gz", home=_home(tmp_path / "home"), audit_log_path=log
    ).archive_path


def test_audit_log_is_restored_to_the_configured_file_name(tmp_path: Path) -> None:
    archive = _set_with_audit_log(tmp_path)
    target = tmp_path / "dst-log" / "nova-audit.log"

    result = restore_backup(archive, home=tmp_path / "restored", audit_log_path=target)

    assert result.ok, result.steps
    assert "backed-up" in target.read_text(encoding="utf-8")
    assert not (target.parent / "audit.jsonl").exists()


def test_a_live_log_with_another_name_is_refused_then_moved_aside(tmp_path: Path) -> None:
    archive = _set_with_audit_log(tmp_path)
    live = _log(tmp_path / "live" / "nova-audit.log", "live")

    try:
        restore_backup(archive, home=tmp_path / "restored", audit_log_path=live)
    except Exception as exc:  # noqa: BLE001
        assert "already exists" in str(exc)
    else:
        raise AssertionError("restore wrote beside a live audit log without --force")
    assert "live" in live.read_text(encoding="utf-8")

    result = restore_backup(archive, home=tmp_path / "restored", audit_log_path=live, force=True)

    assert result.moved_aside is not None
    aside = Path(result.moved_aside) / "external" / "audit" / "audit.jsonl"
    assert "live" in aside.read_text(encoding="utf-8")
    assert "backed-up" in live.read_text(encoding="utf-8")
