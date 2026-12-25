"""Many ``GET /v0/capsules`` at once.

The list first brings its SQLite index up to date with the store. Every request did that
for itself, so requests arriving together read the same capsules and wrote the same rows,
and held each other off the database past the busy timeout. One of them does it now, and
those waiting read what it wrote.
"""

from __future__ import annotations

import collections
import sqlite3
import threading
import time
from collections.abc import Callable
from contextlib import closing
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

CLIENTS = 16


@pytest.fixture(autouse=True)
def _short_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        capsule_index, "connect_sqlite", partial(connect_sqlite, busy_timeout_ms=50)
    )
    monkeypatch.setattr(capsule_index, "_COPY_WAIT_MS", 50)


@pytest.fixture
def root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "capsules"
    path.mkdir()
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(path))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    return path


def _capsule(root: Path, run_id: str) -> None:
    (root / run_id).mkdir()
    (root / run_id / "capsule.yaml").write_text(yaml.safe_dump({
        "run_id": run_id, "status": "success", "exit_code": 0, "command": ["true"],
        "created_at": "2026-04-15T10:00:00+00:00",
    }))


def _at_once(count: int, call: Callable[[], Any]) -> list[Any]:
    """*call* in *count* threads released together; what each returned or raised."""
    gate = threading.Barrier(count)
    answers: list[Any] = []

    def one() -> None:
        gate.wait()
        try:
            answers.append(call())
        except BaseException as exc:  # noqa: BLE001 — the test looks at it
            answers.append(exc)

    threads = [threading.Thread(target=one) for _ in range(count)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)
    assert len(answers) == count
    return answers


def test_sixteen_clients_listing_at_once_read_each_capsule_once(
    tmp_path: Path, root: Path, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    run_ids = {f"r{n:02}" for n in range(40)}
    for run_id in run_ids:
        _capsule(root, run_id)
    indexed: collections.Counter[str] = collections.Counter()
    real = content_index.index_capsule

    def counted(conn: sqlite3.Connection, capsule_dir: Path, run_id: str) -> Any:
        indexed[run_id] += 1
        time.sleep(0.005)  # a reconcile long enough for the requests to overlap
        return real(conn, capsule_dir, run_id)

    monkeypatch.setattr(content_index, "index_capsule", counted)
    app = create_app(ServerConfig(db_path=str(tmp_path / "registry.db"), insecure_no_auth=True))

    with TestClient(app, raise_server_exceptions=False) as client:
        answers = _at_once(CLIENTS, lambda: client.get("/v0/capsules?limit=100"))

    assert [a.status_code for a in answers] == [200] * CLIENTS
    for answer in answers:
        body = answer.json()
        assert ({i["run_id"] for i in body["items"]}, body["total"]) == (run_ids, 40)
    assert indexed == collections.Counter(dict.fromkeys(run_ids, 1))
    assert "capsule_list_index_not" not in caplog.text


def test_a_request_does_not_share_a_reconcile_that_began_before_it(
    tmp_path: Path, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db = tmp_path / "registry.db"
    store = FilesystemCapsuleStore(root)
    _capsule(root, "old")
    scanned, release = threading.Event(), threading.Event()
    real = store.sync_index

    def held_after_the_scan(conn: sqlite3.Connection) -> None:
        real(conn)
        if not scanned.is_set():
            scanned.set()
            release.wait(timeout=30)

    monkeypatch.setattr(store, "sync_index", held_after_the_scan)
    totals: dict[str, int] = {}

    def listed(name: str) -> None:
        totals[name] = capsule_index.read_synced(store, db, query_runs)[1]

    first = threading.Thread(target=listed, args=("first",))
    first.start()
    assert scanned.wait(timeout=30)
    _capsule(root, "new")  # stored after the first reconcile looked
    second = threading.Thread(target=listed, args=("second",))
    second.start()
    time.sleep(0.2)
    release.set()
    first.join(timeout=30)
    second.join(timeout=30)

    assert totals["second"] == 2


def test_requests_waiting_for_a_reconcile_that_found_the_index_locked_do_not_retry_it(
    tmp_path: Path, root: Path, monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    db = tmp_path / "registry.db"
    store = FilesystemCapsuleStore(root)
    _capsule(root, "old")
    capsule_index.read_synced(store, db, query_runs)
    _capsule(root, "new")
    monkeypatch.setattr(
        capsule_index, "connect_sqlite", partial(connect_sqlite, busy_timeout_ms=500)
    )
    tries: list[str] = []
    real = store.sync_index

    def counted(conn: sqlite3.Connection) -> None:
        if not isinstance(conn, capsule_index._PrivateIndex):
            tries.append("index")
        real(conn)

    monkeypatch.setattr(store, "sync_index", counted)
    with closing(sqlite3.connect(db, isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        answers = _at_once(8, lambda: capsule_index.read_synced(store, db, query_runs)[1])
        other.execute("ROLLBACK")

    assert answers == [2] * 8
    # One, or two when a request arrives after the first has begun; never one each.
    assert len(tries) <= 2
    assert "capsule_list_index_not_written error=SQLITE_BUSY" in caplog.text
    assert caplog.text.count("capsule_list_index_not_written") == 8

    # The failure is not kept: the next request writes the index again.
    assert capsule_index.read_synced(store, db, query_runs)[1] == 2
    with closing(sqlite3.connect(db)) as conn:
        assert {r[0] for r in conn.execute("SELECT run_id FROM runs_cache")} == {"old", "new"}


@pytest.mark.parametrize("wait_s", [30.0, 0.05], ids=["in-turn", "the-wait-is-bounded"])
def test_uploads_write_the_index_in_turn(
    tmp_path: Path, root: Path, monkeypatch: pytest.MonkeyPatch, wait_s: float
) -> None:
    """Left to SQLite, many uploads retrying held off the sync a list request waits for."""
    store = FilesystemCapsuleStore(root)
    monkeypatch.setattr(capsule_index, "_UPLOAD_TURN_S", wait_s, raising=False)
    inside: list[int] = []
    most: list[int] = []

    def slow(*_args: Any) -> None:
        inside.append(1)
        most.append(len(inside))
        time.sleep(0.5 if wait_s < 1 else 0.02)
        inside.pop()

    monkeypatch.setattr(capsule_index, "upsert_capsule", slow)
    db = tmp_path / "registry.db"
    capsule_index.open_index(db).close()

    answers = _at_once(4, lambda: store.index_published(db, "r", {}))

    assert answers == [None] * 4
    # A writer that never lets go does not stop the others: they go on and let SQLite decide.
    assert max(most) == 1 if wait_s > 1 else max(most) > 1


def test_requests_do_not_queue_behind_each_other_when_the_store_cannot_be_read(
    tmp_path: Path, root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """One after another, each waiting out a timeout, is worse than all at once."""
    store = FilesystemCapsuleStore(root)
    inside: list[int] = []
    most: list[int] = []

    def unreachable(_conn: sqlite3.Connection) -> None:
        inside.append(1)
        most.append(len(inside))
        time.sleep(0.2)
        inside.pop()
        raise PermissionError("the capsule store cannot be read")

    monkeypatch.setattr(store, "sync_index", unreachable)

    answers = _at_once(8, lambda: capsule_index.read_synced(store, tmp_path / "r.db", query_runs))

    assert [type(a) for a in answers] == [PermissionError] * 8  # not hidden
    assert max(most) > 2
