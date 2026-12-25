"""``POST /api/admin/rebuild-metadata-db`` reads an object store off the event loop.

The rebuild ran inline, so a store that was slow, or did not answer, held every other
request for as long. One rebuild runs at a time, as two can name one target: a second is
answered 409 and not queued behind a thread that may never end.
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.object_capsule_store import backend_router, rebuild  # noqa: E402
from novafabric.object_capsule_store.models import RebuildReport  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}


def test_other_requests_are_answered_and_a_second_rebuild_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    entered, release = threading.Event(), threading.Event()
    running, most = [], []

    def slow(**_kwargs: Any) -> RebuildReport:
        running.append(1)
        most.append(len(running))
        entered.set()
        released = release.wait(10)
        running.pop()
        assert released, "the event loop was held by the rebuild"
        return RebuildReport(
            capsules_found=3, time_to_replay_seconds=0.0, integrity_warnings=[], failures=0
        )

    monkeypatch.setattr(backend_router, "make_adapter", lambda **_kwargs: object())
    monkeypatch.setattr(rebuild, "require_durable_source", lambda _adapter: None)
    monkeypatch.setattr(rebuild, "rebuild_metadata_db", slow)
    app = create_app(
        token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "r.db", static_dir=None
    )
    answers: list[Any] = []
    with TestClient(app) as client:

        def post() -> None:
            answers.append(
                client.post(
                    "/api/admin/rebuild-metadata-db",
                    headers=HEADERS,
                    json={"confirmed": True, "backend": "s3"},
                )
            )

        threads = [threading.Thread(target=post) for _ in range(2)]
        for thread in threads:
            thread.start()
        assert entered.wait(10)
        assert client.get("/api/health", headers=HEADERS).status_code == 200
        for _ in range(500):
            if answers:
                break
            time.sleep(0.01)
        assert [answer.status_code for answer in answers] == [409]
        release.set()
        for thread in threads:
            thread.join(30)
    assert [answer.json().get("capsules_found") for answer in answers] == [None, 3]
    assert max(most) == 1
