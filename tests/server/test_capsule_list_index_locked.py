"""``GET /v0/capsules`` while its index cannot be written.

The list first brings its SQLite index up to date with the store. When another worker held
the write lock past the busy timeout, the request failed with a 500, although the capsules
were all there to be read. It must answer, and with every stored capsule: a page from the
index as it was would leave out the newest ones and count them out of ``total``.
"""

from __future__ import annotations

import shutil
import sqlite3
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

import yaml  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from novafabric._sqlite_util import connect_sqlite  # noqa: E402
from novafabric.query import content_index  # noqa: E402
from novafabric.registry.runs_cache import query_runs  # noqa: E402
from novafabric.server import capsule_index  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.capsule_store import FilesystemCapsuleStore  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402
from novafabric.server.s3_capsule_store import S3CapsuleStore  # noqa: E402
from novafabric.storage.nova_object_store import NovaObjectStore  # noqa: E402

from ._fake_s3 import FakeS3  # noqa: E402


@pytest.fixture(autouse=True)
def _short_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        capsule_index, "connect_sqlite", partial(connect_sqlite, busy_timeout_ms=50)
    )
    monkeypatch.setattr(capsule_index, "_COPY_WAIT_MS", 50, raising=False)


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "capsules"
    path.mkdir()
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(path))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    return path


def _capsule(root: Path, run_id: str, minute: int, status: str = "success") -> None:
    (root / run_id).mkdir()
    (root / run_id / "capsule.yaml").write_text(yaml.safe_dump({
        "run_id": run_id, "status": status, "exit_code": 0, "command": ["true"],
        "created_at": f"2026-04-15T10:{minute:02}:00+00:00",
    }))


@contextmanager
def _locked(db: Path, mode: str = "IMMEDIATE") -> Iterator[None]:
    """Another connection holds the write lock (``EXCLUSIVE``: nobody can read either)."""
    other = sqlite3.connect(db, isolation_level=None)
    other.execute(f"BEGIN {mode}")
    try:
        yield
    finally:
        other.execute("ROLLBACK")
        other.close()


def _ids(body: dict[str, Any]) -> list[str]:
    return [item["run_id"] for item in body["items"]]


def test_the_list_answers_in_full_while_another_connection_holds_the_write_lock(
    tmp_path: Path, root: Path, caplog: pytest.LogCaptureFixture
) -> None:
    db = tmp_path / "registry.db"
    _capsule(root, "old", 1)
    _capsule(root, "gone", 2)
    app = create_app(ServerConfig(db_path=str(db), insecure_no_auth=True))
    with TestClient(app, raise_server_exceptions=False) as client:
        assert _ids(client.get("/v0/capsules").json()) == ["gone", "old"]
        _capsule(root, "new", 3, status="failure")
        shutil.rmtree(root / "gone")

        with _locked(db):
            answer = client.get("/v0/capsules")
            first = client.get("/v0/capsules?limit=1").json()
            second = client.get(f"/v0/capsules?limit=1&cursor={first['next_cursor']}").json()

        assert answer.status_code == 200, answer.text
        body = answer.json()
        assert _ids(body) == ["new", "old"]
        assert [item["status"] for item in body["items"]] == ["failure", "success"]
        assert (body["total"], body["next_cursor"]) == (2, None)
        assert (_ids(first), first["total"], _ids(second)) == (["new"], 2, ["old"])
        assert second["next_cursor"] is None
        assert "capsule_list_index_not_written" in caplog.text

        # The index was left as it was, and the next list brings it up to date.
        with sqlite3.connect(db) as conn:
            assert {r[0] for r in conn.execute("SELECT run_id FROM runs_cache")} == {"old", "gone"}
        assert _ids(client.get("/v0/capsules").json()) == ["new", "old"]
        with sqlite3.connect(db) as conn:
            assert {r[0] for r in conn.execute("SELECT run_id FROM runs_cache")} == {"old", "new"}


