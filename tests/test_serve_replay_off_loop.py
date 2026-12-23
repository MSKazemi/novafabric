"""The replay endpoints run the engine off the event loop, a few at a time."""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient

from novafabric.replay import _replayability
from novafabric.replay._engine import ReplayEngine
from novafabric.serve.app import create_app

pytestmark = pytest.mark.timeout(120)

TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
RUN = "run-a"
MODES = ["forensic", "dry-run", "semantic", "exact"]


def _client(tmp_path: Path) -> TestClient:
    cap = tmp_path / "runs" / RUN
    cap.mkdir(parents=True)
    (cap / "capsule.yaml").write_text(
        yaml.safe_dump({"schema_version": "0.1.0", "run_id": RUN})
    )
    return TestClient(create_app(
        token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "registry.db",
        static_dir=None,
    ))


@pytest.mark.parametrize("mode", MODES)
def test_the_engine_runs_on_the_replay_thread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    seen: list[tuple[str, bool]] = []
    run = ReplayEngine.run

    def spy(self: ReplayEngine) -> Any:
        seen.append((
            threading.current_thread().name, _replayability._ENTRY_FILES_UNREAD.get(),
        ))
        return run(self)

    monkeypatch.setattr(ReplayEngine, "run", spy)

    response = _client(tmp_path).post(
        f"/api/runs/{RUN}/replay/{mode}", json={"confirmed": True}, headers=HEADERS
    )

    assert response.status_code == 200, response.text
    assert [(name.startswith("nova-replay"), unread) for name, unread in seen] == [(True, True)]


@pytest.mark.parametrize("mode", MODES)
def test_a_failing_engine_is_still_a_500(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str
) -> None:
    def boom(self: ReplayEngine) -> Any:
        raise RuntimeError("boom")

    monkeypatch.setattr(ReplayEngine, "run", boom)

    response = _client(tmp_path).post(
        f"/api/runs/{RUN}/replay/{mode}", json={"confirmed": True}, headers=HEADERS
    )

    assert response.status_code == 500


def test_one_slow_replay_does_not_hold_back_another(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    release, entered = threading.Event(), threading.Event()
    run = ReplayEngine.run
    held: list[bool] = []

    def first_one_waits(self: ReplayEngine) -> Any:
        if not entered.is_set():
            entered.set()
            held.append(release.wait(timeout=30))
        return run(self)

    monkeypatch.setattr(ReplayEngine, "run", first_one_waits)
    url = f"/api/runs/{RUN}/replay/forensic"

    with _client(tmp_path) as client:
        slow = threading.Thread(
            target=client.post, args=(url,),
            kwargs={"json": {"confirmed": True}, "headers": HEADERS},
        )
        slow.start()
        assert entered.wait(timeout=30)
        other: list[int] = []
        fast = threading.Thread(target=lambda: other.append(
            client.post(url, json={"confirmed": True}, headers=HEADERS).status_code
        ))
        fast.start()
        fast.join(timeout=15)
        finished_while_the_first_was_held = list(other)
        release.set()
        fast.join(timeout=30)
        slow.join(timeout=30)

    assert finished_while_the_first_was_held == [200]
    assert held == [True]


def test_the_number_of_replays_at_once_is_capped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock = threading.Lock()
    running, peak = [0], [0]
    run = ReplayEngine.run

    def slow(self: ReplayEngine) -> Any:
        with lock:
            running[0] += 1
            peak[0] = max(peak[0], running[0])
        time.sleep(0.3)
        try:
            return run(self)
        finally:
            with lock:
                running[0] -= 1

    monkeypatch.setattr(ReplayEngine, "run", slow)

    with _client(tmp_path) as client:
        threads = [
            threading.Thread(
                target=client.post, args=(f"/api/runs/{RUN}/replay/forensic",),
                kwargs={"json": {"confirmed": True}, "headers": HEADERS},
            )
            for _ in range(10)
        ]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=60)

    assert 1 < peak[0] <= 4
