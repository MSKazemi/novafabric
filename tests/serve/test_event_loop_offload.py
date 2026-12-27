"""B4: heavy sync work runs off the event loop.

A slow stats computation must not stall unrelated requests (before this fix
every handler did sync DB/disk IO directly on the single event loop, stalling
SSE/WS heartbeats behind any slow query).
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Callable, Iterator

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

import novafabric.serve.app as serve_app  # noqa: E402
from novafabric import _paths  # noqa: E402
from novafabric.compliance.export import ro_crate  # noqa: E402
from novafabric.compliance.incident.store import IncidentStore  # noqa: E402
from novafabric.object_capsule_store.backend_router import InMemoryWormAdapter  # noqa: E402
from novafabric.serve import object_store_view  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

VALID_TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321"}

# A route that blocks the event loop keeps /api/health waiting for the whole hold.
# The bound sits far below the hold, so a slow first request on a loaded machine
# does not look like a blocked loop.
_HOLD_SECS = 30.0
_HEALTH_BOUND_SECS = 10.0
# Only a hang guard: how long a cold first request takes to reach its work depends
# on the runner, and a request that ends without reaching it fails at once.
_ENTER_GUARD_SECS = 120.0


def _wait_until_entered(
    entered: threading.Event, request: threading.Thread, never: str
) -> None:
    """Wait for *request* to reach its blocking work, however slow the runner is."""
    deadline = time.monotonic() + _ENTER_GUARD_SECS
    while not entered.wait(timeout=0.1):
        if not request.is_alive() or time.monotonic() > deadline:
            break
    assert entered.is_set(), never


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    runs = tmp_path / "runs"
    runs.mkdir()
    app = create_app(
        token=VALID_TOKEN, capsule_dir=runs, db_path=tmp_path / "r.db", static_dir=None
    )
    with TestClient(app) as c:
        yield c


class TestEventLoopOffload:
    def test_slow_stats_does_not_stall_health(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """/api/health answers fast while /api/stats blocks in its worker."""
        release = threading.Event()
        entered = threading.Event()

        # _compute_stats is a create_app closure, so block at the cache layer:
        # instances resolve get_or_compute through the class.
        def slow_get_or_compute(self, compute):  # type: ignore[no-untyped-def]
            entered.set()
            release.wait(timeout=_HOLD_SECS)
            return {"run_count": 0, "asset_count": 0}

        monkeypatch.setattr(serve_app._StatsCache, "get_or_compute", slow_get_or_compute)

        results: dict[str, float] = {}

        def call_stats() -> None:
            client.get("/api/stats", headers={**HEADERS, "Authorization": f"Bearer {VALID_TOKEN}"})

        t = threading.Thread(target=call_stats, daemon=True)
        t.start()
        _wait_until_entered(entered, t, "stats computation never started")

        # While stats is blocked in its worker thread, health must still answer.
        start = time.monotonic()
        resp = client.get("/api/health", headers=HEADERS)
        results["health_secs"] = time.monotonic() - start
        release.set()
        t.join(timeout=10)

        assert resp.status_code == 200
        assert results["health_secs"] < _HEALTH_BOUND_SECS, (
            f"/api/health took {results['health_secs']:.2f}s while /api/stats "
            "was blocked — event loop is stalled by sync work"
        )

    def test_threaded_sqlite_does_not_500(self, client: TestClient) -> None:
        """The runs read path moved into a worker thread; the whole sqlite
        connection lifecycle must live there (thread-bound connections)."""
        for path in ("/api/runs", "/api/runs/search"):
            resp = client.get(f"{path}", headers={**HEADERS, "Authorization": f"Bearer {VALID_TOKEN}"})
            assert resp.status_code == 200, f"{path}: {resp.status_code}"


def _assert_health_answers_during(
    client: TestClient,
    method: str,
    path: str,
    entered: threading.Event,
    release: threading.Event,
    **request: object,
) -> None:
    """Run the request in a thread and require /api/health while it is blocked."""
    auth = {**HEADERS, "Authorization": f"Bearer {VALID_TOKEN}"}
    statuses: list[int] = []

    def call() -> None:
        statuses.append(client.request(method, path, headers=auth, **request).status_code)  # type: ignore[arg-type]

    t = threading.Thread(target=call, daemon=True)
    t.start()
    try:
        _wait_until_entered(entered, t, f"{path} never reached its blocking work")
        start = time.monotonic()
        resp = client.get("/api/health", headers=HEADERS)
        health_secs = time.monotonic() - start
    finally:
        release.set()
        t.join(timeout=10)

    assert resp.status_code == 200
    assert health_secs < _HEALTH_BOUND_SECS, f"/api/health took {health_secs:.2f}s while {path} was blocked"
    assert statuses == [200]


def _blocking(
    entered: threading.Event, release: threading.Event, real: Callable[..., Any]
) -> Callable[..., Any]:
    def slow(*args: Any, **kwargs: Any) -> Any:
        entered.set()
        release.wait(timeout=_HOLD_SECS)
        return real(*args, **kwargs)

    return slow


class TestSlowRoutesLeaveTheLoopFree:
    @pytest.mark.parametrize("path", ["/api/storage/stats", "/api/storage/manifest-chain"])
    def test_object_store_routes(
        self,
        client: TestClient,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        path: str,
    ) -> None:
        store = tmp_path / "store"
        store.mkdir()
        monkeypatch.setenv("NOVA_OBJECT_STORE_PATH", str(store))
        monkeypatch.setenv("NOVA_OCS_BACKEND", "s3")
        entered, release = threading.Event(), threading.Event()
        monkeypatch.setattr(
            _paths, "object_store_dir", _blocking(entered, release, lambda: store)
        )
        monkeypatch.setattr(
            object_store_view,
            "make_adapter",
            _blocking(entered, release, lambda backend, **_: InMemoryWormAdapter()),
        )
        _assert_health_answers_during(client, "GET", path, entered, release)

    def test_incident_list(self, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
        entered, release = threading.Event(), threading.Event()
        monkeypatch.setattr(
            IncidentStore,
            "list_recent",
            _blocking(entered, release, IncidentStore.list_recent),
        )
        _assert_health_answers_during(client, "GET", "/api/incidents", entered, release)

    def test_rocrate_export(
        self, client: TestClient, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        capsule = tmp_path / "runs" / "run-a"
        capsule.mkdir()
        (capsule / "capsule.yaml").write_text("run_id: run-a\n", encoding="utf-8")
        (capsule / "redaction-proof.json").write_text("{}")
        entered, release = threading.Event(), threading.Event()
        monkeypatch.setattr(
            ro_crate,
            "export_ro_crate",
            _blocking(entered, release, ro_crate.export_ro_crate),
        )
        _assert_health_answers_during(
            client,
            "POST",
            "/api/compliance/export/rocrate",
            entered,
            release,
            json={"run_id": "run-a"},
        )
