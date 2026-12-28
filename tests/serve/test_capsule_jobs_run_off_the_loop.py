"""The exports, reports and checks of ``nova serve`` read a capsule off the event loop.

The routes that show one run are in ``test_manifest_parsing_off_the_loop.py``.
"""

from __future__ import annotations

import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("cryptography")

from _manifest_loop_watch import (  # noqa: E402
    OTHER_RUN_ID,
    RUN_ID,
    manifest_text,
    record_parses,
)
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.compliance.audit import loader  # noqa: E402
from novafabric.lineage import _importer  # noqa: E402
from novafabric.serve import off_loop  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
RUN = {"run_id": RUN_ID}

#: ``(method, url, body, status)`` of routes that parse the manifest of a run.
ROUTES: list[tuple[str, str, dict[str, Any] | None, int]] = [
    # Asked for by its manifest run_id, a run is found by reading every manifest.
    ("GET", f"/api/runs/{OTHER_RUN_ID}/energy", None, 200),
    ("GET", f"/api/compliance/annex-iv?run_id={RUN_ID}&deployment_id=d", None, 200),
    ("GET", f"/api/compliance/nis2?run_id={RUN_ID}&incident_id=i", None, 200),
    # No asset block in this capsule: refused after its manifest is read.
    ("GET", f"/api/governance/classify?run_id={RUN_ID}", None, 422),
    ("GET", "/api/compliance/audit/coverage", None, 200),
    ("GET", "/api/runs/suggest-register", None, 200),
    ("POST", "/api/compliance/export/ropa", RUN, 200),
    ("POST", "/api/compliance/export/aibom", RUN, 200),
    ("POST", "/api/compliance/export/nist-rmf", RUN, 200),
    ("POST", "/api/compliance/export/hipaa-proof", RUN, 200),
    ("POST", "/api/compliance/export/c2pa", RUN, 200),
    ("POST", "/api/compliance/examiner/pccp", RUN, 200),
    # A period: the manifests are dated, and the default is the trailing year.
    (
        "POST",
        "/api/compliance/examiner/iso42001",
        {**RUN, "period": "2026-01-01/2026-12-31"},
        200,
    ),
    ("POST", "/api/compliance/audit/report", RUN, 200),
    ("POST", "/api/compliance/audit/bundle", {}, 200),
    ("POST", "/api/lineage/export-prov", RUN, 200),
    ("POST", "/api/lineage/import", {"capsule_path": RUN_ID}, 200),
    ("POST", "/api/aibom/generate", RUN, 200),
    ("POST", f"/api/runs/{RUN_ID}/export-system-card", {}, 200),
    ("POST", f"/api/runs/{RUN_ID}/redact", {"confirmed": True}, 200),
    ("POST", "/api/topology/seed", None, 200),
    ("POST", "/api/ingest-capsule", {"all": True}, 200),
    ("POST", "/api/ingest-capsule", RUN, 200),
]

CONFIRMED = {"confirmed": True}
PROMOTE = {"to_status": "staging", "confirmed": True}
SPEC = (Path(__file__).parents[1] / "fixtures" / "valid_model.yaml").read_text()

#: ``(method, url, body, status)`` of routes that write the registry on the event loop.
#: No asset is registered, so the ones about an asset are refused after they looked.
WRITERS: list[tuple[str, str, dict[str, Any] | None, int]] = [
    ("POST", "/api/admin/reindex-runs", CONFIRMED, 200),
    ("POST", "/api/ingest-capsule", {"all": True}, 200),
    ("POST", "/api/ingest-capsule", RUN, 200),
    ("POST", "/api/assets/a/1.0.0/promote", PROMOTE, 404),
    ("POST", "/api/assets/no-such-id/promote", PROMOTE, 404),
    ("POST", "/api/assets/a/rollback", {"confirmed": True, "reason": "r"}, 409),
    ("POST", "/api/assets/no-such-id/approve", {"confirmed": True, "role": "r"}, 404),
    ("POST", "/api/assets/a/1.0.0/eval", CONFIRMED, 404),
    ("POST", "/api/assets/no-such-id/eval", CONFIRMED, 404),
    ("DELETE", "/api/assets/a/1.0.0", None, 404),
    ("POST", "/api/assets", {"spec_yaml": SPEC, "confirmed": True}, 200),
    ("POST", "/api/assets/register-from-yaml", {"spec_yaml": SPEC}, 200),
    ("POST", "/api/admin/roles", {"subject": "a", "role": "reader"}, 201),
    ("DELETE", "/api/admin/roles/a/reader", None, 404),
]


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    runs = tmp_path / "runs"
    for name, run_id in ((RUN_ID, RUN_ID), ("renamed-run", OTHER_RUN_ID)):
        (runs / name).mkdir(parents=True)
        (runs / name / "capsule.yaml").write_text(manifest_text(run_id))
        (runs / name / "redaction-proof.json").write_text('{"findings": []}')
    app = create_app(
        token=TOKEN, capsule_dir=runs, db_path=tmp_path / "r.db", topology_enabled=True
    )
    return TestClient(app)


