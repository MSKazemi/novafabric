"""An upload the server's own storage cannot take: 507 when it is full, 503 when read-only.

It answered 500, and a small upload on a full volume left its ``.spool`` file behind,
because the write that fails there is the one ``close()`` makes.
"""

from __future__ import annotations

import errno
import io
import os
import sqlite3
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import starlette.formparsers
import yaml
from fastapi.testclient import TestClient

from novafabric.registry.store import get_connection, init_schema, registry_held_open
from novafabric.serve.app import create_app as create_dashboard
from novafabric.server import api_keys, capsule_store, ingest
from novafabric.server.app import create_app as create_server
from novafabric.server.config import ServerConfig


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path))
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / "capsules"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    (tmp_path / "capsules").mkdir()
    config = ServerConfig(db_path=str(tmp_path / "registry.db"), insecure_no_auth=True)
    return TestClient(create_server(config), raise_server_exceptions=False)


def _upload(client: TestClient, run_id: str = "run-1", size: int = 100) -> Any:
    manifest = {
        "schema_version": "0.1.0",
        "novafabric_version": "0.6.12",
        "run_id": run_id,
        "created_at": "2026-04-15T10:00:00+00:00",
        "status": "success",
    }
    body = io.BytesIO()
    with zipfile.ZipFile(body, "w") as zf:
        zf.writestr("capsule.yaml", yaml.safe_dump(manifest))
        zf.writestr("outputs/a.bin", os.urandom(size))
    return client.post("/v0/capsules", files={"capsule": ("c.zip", body.getvalue())})


class _FailingFile:
    """A real file whose *method* fails, as on a volume with no room."""

    def __init__(self, inner: Any, method: str, number: int) -> None:
        self._inner, self._method, self._number = inner, method, number
        self.name = inner.name

    def write(self, data: bytes) -> int:
        if self._method == "write":
            raise OSError(self._number, os.strerror(self._number), self.name)
        return int(self._inner.write(data))

    def __enter__(self) -> _FailingFile:
        return self

    def __exit__(self, *_exc: object) -> None:
        self._inner.close()
        if self._method == "close":
            raise OSError(self._number, os.strerror(self._number))


def _break(monkeypatch: pytest.MonkeyPatch, step: str, number: int) -> None:
    def fail(*_a: Any, **_k: Any) -> Any:
        raise OSError(number, os.strerror(number), "/srv/secret-path")

    if step in ("write", "close"):
        real = ingest.tempfile.NamedTemporaryFile
        monkeypatch.setattr(
            ingest.tempfile,
            "NamedTemporaryFile",
            lambda *a, **k: _FailingFile(real(*a, **k), step, number),
        )
    elif step == "create":
        monkeypatch.setattr(ingest.tempfile, "NamedTemporaryFile", fail)
    elif step == "extract":
        monkeypatch.setattr(ingest, "_create_member_file", fail)
    else:
        monkeypatch.setattr(capsule_store, "fsync_tree", fail)


@pytest.mark.parametrize("step", ["create", "write", "close", "extract", "sync"])
@pytest.mark.parametrize(
    ("number", "status", "code"),
    [
        (errno.ENOSPC, 507, "storage_full"),
        (errno.EDQUOT, 507, "storage_full"),
        (errno.EROFS, 503, "storage_not_writable"),
        (errno.EACCES, 503, "storage_not_writable"),
    ],
)
def test_a_store_that_takes_no_data_is_named_and_nothing_is_left(
    client: TestClient, tmp_path: Path, step: str, number: int, status: int, code: str
) -> None:
    with pytest.MonkeyPatch.context() as broken:
        _break(broken, step, number)
        answer = _upload(client)
    assert (answer.status_code, answer.json()["error"]["code"]) == (status, code)
    assert answer.headers["retry-after"] == ("60" if status == 507 else "5")
    assert "secret-path" not in answer.text and str(tmp_path) not in answer.text
    store = tmp_path / "capsules"
    assert [p for p in store.rglob("*") if p.name != ingest.SPOOL_DIR_NAME] == []
    assert _upload(client).status_code == 201  # the same upload, once there is room