@pytest.mark.parametrize("backend", ["sqlite", "postgres"])
def test_sixteen_clients_get_the_whole_list_while_the_index_is_locked(
    tmp_path: Path, root: Path, backend: str, caplog: pytest.LogCaptureFixture
) -> None:
    """The list reads the SQLite index with either backend. Nothing listens at the DSN."""
    db = tmp_path / "registry.db"
    _capsule(root, "old", 1)
    config = ServerConfig(
        db_path=str(db),
        insecure_no_auth=True,
        backend=backend,
        postgres_dsn="postgresql://127.0.0.1:1/none" if backend == "postgres" else None,
    )
    gate = threading.Barrier(16)

    with TestClient(create_app(config), raise_server_exceptions=False) as client:

        def listed(_: int) -> tuple[int, Any]:
            gate.wait(timeout=30)
            answer = client.get("/v0/capsules")
            if answer.status_code != 200:
                return answer.status_code, answer.text
            return 200, (_ids(answer.json()), answer.json()["total"])

        assert _ids(client.get("/v0/capsules").json()) == ["old"]
        _capsule(root, "new", 2)  # the list now has a row to write
        with _locked(db), ThreadPoolExecutor(max_workers=16) as clients:
            answers = list(clients.map(listed, range(16)))

    assert answers == [(200, (["new", "old"], 2))] * 16
    assert "capsule_list_index_not_written" in caplog.text


@pytest.mark.parametrize("indexed", [True, False], ids=["index-there", "no-table-yet"])
def test_an_index_that_cannot_be_read_either_is_rebuilt_from_the_store(
    tmp_path: Path, root: Path, indexed: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "registry.db"
    store = FilesystemCapsuleStore(root)
    for minute, run_id in enumerate(("a", "b", "c")):
        _capsule(root, run_id, minute)
    if indexed:
        capsule_index.read_synced(store, db, query_runs)
    monkeypatch.setattr(
        content_index, "index_capsule",
        lambda *_: pytest.fail("text was extracted for an index that is thrown away"),
    )

    with _locked(db, "EXCLUSIVE"):
        rows, total = capsule_index.read_synced(store, db, query_runs)

    assert ([r["run_id"] for r in rows], total) == (["c", "b", "a"], 3)


def test_an_error_that_is_not_about_the_index_file_is_not_hidden(
    tmp_path: Path, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = FilesystemCapsuleStore(root)

    def broken(_conn: sqlite3.Connection) -> None:
        raise PermissionError("the capsule store cannot be read")

    monkeypatch.setattr(store, "sync_index", broken)

    with pytest.raises(PermissionError):
        capsule_index.read_synced(store, tmp_path / "registry.db", query_runs)


def test_a_locked_index_never_makes_an_object_store_capsule_unreadable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeS3()
    monkeypatch.setattr(NovaObjectStore, "_get_client", lambda _self: fake)
    store = S3CapsuleStore(
        NovaObjectStore(bucket="evidence"), prefix="nova", staging_dir=tmp_path / "staging"
    )
    monkeypatch.setattr(store, "_commits", lambda: {"run-1": "stamp"})
    monkeypatch.setattr(store, "_sizes", lambda _prefix: {})
    manifest = {"run_id": "run-1", "status": "success", "created_at": "2026-04-15T10:00:00Z"}
    db = tmp_path / "registry.db"
    store.open_index(db).close()
    (index,) = tmp_path.glob("registry.capsules-*.db")
    lock = sqlite3.connect(index, isolation_level=None)
    reads = 0

    def listed(_run_id: str) -> tuple[dict[str, Any], list[tuple[str, int]]]:
        nonlocal reads
        reads += 1
        if reads == 1:  # another worker takes the lock while this one reads the bucket
            lock.execute("BEGIN IMMEDIATE")
        return manifest, []

    monkeypatch.setattr(store, "_listed", listed)
    real = capsule_index.summary_row

    def let_go_after_the_first_try(*args: Any) -> dict[str, Any]:
        if lock.in_transaction and args[1].get("status") == "unreadable":
            lock.execute("ROLLBACK")
        return real(*args)

    monkeypatch.setattr(capsule_index, "summary_row", let_go_after_the_first_try)
    try:
        rows, total = capsule_index.read_synced(store, db, query_runs)
    finally:
        lock.close()

    assert ([(r["run_id"], r["status"]) for r in rows], total) == ([("run-1", "success")], 1)
