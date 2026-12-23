"""The replay endpoints run the engine off the event loop, one at a time."""

from __future__ import annotations

import threading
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
