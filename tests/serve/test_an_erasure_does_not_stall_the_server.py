"""An erasure waits for whoever uses ``dek.db``; the server answers others meanwhile."""

from __future__ import annotations

import asyncio
import json
import sqlite3
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

from novafabric.pii.dek import DEKStore
from novafabric.pii.dek import store as store_module
from novafabric.serve.app import create_app

TOKEN = "t" + "est-token"
ROUTES = ["pii/erase", "erasure/request"]


@pytest.fixture()
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    (home / "capsules").mkdir(parents=True)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("NOVA_PII_PEPPER", "off-the-loop-pepper")
    monkeypatch.setenv("NOVA_AI_ACT_RETENTION_MONTHS", "0")
    store = DEKStore(home / "dek.db")
    store.get_or_create_dek("subj")
    store.close()
    return home


def _client(home: Path) -> httpx.AsyncClient:
    served = create_app(
        token=TOKEN, capsule_dir=home / "capsules", db_path=home / "registry.db", static_dir=None
    )
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=served), base_url="http://localhost",
        headers={"Authorization": f"Bearer {TOKEN}"}, timeout=60,
    )  # fmt: skip


async def _erase(client: httpx.AsyncClient, route: str) -> httpx.Response:
    return await client.post(
        f"/api/compliance/{route}", json={"subject_id": "subj", "capsule_ids": [], "confirmed": True}
    )  # fmt: skip


def _audited(home: Path) -> list[dict[str, Any]]:
    log = home.parent / "audit.jsonl"
    entries = map(json.loads, log.read_text().splitlines() if log.exists() else [])
    return [e for e in entries if e["event_type"] == "erasure.request"]


def _key_is_there(home: Path) -> bool:
    conn = sqlite3.connect(home / "dek.db")
    try:
        return bool(conn.execute("SELECT count(*) FROM data_subject_deks").fetchone()[0])
    finally:
        conn.close()


class _BusyStore:
    """The erasure waits until the test lets it go on, 5 s at most."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.began, self.free = threading.Event(), threading.Event()
        self.waited_in_vain = False
        clear = store_module.drop_old_key_copies

        def wait_then_clear(conn: sqlite3.Connection) -> None:
            self.began.set()
            self.waited_in_vain = not self.free.wait(5)
            clear(conn)

        monkeypatch.setattr(store_module, "drop_old_key_copies", wait_then_clear)

    async def has_begun(self) -> None:
        while not self.began.is_set():
            await asyncio.sleep(0.01)


@pytest.mark.parametrize("route", ROUTES)
def test_the_server_answers_while_an_erasure_waits(
    home: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    store = _BusyStore(monkeypatch)

    async def scenario() -> tuple[httpx.Response, httpx.Response]:
        async with _client(home) as client:
            erasing = asyncio.create_task(_erase(client, route))
            await store.has_begun()
            health = await client.get("/api/health")
            store.free.set()
            return health, await erasing

    health, erased = asyncio.run(asyncio.wait_for(scenario(), 60))
    assert not store.waited_in_vain, "no other request was answered during the erasure"
    assert health.status_code == 200
    assert erased.status_code == 200 and erased.json()["erased"] is True
    assert not _key_is_there(home)
    assert len(_audited(home)) == 1


@pytest.mark.parametrize("route", ROUTES)
def test_an_erasure_is_recorded_when_its_request_is_cancelled(
    home: Path, monkeypatch: pytest.MonkeyPatch, route: str
) -> None:
    store = _BusyStore(monkeypatch)

    async def scenario() -> None:
        async with _client(home) as client:
            erasing = asyncio.create_task(_erase(client, route))
            await store.has_begun()
            erasing.cancel()
            with pytest.raises(asyncio.CancelledError):
                await erasing
            store.free.set()

    asyncio.run(asyncio.wait_for(scenario(), 60))
    until = time.monotonic() + 30
    while not _audited(home) and time.monotonic() < until:
        time.sleep(0.02)
    assert not _key_is_there(home)
    assert len(_audited(home)) == 1


def test_two_requests_for_one_subject_do_not_run_at_once(
    home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The second finds what the first one did, not a subject without a key."""
    running, most = 0, 0
    clear = store_module.drop_old_key_copies

    def slowly(conn: sqlite3.Connection) -> None:
        nonlocal running, most
        running += 1
        most = max(most, running)
        time.sleep(0.3)
        clear(conn)
        running -= 1

    monkeypatch.setattr(store_module, "drop_old_key_copies", slowly)

    async def scenario() -> list[httpx.Response]:
        async with _client(home) as client:
            return await asyncio.gather(*(_erase(client, "erasure/request") for _ in range(3)))

    answers = asyncio.run(asyncio.wait_for(scenario(), 60))
    assert [a.status_code for a in answers] == [200, 200, 200], [a.text for a in answers]
    assert {a.json()["request"]["state"] for a in answers} == {"COMPLETED"}
    assert most == 1


