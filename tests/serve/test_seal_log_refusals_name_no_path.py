"""``GET /api/seal/log/verify`` refuses without naming where the server keeps its log.

The location is the server's own file (or database): it goes to the server log, never
into a response body.
"""

from __future__ import annotations

import logging
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from novafabric.serve.app import create_app

TOKEN = "seal-log-refusal-token"
AUTH = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    for name in ("NOVAFABRIC_SEAL_CONFIG", "NOVAFABRIC_SEAL_DB_PATH", "NOVAFABRIC_CAPSULE_DIR"):
        monkeypatch.delenv(name, raising=False)
    runs = tmp_path / "runs"
    runs.mkdir()
    return TestClient(
        create_app(token=TOKEN, capsule_dir=runs, db_path=tmp_path / "r.db"),
        raise_server_exceptions=False,
    )


def test_a_missing_log_is_404_without_its_location(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    absent = tmp_path / "private-state" / "merkle.db"
    monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", str(absent))

    with caplog.at_level(logging.INFO):
        res = client.get("/api/seal/log/verify", headers=AUTH)

    assert res.status_code == 404, res.text
    assert "no novaseal merkle log" in res.json()["detail"].lower()
    assert str(tmp_path) not in res.text
    assert "private-state" not in res.text


def test_a_file_that_is_not_a_log_is_422_without_its_location(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    not_a_log = tmp_path / "private-state" / "merkle.db"
    not_a_log.parent.mkdir()
    not_a_log.write_bytes(b"this is not a sqlite database at all")
    monkeypatch.setenv("NOVAFABRIC_SEAL_DB_PATH", str(not_a_log))

    res = client.get("/api/seal/log/verify", headers=AUTH)

    assert res.status_code == 422, res.text
    assert str(tmp_path) not in res.text
    assert "private-state" not in res.text
