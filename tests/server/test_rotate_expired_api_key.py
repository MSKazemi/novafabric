"""An expired API key cannot be rotated: its successor would never verify."""

from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.server import api_keys
from novafabric.server import config as server_config


@pytest.fixture(autouse=True)
def _own_default_config(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server_config, "_DEFAULT_CONFIG_PATH", tmp_path / "server.yaml")
    monkeypatch.delenv("NOVAFABRIC_SERVER_DB_PATH", raising=False)


def _key(db: Path, expires_in: timedelta | None) -> str:
    _, record = api_keys.create_key("alice", ["reader"], actor="t", db_path=db)
    key_id = str(record["key_id"])
    if expires_in is not None:  # create_key counts in whole days, so set the end directly
        ends = (datetime.now(timezone.utc) + expires_in).isoformat()
        with sqlite3.connect(db) as conn:
            conn.execute("UPDATE api_keys SET expires_at = ? WHERE key_id = ?", (ends, key_id))
    return key_id


def test_an_expired_key_is_refused_and_nothing_is_written(tmp_path: Path) -> None:
    db = tmp_path / "keys.db"
    key_id = _key(db, timedelta(seconds=-1))
    with pytest.raises(api_keys.ExpiredKeyError, match="Create a new key"):
        api_keys.rotate_key(key_id, actor="t", db_path=db)
    (row,) = api_keys.list_keys(db_path=db)
    assert row["rotated_to"] is None


def test_the_command_exits_1_and_prints_no_key(tmp_path: Path) -> None:
    db = tmp_path / "keys.db"
    key_id = _key(db, timedelta(seconds=-1))
    result = CliRunner().invoke(
        app, ["server", "api-key", "rotate", key_id, "--db-path", str(db)]
    )
    assert result.exit_code == 1, result.output
    assert "expired" in result.output
    assert "nvfk_" not in result.output


@pytest.mark.parametrize(
    ("expires_in", "said"),
    [
        (None, "Both keys stay valid"),
        (timedelta(days=30), "Both keys stay valid"),
        (timedelta(hours=1), "before the overlap window"),
    ],
)
def test_a_live_key_rotates_and_the_message_matches_its_end(
    tmp_path: Path, expires_in: timedelta | None, said: str
) -> None:
    db = tmp_path / "keys.db"
    key_id = _key(db, expires_in)
    result = CliRunner().invoke(
        app, ["server", "api-key", "rotate", key_id, "--db-path", str(db)]
    )
    assert result.exit_code == 0, result.output
    assert said in result.output
    successor = result.stdout.strip().splitlines()[-1]
    assert api_keys.verify_key(successor, db_path=db) is not None