def _reader_first(home: Path, clear: Callable[[sqlite3.Connection], None]) -> Any:
    """Another program reads the store before it is cleared."""

    def run(conn: sqlite3.Connection, other: sqlite3.Connection) -> None:
        other.execute("BEGIN")
        other.execute("SELECT count(*) FROM data_subject_deks").fetchone()
        clear(conn)

    return run


def _writer_after(home: Path, clear: Callable[[sqlite3.Connection], None]) -> Any:
    """Another program begins to write to it once it is cleared."""

    def run(conn: sqlite3.Connection, other: sqlite3.Connection) -> None:
        clear(conn)
        other.execute("BEGIN IMMEDIATE")

    return run


@pytest.mark.parametrize("use", [_reader_first, _writer_after])
def test_a_store_in_use_is_answered_with_the_key_was_kept(
    home: Path, monkeypatch: pytest.MonkeyPatch, use: Callable[..., Any]
) -> None:
    other = sqlite3.connect(home / "dek.db", check_same_thread=False)
    run = use(home, store_module.drop_old_key_copies)

    def in_use(conn: sqlite3.Connection) -> None:
        conn.execute("PRAGMA busy_timeout=50")  # 30 s otherwise
        run(conn, other)

    async def scenario() -> httpx.Response:
        async with _client(home) as client:
            return await _erase(client, "pii/erase")

    with monkeypatch.context() as patch:
        patch.setattr(store_module, "drop_old_key_copies", in_use)
        answer = asyncio.run(asyncio.wait_for(scenario(), 60))
    other.close()

    assert answer.status_code == 500
    detail = answer.json()["detail"]
    assert "the key was kept and nothing was erased" in detail
    assert "send the request again" in detail
    assert "subj" not in detail and str(home) not in detail
    assert _key_is_there(home)
    assert _audited(home) == []

    again = asyncio.run(asyncio.wait_for(scenario(), 60))  # as the answer says
    assert again.json()["erased"] is True
    assert not _key_is_there(home)


def test_holds_that_cannot_be_locked_are_answered_with_the_file(home: Path) -> None:
    (home / "registries" / ".delete.lock").mkdir(parents=True, exist_ok=True)

    async def scenario() -> httpx.Response:
        async with _client(home) as client:
            return await _erase(client, "pii/erase")

    answer = asyncio.run(asyncio.wait_for(scenario(), 60))

    assert answer.status_code == 503, answer.text
    detail = answer.json()["detail"]
    assert "the key was kept and nothing was erased" in detail
    assert "registries/.delete.lock: the legal holds cannot be locked" in detail
    assert "subj" not in detail and str(home) not in detail
    assert _key_is_there(home)


@pytest.mark.parametrize("after_the_erasure", [True, False])
def test_another_failure_does_not_say_that_the_key_was_kept(
    home: Path, monkeypatch: pytest.MonkeyPatch, after_the_erasure: bool
) -> None:
    def fails(*_: object, **__: object) -> Any:
        error = sqlite3.OperationalError("database is locked" if after_the_erasure else "disk I/O")
        code = sqlite3.SQLITE_BUSY if after_the_erasure else sqlite3.SQLITE_IOERR
        error.sqlite_errorcode = code
        raise error

    if after_the_erasure:
        monkeypatch.setattr("novafabric.retention.derived.not_erased", fails)
    else:
        monkeypatch.setattr(DEKStore, "erase_subject", fails)

    async def scenario() -> httpx.Response:
        async with _client(home) as client:
            return await _erase(client, "pii/erase")

    answer = asyncio.run(asyncio.wait_for(scenario(), 60))
    assert answer.status_code == 500
    assert "kept" not in answer.json()["detail"]
    assert _key_is_there(home) is not after_the_erasure
