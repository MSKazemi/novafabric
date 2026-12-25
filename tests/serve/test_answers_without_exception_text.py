"""An answer of ``nova serve`` or ``nova server`` repeats no error text about the server.

The text of a parser about what the caller sent (its ZIP, JSON, token or spec) may be repeated.

A broad ``except ValueError`` also catches errors of Python, of a library or of a file on
the server. Their text goes to the server log under a reference; the status is unchanged.
"""

from __future__ import annotations

import bz2
import io
import json
import os
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.compliance.incident.store import IncidentStore  # noqa: E402
from novafabric.dashboards import DashboardError  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.routers import dashboards, query_panel  # noqa: E402
from novafabric.server import ingest  # noqa: E402
from novafabric.server.errors import BadRequestError, ConflictError, NotFoundError  # noqa: E402
from novafabric.server.routes import capsules  # noqa: E402

TOKEN = "test-" + "token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
SENTINEL = "internal-detail-4417"
QUERY = {"select": ["count()"]}


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(home / "audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(home / "dashboard.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_INCIDENTS_DB_PATH", str(home / "incidents.db"))
    return home


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    runs = tmp_path / "runs"
    runs.mkdir()
    app = create_app(
        token=TOKEN, capsule_dir=runs, db_path=tmp_path / "registry.db", static_dir=None
    )
    return TestClient(app, raise_server_exceptions=False)


def _raiser(error: BaseException) -> Callable[..., Any]:
    def _raise(*args: object, **kwargs: object) -> None:
        raise error

    return _raise


def _assert_withheld(text: str, tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    assert str(tmp_path) not in text
    assert SENTINEL not in text
    assert "error ref " in text
    assert SENTINEL in caplog.text


def test_a_query_that_fails_inside_does_not_repeat_the_error(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    error = ValueError(f"{tmp_path}/runs/x: {SENTINEL}")
    monkeypatch.setattr(query_panel, "run_query", _raiser(error))

    r = client.post("/api/query", headers=HEADERS, json={"q": json.dumps(QUERY)})

    assert r.status_code == 422, r.text
    _assert_withheld(r.text, tmp_path, caplog)


def test_an_unknown_query_engine_is_still_named(client: TestClient) -> None:
    body = {"q": json.dumps(QUERY), "engine": "abacus"}
    r = client.post("/api/query", headers=HEADERS, json=body)

    assert r.status_code == 422, r.text
    assert r.json()["detail"] == "unknown query index engine: 'abacus'"


def test_widget_data_that_fails_inside_does_not_repeat_the_error(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    widget = {
        "$novafabricWidget": True,
        "version": 1,
        "id": "calls",
        "title": "Calls",
        "query": QUERY,
        "presentation": {"chart": "table"},
    }
    r = client.post(
        "/api/dashboards/apply", headers=HEADERS, json={"document": widget, "confirmed": True}
    )
    assert r.status_code == 200, r.text
    error = ValueError(f"{tmp_path}/runs/x: {SENTINEL}")
    monkeypatch.setattr(dashboards, "run_query", _raiser(error))

    r = client.get("/api/dashboard-widgets/calls/data", headers=HEADERS)

    assert r.status_code == 422, r.text
    _assert_withheld(r.text, tmp_path, caplog)


def test_a_dashboard_file_error_names_no_directory(tmp_path: Path) -> None:
    path = tmp_path / "calls.widget.json"
    gone = DashboardError(f"no widget 'calls' in {tmp_path}")
    damaged = DashboardError(f"{path} is not valid JSON")

    assert str(tmp_path) not in dashboards._file_error(gone, path)
    assert dashboards._file_error(damaged, path) == "calls.widget.json is not valid JSON"


INCIDENT = {"title": "t", "classification": "c", "confirmed": True}


def test_an_incident_store_error_is_not_repeated(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    error = ValueError(f"{tmp_path}/home/incidents.db: {SENTINEL}")
    monkeypatch.setattr(IncidentStore, "create", _raiser(error))

    r = client.post("/api/incidents", headers=HEADERS, json=INCIDENT)

    assert r.json()["ok"] is False
    _assert_withheld(r.text, tmp_path, caplog)


def test_a_bad_incident_field_is_still_explained(client: TestClient) -> None:
    r = client.post("/api/incidents", headers=HEADERS, json={**INCIDENT, "severity": "purple"})

    assert r.json() == {"ok": False, "error": "'purple' is not a valid IncidentSeverity"}


def test_a_missing_capsule_base_is_refused_without_its_path(
    client: TestClient, tmp_path: Path
) -> None:
    (tmp_path / "runs").rmdir()

    r = client.post("/api/kg/ingest-all", headers=HEADERS, json={"confirmed": True})

    assert r.status_code == 404, r.text
    assert str(tmp_path) not in r.text


def test_a_vanished_manifest_is_reported_without_the_store_path(tmp_path: Path) -> None:
    capsule = tmp_path / "run-1"
    capsule.mkdir()

    with pytest.raises(NotFoundError) as caught:
        capsules._load_manifest(capsule)

    assert str(caught.value) == "capsule.yaml not found in capsule run-1"


@pytest.mark.skipif(os.name == "nt" or os.geteuid() == 0, reason="needs file permissions")
def test_an_unreadable_capsule_is_a_409_without_its_path(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    capsule = tmp_path / "run-1"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: run-1\n")
    capsule.chmod(0)
    try:
        with pytest.raises(ConflictError) as caught:
            capsules._load_manifest(capsule)
    finally:
        capsule.chmod(0o700)

    text = str(caught.value)
    assert caught.value.code == "capsule_file_unusable"
    assert text.startswith("capsule.yaml of run-1 is present but cannot be used (details in")
    assert str(tmp_path) not in text and "Errno" not in text
    assert "Permission denied" in caplog.text


@pytest.mark.skipif(os.name == "nt", reason="POSIX symlinks")
def test_a_linked_manifest_still_says_so(tmp_path: Path) -> None:
    capsule = tmp_path / "run-1"
    capsule.mkdir()
    (capsule / "capsule.yaml").symlink_to(tmp_path / "elsewhere.yaml")

    with pytest.raises(ConflictError, match="goes through a symlink") as caught:
        capsules._load_manifest(capsule)

    assert str(tmp_path) not in str(caught.value)


# --- an upload with a bzip2 member ---------------------------------------------------


def _bzip2_member() -> zipfile.ZipInfo:
    info = zipfile.ZipInfo("trace.jsonl")
    info.compress_type = zipfile.ZIP_BZIP2
    return info


class _Source(io.BytesIO):
    def __init__(self, error: OSError) -> None:
        super().__init__()
        self.error = error

    def read(self, size: int | None = -1, /) -> bytes:
        raise self.error


def test_corrupt_bzip2_data_is_the_uploads_fault() -> None:
    with pytest.raises(OSError) as real:
        bz2.BZ2Decompressor().decompress(b"not bzip2 data at all")
    assert real.value.errno is None

    with pytest.raises(BadRequestError, match="corrupt bzip2 data"):
        ingest._read_member_chunk(_Source(real.value), 10, _bzip2_member())


def test_a_disk_error_under_a_bzip2_member_is_not_the_uploads_fault(tmp_path: Path) -> None:
    broken = OSError(5, "Input/output error", str(tmp_path / "upload.zip"))

    with pytest.raises(OSError) as caught:
        ingest._read_member_chunk(_Source(broken), 10, _bzip2_member())

    assert caught.value is broken
