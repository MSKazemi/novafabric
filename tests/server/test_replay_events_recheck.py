"""``GET /v0/replays/{id}/events`` re-checks its credential while it is open.

The rule is the one ``nova serve`` streams follow: every
``NOVA_SERVE_STREAM_RECHECK_SECONDS`` (default 15, at most 30), and at once when
this server changes who may do what.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server import api_keys  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402
from novafabric.server.routes import replays  # noqa: E402

LOCAL = "local-admin-token-for-tests-0123456789"
ADMIN = {"Authorization": f"Bearer {LOCAL}"}
INTERVAL = "NOVA_SERVE_STREAM_RECHECK_SECONDS"


def _client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recheck: str) -> TestClient:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_JOBS_DB", str(tmp_path / "jobs.db"))
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / "capsules"))
    monkeypatch.setenv(INTERVAL, recheck)
    config = ServerConfig(local_token=LOCAL, db_path=str(tmp_path / "registry.db"))
    return TestClient(create_app(config))


@pytest.fixture()
def fast(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Short interval: the periodic re-check is what ends a stream."""
    with _client(tmp_path, monkeypatch, "0.1") as client:
        yield client


@pytest.fixture()
def slow(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """Longest interval: only the revocation event can end a stream early."""
    with _client(tmp_path, monkeypatch, "30") as client:
        yield client


def _running_replay(replay_id: str) -> None:
    """A replay that stays ``running`` until the test says otherwise."""
    store = replays._jobs()
    store.enqueue("replay", {"run_id": "run-1", "mode": "dry_run"}, job_id=replay_id)
    assert store.claim_job(replay_id, "test-worker", lease_seconds=60) is not None
    replays._push_event(replay_id, "progress", {"message": "before"})


def _reader_key(tmp_path: Path) -> tuple[str, str]:
    key, record = api_keys.create_key(
        "viewer@example.com", ["reader"], actor="test", db_path=tmp_path / "registry.db"
    )
    return key, record["key_id"]


def _read_events(
    client: TestClient, replay_id: str, key: str, during: Callable[[], None]
) -> tuple[str, float]:
    """Read the whole stream while *during* runs beside it; (body, seconds open)."""
    failures: list[BaseException] = []

    def beside() -> None:
        try:
            time.sleep(0.5)  # the stream is open and has sent what it had
            during()
            time.sleep(1.0)
            replays._push_event(replay_id, "progress", {"message": "after"})
            time.sleep(0.5)
            replays._jobs().cancel(replay_id)  # ends a stream that is still open
        except BaseException as exc:  # noqa: BLE001 — surfaced by the assert below
            failures.append(exc)

    thread = threading.Thread(target=beside)
    started = time.monotonic()
    thread.start()
    response = client.get(
        f"/v0/replays/{replay_id}/events", headers={"Authorization": f"Bearer {key}"}
    )
    elapsed = time.monotonic() - started
    thread.join(timeout=10)
    assert not failures, failures
    assert response.status_code == 200, response.text
    return response.text, elapsed


def test_key_revoked_elsewhere_ends_the_stream(fast: TestClient, tmp_path: Path) -> None:
    _running_replay("r-revoked")
    key, key_id = _reader_key(tmp_path)

    body, _ = _read_events(
        fast,
        "r-revoked",
        key,
        lambda: api_keys.revoke_key(key_id, actor="test", db_path=tmp_path / "registry.db"),
    )

    assert "before" in body
    assert "after" not in body
    assert "cancelled" not in body


def test_revocation_through_the_api_ends_the_stream_at_once(
    slow: TestClient, tmp_path: Path
) -> None:
    _running_replay("r-api")
    key, key_id = _reader_key(tmp_path)

    def revoke() -> None:
        assert slow.delete(f"/v0/api-keys/{key_id}", headers=ADMIN).status_code == 200

    body, _ = _read_events(slow, "r-api", key, revoke)

    assert "before" in body
    assert "after" not in body


def test_a_write_on_another_admin_route_also_re_checks_at_once(
    slow: TestClient, tmp_path: Path
) -> None:
    _running_replay("r-other")
    key, key_id = _reader_key(tmp_path)

    def revoke() -> None:
        api_keys.revoke_key(key_id, actor="test", db_path=tmp_path / "registry.db")
        done = slow.post("/v0/admin/offline-tokens/some-token-id/revoke", headers=ADMIN)
        assert done.status_code == 200, done.text

    body, _ = _read_events(slow, "r-other", key, revoke)

    assert "after" not in body


def test_a_check_that_cannot_be_made_ends_the_stream(
    fast: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _running_replay("r-broken")
    key, _ = _reader_key(tmp_path)

    def unreadable(*_args: object, **_kwargs: object) -> None:
        raise sqlite3.OperationalError("database is locked")

    body, _ = _read_events(
        fast, "r-broken", key, lambda: monkeypatch.setattr(api_keys, "verify_key", unreadable)
    )

    assert "before" in body
    assert "after" not in body


def test_an_active_key_keeps_receiving_until_the_replay_ends(
    fast: TestClient, tmp_path: Path
) -> None:
    _running_replay("r-active")
    key, _ = _reader_key(tmp_path)

    body, elapsed = _read_events(fast, "r-active", key, lambda: None)

    assert "before" in body
    assert "after" in body
    assert "cancelled" in body
    assert elapsed >= 1.5
