"""A store that exists but cannot be backed up fails ``create_backup`` cleanly.

``collect_extended_components`` raises :class:`CoverageError` when a SQLite store
(incidents, metadata, dek, tsa-nonces, the seal Merkle log) cannot be snapshotted,
and ``OSError`` when a copied file (audit log, dashboard-audit log, key) cannot be
read. Both used to escape ``create_backup`` raw: ``nova backup create`` printed a
traceback and never raised the ``ops.backup.failed`` alert its
``BackupCreateError`` handler emits. They are now a ``BackupCreateError``.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.backup.coverage import CoverageError
from novafabric.backup.create import BackupCreateError, create_backup
from novafabric.cli.main import app

runner = CliRunner()


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit" / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.delenv("NOVAFABRIC_SEAL_DB_PATH", raising=False)


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    conn = sqlite3.connect(home / "registry.db")
    conn.executescript("CREATE TABLE schema_version (version INTEGER PRIMARY KEY);")
    conn.commit()
    conn.close()
    return home


def test_an_unsnapshottable_state_db_is_a_create_error(tmp_path: Path) -> None:
    home = _home(tmp_path)
    # Exists, so the coverage table must snapshot it; not a SQLite database.
    (home / "incidents.db").write_bytes(b"this is not a sqlite database\x00" * 256)
    out = tmp_path / "set.tar.gz"

    with pytest.raises(BackupCreateError, match="incidents.db"):
        create_backup(out, home=home, audit_log_path=tmp_path / "none.jsonl")

    assert not out.exists()


def test_a_coverage_error_is_wrapped_with_its_cause(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _home(tmp_path)

    def boom(*_args: Any, **_kwargs: Any) -> None:
        raise CoverageError("SQLite online backup of metadata.db failed: database is locked")

    monkeypatch.setattr("novafabric.backup.create.collect_extended_components", boom)

    with pytest.raises(BackupCreateError, match="database is locked") as info:
        create_backup(tmp_path / "set.tar.gz", home=home)
    assert isinstance(info.value.__cause__, CoverageError)


def test_an_unreadable_component_is_a_create_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _home(tmp_path)

    def denied(*_args: Any, **_kwargs: Any) -> None:
        raise PermissionError(13, "Permission denied", "/var/log/nova/audit.jsonl")

    monkeypatch.setattr("novafabric.backup.create.collect_extended_components", denied)

    with pytest.raises(BackupCreateError, match="Permission denied"):
        create_backup(tmp_path / "set.tar.gz", home=home)


def test_a_healthy_home_still_backs_up(tmp_path: Path) -> None:
    home = _home(tmp_path)
    conn = sqlite3.connect(home / "incidents.db")
    conn.executescript("CREATE TABLE t (x INTEGER);")
    conn.close()

    result = create_backup(tmp_path / "set.tar.gz", home=home, audit_log_path=tmp_path / "n")

    assert result.archive_path.is_file()
    assert any(m.path == "incidents.db" for m in result.manifest.members)


def test_cli_exits_1_and_raises_the_backup_failed_alert(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _home(tmp_path)
    (home / "dek.db").write_bytes(b"\xff" * 4096)
    alerts: list[dict[str, str]] = []
    monkeypatch.setattr(
        "novafabric.events.sources.emit_backup_failed_alert",
        lambda **kwargs: alerts.append(kwargs),
    )
    out = tmp_path / "set.tar.gz"

    result = runner.invoke(app, ["backup", "create", "-o", str(out), "--home", str(home)])

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    assert "Traceback" not in result.output
    assert len(alerts) == 1 and alerts[0]["operation"] == "create"
    assert "dek.db" in alerts[0]["reason"]
    assert not out.exists()


def test_an_unreadable_capsule_store_is_a_create_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home = _home(tmp_path)
    (home / "capsules").mkdir()

    def denied(*_args: Any, **_kwargs: Any) -> None:
        raise PermissionError(13, "Permission denied", str(home / "capsules" / "run"))

    monkeypatch.setattr("novafabric.backup.create.copy_tree_files", denied)

    with pytest.raises(BackupCreateError, match="Cannot read the capsule store"):
        create_backup(tmp_path / "set.tar.gz", home=home)
