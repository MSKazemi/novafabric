"""A damaged backup archive is a clean verification error, never a traceback.

``verify_backup`` and ``read_manifest`` wrapped only ``tarfile.TarError``. A
truncated ``.tar.gz`` raises ``EOFError`` from inside tarfile, and ``json.loads``
on manifest bytes that are not UTF-8 raises ``UnicodeDecodeError`` (not
``JSONDecodeError``), so ``nova backup verify`` and ``nova restore`` ended with a
Python traceback instead of their exit-1 error and backup-failed alert.
"""

from __future__ import annotations

import io
import json
import os
import sqlite3
import tarfile
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.backup.create import MANIFEST_NAME, create_backup
from novafabric.backup.restore import RestoreError, restore_backup
from novafabric.backup.verify import BackupVerifyError, read_manifest, verify_backup
from novafabric.cli.main import app

runner = CliRunner()


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit" / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.delenv("NOVAFABRIC_SEAL_DB_PATH", raising=False)


@pytest.fixture()
def good_set(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    (home / "capsules" / "run-1").mkdir(parents=True)
    # Incompressible, so a cut lands inside the deflate stream.
    (home / "capsules" / "run-1" / "blob.bin").write_bytes(os.urandom(256 * 1024))
    conn = sqlite3.connect(home / "registry.db")
    conn.executescript("CREATE TABLE schema_version (version INTEGER PRIMARY KEY);")
    conn.close()
    return create_backup(
        tmp_path / "set.tar.gz", home=home, audit_log_path=tmp_path / "none.jsonl"
    ).archive_path


def _truncate(path: Path) -> Path:
    cut = path.with_name("cut.tar.gz")
    data = path.read_bytes()
    cut.write_bytes(data[: len(data) // 2])
    return cut


def _set_with_manifest(tmp_path: Path, raw: bytes) -> Path:
    archive = tmp_path / "crafted.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        info = tarfile.TarInfo(MANIFEST_NAME)
        info.size = len(raw)
        tar.addfile(info, io.BytesIO(raw))
    return archive


def test_the_untruncated_set_verifies(good_set: Path) -> None:
    assert verify_backup(good_set).ok is True


def test_a_truncated_set_is_a_verify_error(good_set: Path) -> None:
    cut = _truncate(good_set)

    with pytest.raises(BackupVerifyError, match="Cannot read backup archive"):
        verify_backup(cut)


def test_a_non_utf8_manifest_is_a_verify_error(tmp_path: Path) -> None:
    archive = _set_with_manifest(tmp_path, b'{"set_id": "caf\xe9"}')

    with pytest.raises(BackupVerifyError, match="UnicodeDecodeError"):
        verify_backup(archive)
    with pytest.raises(BackupVerifyError):
        read_manifest(archive)


def test_a_deeply_nested_manifest_is_a_verify_error(tmp_path: Path) -> None:
    archive = _set_with_manifest(tmp_path, b"[" * 200_000 + b"]" * 200_000)

    with pytest.raises(BackupVerifyError):
        verify_backup(archive)


def test_restore_of_a_truncated_set_is_refused_before_the_home_is_touched(
    good_set: Path, tmp_path: Path
) -> None:
    cut = _truncate(good_set)
    target = tmp_path / "restored"

    with pytest.raises(RestoreError, match="cannot be read"):
        restore_backup(cut, home=target, audit_log_path=tmp_path / "audit" / "audit.jsonl")

    assert not target.exists()


def test_cli_verify_of_a_truncated_set_exits_1_with_the_alert(
    good_set: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    alerts: list[dict[str, Any]] = []
    monkeypatch.setattr(
        "novafabric.events.sources.emit_backup_failed_alert",
        lambda **kwargs: alerts.append(kwargs),
    )
    cut = _truncate(good_set)

    result = runner.invoke(app, ["backup", "verify", str(cut)])

    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit)
    assert "Traceback" not in result.output
    assert len(alerts) == 1


def test_a_manifest_json_error_still_names_the_manifest(tmp_path: Path) -> None:
    archive = _set_with_manifest(tmp_path, json.dumps({"set_id": 1}).encode()[:-1])

    with pytest.raises(BackupVerifyError, match=MANIFEST_NAME):
        verify_backup(archive)