@pytest.mark.parametrize(
    ("method", "url", "body", "status"), ROUTES, ids=[f"{m} {u}" for m, u, _, _ in ROUTES]
)
def test_no_manifest_is_parsed_on_the_event_loop(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    url: str,
    body: dict[str, Any] | None,
    status: int,
) -> None:
    with client:
        # Recorded once the server is up: the startup index, which reads every manifest,
        # ends before a request is served and would satisfy ``assert parses`` for any route.
        parses = record_parses(monkeypatch)
        answer = client.request(method, url, json=body, headers=HEADERS)

    assert answer.status_code == status, answer.text
    assert parses, "the route no longer parses a manifest: take it off ROUTES"
    assert not any(parses)


def test_another_request_is_answered_while_a_capsule_job_runs(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    started, release = threading.Event(), threading.Event()
    real = loader.load_profile_confined

    def held(*args: Any, **kwargs: Any) -> Any:
        started.set()
        release.wait(30)
        return real(*args, **kwargs)

    monkeypatch.setattr(loader, "load_profile_confined", held)

    with client, ThreadPoolExecutor(max_workers=2) as pool:
        slow = pool.submit(client.get, "/api/compliance/audit/map", headers=HEADERS)
        try:
            assert started.wait(15)
            health = pool.submit(client.get, "/api/health", headers=HEADERS).result(timeout=15)
        finally:
            release.set()

        assert health.status_code == 200
        assert slow.result(timeout=30).status_code == 200


def test_capsule_jobs_run_one_at_a_time(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    lock, now, most = threading.Lock(), [0], [0]
    pause = threading.Event()
    real = loader.load_profile_confined

    def counted(*args: Any, **kwargs: Any) -> Any:
        with lock:
            now[0] += 1
            most[0] = max(most[0], now[0])
        pause.wait(0.2)
        with lock:
            now[0] -= 1
        return real(*args, **kwargs)

    monkeypatch.setattr(loader, "load_profile_confined", counted)

    with client, ThreadPoolExecutor(max_workers=3) as pool:
        answers = [
            pool.submit(client.get, "/api/compliance/audit/map", headers=HEADERS)
            for _ in range(3)
        ]
        assert [a.result(timeout=60).status_code for a in answers] == [200, 200, 200]

    assert most == [1]


@pytest.mark.parametrize(
    ("method", "url", "body", "status"), WRITERS, ids=[f"{m} {u}" for m, u, _, _ in WRITERS]
)
def test_a_registry_write_waits_for_the_import_without_holding_the_loop(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    url: str,
    body: dict[str, Any] | None,
    status: int,
) -> None:
    """On the loop, a write that met the import's transaction stopped every request for
    up to SQLite's five seconds, and an import that lost the race answered that it had
    imported nothing."""
    started, release = threading.Event(), threading.Event()
    real = _importer.index_capsule_lineage

    def held(*args: Any, **kwargs: Any) -> Any:
        started.set()
        release.wait(30)
        return real(*args, **kwargs)

    monkeypatch.setattr(_importer, "index_capsule_lineage", held)

    with client, ThreadPoolExecutor(max_workers=3) as pool:
        imported = pool.submit(
            client.post, "/api/lineage/import", json={"capsule_path": RUN_ID}, headers=HEADERS
        )
        try:
            assert started.wait(15)
            write = pool.submit(client.request, method, url, json=body, headers=HEADERS)
            deadline = time.monotonic() + 15
            while not off_loop.CAPSULE_JOBS.statistics().tasks_waiting:
                assert not write.done(), "the route wrote while the import was running"
                assert time.monotonic() < deadline, "the route never asked for a turn"
                time.sleep(0.01)
            health = pool.submit(client.get, "/api/health", headers=HEADERS).result(timeout=15)
            assert not write.done()
        finally:
            release.set()

        assert health.status_code == 200
        assert imported.result(timeout=30).json()["ok"] is True
        answer = write.result(timeout=30)

    assert answer.status_code == status, answer.text