def test_another_disk_error_stays_a_500(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _break(monkeypatch, "extract", errno.EIO)
    assert _upload(client).status_code == 500
    assert list((tmp_path / "capsules" / ingest.SPOOL_DIR_NAME).iterdir()) == []


def test_a_full_temporary_directory_does_not_blame_the_client(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The framework keeps a large body there first, and called the failure a bad body."""

    class Full(starlette.formparsers.SpooledTemporaryFile):  # type: ignore[type-arg]
        def rollover(self) -> None:
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    monkeypatch.setattr(starlette.formparsers, "SpooledTemporaryFile", Full)
    answer = _upload(client, size=2 << 20)
    assert (answer.status_code, answer.json()["error"]["code"]) == (507, "storage_full")


def test_a_body_that_is_really_bad_is_still_a_400(client: TestClient) -> None:
    kind = {"content-type": "multipart/form-data; boundary=q"}
    answer = client.post("/v0/capsules", content=b"x", headers=kind)
    assert answer.status_code == 400
    assert "error" not in answer.json()  # the framework's own answer, unchanged


def test_a_key_works_when_its_last_use_cannot_be_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "registry.db"
    log = tmp_path / "audit.jsonl"
    key, record = api_keys.create_key(
        "ci", ["reader"], actor="test", db_path=db, audit_log_path=log
    )
    real = api_keys._get_conn

    def read_only(*args: Any, **kwargs: Any) -> sqlite3.Connection:
        conn = real(*args, **kwargs)
        conn.execute("PRAGMA query_only = ON")
        return conn

    with monkeypatch.context() as broken:
        broken.setattr(api_keys, "_get_conn", read_only)
        found = api_keys.verify_key(key, db_path=db)
        assert found is not None and found.roles == ["reader"]
        assert api_keys.verify_key(key + "x", db_path=db) is None
    last_used = {k["key_id"]: k["last_used_at"] for k in api_keys.list_keys(db_path=db)}
    assert last_used[record["key_id"]] is None
    assert api_keys.verify_key(key, db_path=db) is not None
    last_used = {k["key_id"]: k["last_used_at"] for k in api_keys.list_keys(db_path=db)}
    assert last_used[record["key_id"]] is not None


def _registry(path: Path) -> Path:
    conn = get_connection(path)
    init_schema(conn)
    conn.commit()
    conn.close()
    return path


def _dashboard(root: Path) -> Any:
    db = _registry(root / "registry.db")
    return create_dashboard(token="t" * 43, capsule_dir=root / "capsules", db_path=db)


def _server(root: Path) -> Any:
    return create_server(ServerConfig(db_path=str(root / "registry.db"), insecure_no_auth=True))


@pytest.mark.parametrize("app", [_server, _dashboard], ids=["server", "dashboard"])
def test_a_running_server_keeps_the_shared_memory_file(
    client: TestClient, tmp_path: Path, app: Callable[[Path], Any]
) -> None:
    """Without ``-shm`` a full volume lets nobody open the registry, not even to read."""
    side_file = tmp_path / "registry.db-shm"
    with TestClient(app(tmp_path)):
        get_connection(tmp_path / "registry.db").close()
        assert side_file.exists()
    assert not side_file.exists()


def test_holding_the_registry_blocks_no_writer(tmp_path: Path) -> None:
    db = _registry(tmp_path / "registry.db")
    with registry_held_open(db):
        conn = get_connection(db)
        conn.execute("CREATE TABLE t (x)")
        conn.commit()
        assert conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0
        conn.close()


def test_an_absent_or_unusable_registry_stops_nothing(tmp_path: Path) -> None:
    with registry_held_open(tmp_path / "absent.db"):
        assert list(tmp_path.iterdir()) == []
    with registry_held_open(tmp_path):  # a directory
        pass
