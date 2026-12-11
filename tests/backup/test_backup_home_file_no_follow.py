"""A home file the backup copies is never read through a symbolic link.

The directory components (capsules, spool, ratchet) are copied through
``_capsule_fs``, which refuses a link. The single-file component
``dashboard-audit.jsonl`` must be held to the same rule.
"""

from __future__ import annotations

import sqlite3
import tarfile
from pathlib import Path

import pytest

from novafabric.backup.create import BackupCreateError, BackupLinkError, create_backup

SECRET = b"-----BEGIN OPENSSH PRIVATE KEY----- not for any backup set\n"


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
    conn.close()
    return home


def _all_bytes(archive: Path) -> bytes:
    with tarfile.open(archive, "r:gz") as tar:
        return b"".join(
            fh.read()
            for member in tar.getmembers()
            if member.isreg() and (fh := tar.extractfile(member)) is not None
        )


def test_a_linked_dashboard_audit_log_is_refused(tmp_path: Path) -> None:
    home = _home(tmp_path)
    secret = tmp_path / "outside" / "id_rsa"
    secret.parent.mkdir()
    secret.write_bytes(SECRET)
    (home / "dashboard-audit.jsonl").symlink_to(secret)
    out = tmp_path / "set.tar.gz"

    with pytest.raises(BackupLinkError):
        create_backup(out, home=home, audit_log_path=tmp_path / "none.jsonl")

    assert not out.exists()


def test_a_dangling_link_is_refused_not_reported_absent(tmp_path: Path) -> None:
    home = _home(tmp_path)
    (home / "dashboard-audit.jsonl").symlink_to(tmp_path / "nowhere")

    with pytest.raises(BackupCreateError):
        create_backup(tmp_path / "set.tar.gz", home=home, audit_log_path=tmp_path / "n")


def test_a_regular_dashboard_audit_log_is_still_backed_up(tmp_path: Path) -> None:
    home = _home(tmp_path)
    (home / "dashboard-audit.jsonl").write_bytes(b'{"action": "x"}\n')

    result = create_backup(tmp_path / "set.tar.gz", home=home, audit_log_path=tmp_path / "n")

    assert any(m.path == "dashboard-audit.jsonl" for m in result.manifest.members)
    assert b'{"action": "x"}' in _all_bytes(result.archive_path)


def test_no_dashboard_audit_log_is_still_absent(tmp_path: Path) -> None:
    home = _home(tmp_path)

    result = create_backup(tmp_path / "set.tar.gz", home=home, audit_log_path=tmp_path / "n")

    row = next(c for c in result.manifest.coverage if c.component == "dashboard-audit")
    assert row.status == "absent"
