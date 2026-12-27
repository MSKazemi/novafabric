"""``POST /api/lineage/import`` with a bare run id imports that capsule (review serve-06).

A run id resolves to ``<capsule_dir>/<run_id>`` — the capsule itself — but the route
handed it to ``import_capsule_dir``, which iterates *children* for capsules, so it
imported 0 edges and answered ``ok: true``.
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from novafabric.capture import _run_lock
from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.serve.app import create_app

TOKEN = "lineage-import-token"
HOST = {"host": "127.0.0.1:4321"}
AUTH_HEADERS = {**HOST, "Authorization": f"Bearer {TOKEN}"}


@pytest.fixture()
def stack(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[TestClient, Path]:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    store = tmp_path / "runs"
    store.mkdir()
    return TestClient(create_app(token=TOKEN, capsule_dir=store, db_path=tmp_path / "r.db")), store


def _capture(store: Path) -> Path:
    """A real capsule, with one lineage edge (a bare `pass` capture records none)."""
    import json

    cap = CaptureOrchestrator(base_dir=store).run(command=[sys.executable, "-c", "pass"]).capsule_dir
    edge = {
        "edge_id": f"edge-{cap.name}",
        "edge_type": "consumed",
        "source": {"kind": "run", "run_id": cap.name},
        "target": {"kind": "asset", "asset_ref": "model:gpt-4o", "registry": "local"},
        "direction": "source_to_target",
        "emitter": {"name": "test", "version": "1"},
        "confidence": "declared",
        "capsule_run_id": cap.name,
        "schema_version": "0.1.0",
        "created_at": "2026-10-24T00:00:00.000000Z",
    }
    (cap / "lineage.jsonl").write_text(json.dumps(edge) + "\n")
    return cap


def test_a_bare_run_id_imports_that_capsules_edges(stack: tuple[TestClient, Path]) -> None:
    client, store = stack
    cap = _capture(store)
    resp = client.post("/api/lineage/import", headers=AUTH_HEADERS,
                       json={"capsule_path": cap.name})
    body = resp.json()
    assert body["ok"] is True, body
    assert body["file_count"] == 1 and body["imported"] >= 1


def test_a_directory_of_capsules_still_imports_each(stack: tuple[TestClient, Path]) -> None:
    client, store = stack
    _capture(store)
    _capture(store)
    resp = client.post("/api/lineage/import", headers=AUTH_HEADERS,
                       json={"capsule_path": str(store)})
    body = resp.json()
    assert body["ok"] is True and body["file_count"] == 2, body


def test_a_directory_with_no_capsule_is_not_ok(stack: tuple[TestClient, Path]) -> None:
    client, store = stack
    (store / "empty").mkdir()
    resp = client.post("/api/lineage/import", headers=AUTH_HEADERS,
                       json={"capsule_path": "empty"})
    body = resp.json()
    assert body["ok"] is False and body["imported"] == 0, body


@pytest.mark.parametrize("good", [1, 0])
def test_a_capsule_that_lost_its_manifest_is_named(
    stack: tuple[TestClient, Path], good: int
) -> None:
    client, store = stack
    for _ in range(good):
        _capture(store)
    lost = _capture(store)
    (lost / "capsule.yaml").unlink()
    body = client.post("/api/lineage/import", headers=AUTH_HEADERS,
                       json={"capsule_path": str(store)}).json()
    assert body["ok"] is False, body
    assert body["folders_without_capsule_yaml"] == [lost.name]
    assert "capsule.yaml" in body["note"]
    assert (body["imported"] >= 1) is bool(good)


@pytest.mark.skipif(not _run_lock.supported(), reason="needs the capture run lock")
def test_a_running_capture_does_not_make_the_import_not_ok(
    stack: tuple[TestClient, Path]
) -> None:
    client, store = stack
    _capture(store)
    live = _capture(store)
    (live / "capsule.yaml").unlink()
    shutil.rmtree(live / ".seal", ignore_errors=True)  # a running capture is not sealed
    held = _run_lock.take(store, live.name)
    try:
        body = client.post("/api/lineage/import", headers=AUTH_HEADERS,
                           json={"capsule_path": str(store)}).json()
    finally:
        _run_lock.release(store, live.name, held)
    assert body["ok"] is True, body
    assert body["folders_with_running_capture"] == [live.name]
    assert "folders_without_capsule_yaml" not in body


@pytest.mark.skipif(sys.platform != "linux", reason="a file name that is not UTF-8")
def test_a_folder_name_that_is_not_utf8_is_spelled_out(stack: tuple[TestClient, Path]) -> None:
    client, store = stack
    _capture(store)
    lost = store / os.fsdecode(b"bad\xff")
    lost.mkdir()
    (lost / "trace.jsonl").write_text("")
    resp = client.post("/api/lineage/import", headers=AUTH_HEADERS,
                       json={"capsule_path": str(store)})
    assert resp.status_code == 200, resp.text
    assert resp.json()["folders_without_capsule_yaml"] == ["bad\\xff"]
