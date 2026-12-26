"""When a run captured into a running server shows up in ``GET /api/runs``.

Once the runs index holds a row, the list is read from the index alone, and the
server's background pass adds a new capsule to it a few seconds after the
capture. A client that captures and lists at once must therefore wait for that
pass (``scripts/compose_bundle_smoke.py`` does, bounded).
"""

from __future__ import annotations

import threading
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from novafabric.serve.app import create_app
from novafabric.serve.capsule_watcher import CapsuleWatcher

_TOKEN = "t" * 43
_HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {_TOKEN}"}


def _write_capsule(store: Path, run_id: str) -> None:
    capsule = store / run_id
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(
        f"run_id: {run_id}\nstatus: success\ncreated_at: '2026-01-01T00:00:00Z'\n",
        encoding="utf-8",
    )


def _listed(client: TestClient) -> set[str]:
    response = client.get("/api/runs", headers=_HEADERS)
    assert response.status_code == 200
    return {run["run_id"] for run in response.json()["runs"]}


def test_a_new_capture_is_listed_after_the_next_index_pass(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = tmp_path / "capsules"
    _write_capsule(store, "run-before")  # indexed at startup: the index is not empty

    may_index = threading.Event()
    poll_once = CapsuleWatcher.poll_once

    def held_poll_once(self: CapsuleWatcher) -> int:
        return poll_once(self) if may_index.is_set() else 0

    monkeypatch.setattr(CapsuleWatcher, "poll_once", held_poll_once)
    app = create_app(token=_TOKEN, capsule_dir=store, db_path=tmp_path / "registry.db")
    with TestClient(app) as client:
        _write_capsule(store, "run-after")

        # Before the pass: the capsule is readable by id, but the list has not seen it.
        assert client.get("/api/runs/run-after", headers=_HEADERS).status_code == 200
        assert _listed(client) == {"run-before"}

        may_index.set()
        deadline = time.monotonic() + 30
        while "run-after" not in _listed(client):
            assert time.monotonic() < deadline, "the index pass never listed the capture"
            time.sleep(0.2)
