"""A set never repeats a seal log location that is not a plain file path.

``NOVAFABRIC_SEAL_DB_PATH`` may hold a connection string. Capture strips it, so
one with a leading space is a working Postgres log; other spellings are refused
by capture but may still carry a password.
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

import pytest

from novafabric.backup.create import BackupCreateResult, create_backup
from novafabric.registry.store import get_connection, init_schema

_PASSWORD = "NOTREAL" + "pw0rd"

_VALUES = [
    f" postgresql://u:{_PASSWORD}@h/db",
    f"postgresql://u:{_PASSWORD}@h/db\n",
    f"postgresql+psycopg2://u:{_PASSWORD}@h/db",
    f"postgresql+asyncpg://u:{_PASSWORD}@h/db",
    f"POSTGRESQL://u:{_PASSWORD}@h/db",
    f"postgresql+psycopg2://h/db?password={_PASSWORD}",
    f"host=h user=u password={_PASSWORD}",
    f'"postgresql://u:{_PASSWORD}@h/db"',
    f"u:{_PASSWORD}@h/db",
]


def _create(tmp_path: Path, *, home_log: bool) -> BackupCreateResult:
    home = tmp_path / "home"
    home.mkdir()
    registry = get_connection(home / "registry.db")
    init_schema(registry)
    registry.close()
    if home_log:
        conn = sqlite3.connect(home / "novaseal-merkle.db")
        conn.execute("CREATE TABLE t (x)")
        conn.commit()
        conn.close()
    return create_backup(
        tmp_path / "set.tar.gz", home=home, audit_log_path=tmp_path / "no-audit.jsonl"
    )


@pytest.mark.parametrize("home_log", [True, False])
@pytest.mark.parametrize("value", _VALUES)
def test_a_password_in_the_log_location_is_never_repeated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str, home_log: bool
) -> None:
    monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", value)
    result = _create(tmp_path, home_log=home_log)
    assert _PASSWORD not in result.manifest.model_dump_json()
    (row,) = [c for c in result.manifest.coverage if c.component == "seal-merkle"]
    # The row still says the configured log is not in the set.
    assert "NOT in this set" in (row.detail or "") or "not the local set" in (row.detail or "")


@pytest.mark.parametrize("value", [" /elsewhere/seal.db ", "/elsewhere/seal.db"])
def test_a_plain_path_is_still_named(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", value)
    result = _create(tmp_path, home_log=True)
    (row,) = [c for c in result.manifest.coverage if c.component == "seal-merkle"]
    assert "/elsewhere/seal.db, is NOT in this set" in (row.detail or "")
