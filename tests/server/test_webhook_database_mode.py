"""The registry database is owner-only once it holds a webhook.

A webhook's signing secret (without a key-encryption key) and the credentials in its URL are
stored as text. SQLite creates the file with the umask, so other users of the host could read
them, while the guide promised mode 0600.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from novafabric.registry.store import get_connection  # noqa: E402
from novafabric.server import webhooks  # noqa: E402
from novafabric.server._protections import exposed_secret_files  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402

pytestmark = pytest.mark.skipif(os.name != "posix", reason="POSIX file modes")

URL = "https://hooks.example.com/services/a"


@pytest.fixture(autouse=True)
def _own_audit_log(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))


@pytest.fixture()
def db(tmp_path: Path) -> Path:
    path = tmp_path / "registry.db"
    get_connection(path).close()
    path.chmod(0o644)
    return path


def _mode(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def _open_files(db: Path) -> list[str]:
    return [f.name for f in db.parent.glob("registry.db*") if _mode(f) & 0o077]


def test_a_new_webhook_makes_the_database_owner_only(db: Path) -> None:
    # A second connection keeps the -wal and -shm files, which hold the new row, in place.
    other = get_connection(db)
    try:
        other.execute("CREATE TABLE t (x)")
        other.commit()
        webhooks.create_webhook(URL, actor="a", db_path=db)
        assert (db.parent / "registry.db-wal").exists()
        assert _open_files(db) == []

        wal = db.parent / "registry.db-wal"
        wal.chmod(0o644)
        (line,) = [x for x in exposed_secret_files(ServerConfig(db_path=str(db))) if "wal" in x]
        assert str(wal) in line
    finally:
        other.close()
    assert _mode(db) == 0o600


def test_a_changed_url_makes_the_database_owner_only(db: Path) -> None:
    _, record = webhooks.create_webhook(URL, actor="a", db_path=db)
    db.chmod(0o644)
    webhooks.update_webhook(record["hook_id"], actor="a", url=URL + "/b", db_path=db)
    assert _mode(db) == 0o600


def test_reading_webhooks_changes_no_mode(db: Path) -> None:
    assert webhooks.list_webhooks(db_path=db) == []
    assert _mode(db) == 0o644


def test_a_mode_that_cannot_be_changed_does_not_stop_the_webhook(
    db: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def refuse(*_a: object, **_k: object) -> None:
        raise PermissionError(1, "not the owner")

    monkeypatch.setattr(webhooks.os, "chmod", refuse)
    webhooks.create_webhook(URL, actor="a", db_path=db)
    assert "open to other users" in caplog.text


def test_the_server_names_an_open_database_that_holds_a_webhook(db: Path) -> None:
    config = ServerConfig(db_path=str(db))
    assert not [line for line in exposed_secret_files(config) if "registry" in line]

    webhooks.create_webhook(URL, actor="a", db_path=db)
    assert not [line for line in exposed_secret_files(config) if "registry" in line]

    db.chmod(0o644)  # as an earlier release left it
    (line,) = [line for line in exposed_secret_files(config) if "registry" in line]
    assert str(db) in line and "chmod 600" in line


def test_the_check_creates_no_database(tmp_path: Path) -> None:
    missing = tmp_path / "none" / "registry.db"
    exposed_secret_files(ServerConfig(db_path=str(missing)))
    assert not missing.parent.exists()
