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

from novafabric._capsule_fs import CapsuleRequiredFileError  # noqa: E402
from novafabric.compliance.incident.store import IncidentStore  # noqa: E402
from novafabric.dashboards import DashboardError, _models  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.routers import dashboards, query_panel  # noqa: E402
from novafabric.server import capsule_delete, deps, ingest  # noqa: E402
from novafabric.server.app import create_app as create_server_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402
from novafabric.server.errors import BadRequestError, ConflictError, NotFoundError  # noqa: E402
from novafabric.server.routes import capsules  # noqa: E402
from novafabric.spec import validator  # noqa: E402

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

    assert r.status_code == 200, r.text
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


@pytest.fixture
def server(tmp_path: Path) -> TestClient:
    config = ServerConfig(db_path=str(tmp_path / "server.db"), insecure_no_auth=True)
    return TestClient(create_server_app(config), raise_server_exceptions=False)


def test_a_spec_file_the_server_cannot_read_back_is_refused_without_its_path(
    server: TestClient, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    opened: list[str] = []

    def _broken(path: Path, *_args: object) -> object:
        opened.append(str(path))
        raise OSError(5, SENTINEL, str(path))

    monkeypatch.setattr(validator, "open", _broken, raising=False)

    r = server.post("/v0/assets", json={"spec_yaml": "name: x"})

    assert r.status_code == 422, r.text
    assert Path(opened[0]).name not in r.text
    assert SENTINEL not in r.text
    assert "error ref " in r.text
    assert opened[0] in caplog.text


def test_a_spec_parse_error_names_the_field_and_not_the_temporary_file(
    server: TestClient,
) -> None:
    r = server.post("/v0/assets", json={"spec_yaml": "name: [x"})

    assert r.status_code == 422, r.text
    assert "YAML parse error in spec_yaml" in r.text
    assert ".yaml" not in r.text
    assert "line 1" in r.text


WIDGET = {
    "$novafabricWidget": True,
    "version": 1,
    "id": "calls",
    "title": "Calls",
    "query": {"select": ["count()"]},
    "presentation": {"chart": "bar"},
}


@pytest.fixture
def no_widget_schema(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An installation whose packaged widget schema is missing."""
    missing = tmp_path / "install" / "dashboard-widget.schema.json"
    monkeypatch.setattr(_models, "WIDGET_SCHEMA_PATH", missing)
    return missing


@pytest.mark.parametrize(("path", "status"), [("validate", 200), ("apply", 422)])
def test_a_missing_dashboard_schema_is_reported_without_its_path(
    client: TestClient,
    tmp_path: Path,
    no_widget_schema: Path,
    caplog: pytest.LogCaptureFixture,
    path: str,
    status: int,
) -> None:
    body = {"document": WIDGET, "confirm": True} if path == "apply" else {"document": WIDGET}

    r = client.post(f"/api/dashboards/{path}", json=body, headers=HEADERS)

    assert r.status_code == status, r.text
    assert str(no_widget_schema.parent) not in r.text
    assert "error ref " in r.text
    assert str(no_widget_schema) in caplog.text


def test_a_stored_widget_is_reported_without_the_schema_path(
    client: TestClient, home: Path, no_widget_schema: Path
) -> None:
    root = home / "dashboards"
    root.mkdir()
    (root / "calls.widget.json").write_text(json.dumps(WIDGET), encoding="utf-8")

    listed = client.get("/api/dashboards", headers=HEADERS)
    read = client.get("/api/dashboard-widgets/calls/data", headers=HEADERS)

    assert (listed.status_code, read.status_code) == (200, 422), listed.text + read.text
    assert listed.json()["invalid_files"][0]["file"] == "calls.widget.json"
    for r in (listed, read):
        assert str(no_widget_schema.parent) not in r.text
        assert "error ref " in r.text


#: The dashboard routes that validate a submitted spec: path, request body, status, and
#: where the refusal stands in the answer.
SPEC_ROUTES: list[tuple[str, dict[str, object], int, Callable[[Any], str]]] = [
    ("/api/assets", {"confirmed": True}, 422, lambda body: body["detail"]),
    ("/api/assets/register-from-yaml", {}, 200, lambda body: body["error"]),
    ("/api/validate-spec", {}, 200, lambda body: body["errors"][0]),
]


@pytest.mark.parametrize(("path", "extra", "status", "said"), SPEC_ROUTES)
def test_a_dashboard_spec_parse_error_names_no_temporary_file(
    client: TestClient,
    path: str,
    extra: dict[str, object],
    status: int,
    said: Callable[[Any], str],
) -> None:
    r = client.post(path, json={"spec_yaml": "name: [x", **extra}, headers=HEADERS)

    assert r.status_code == status, r.text
    assert "YAML parse error in spec_yaml" in said(r.json())
    assert ".yaml" not in said(r.json())
    assert "line 1" in said(r.json())


@pytest.mark.parametrize(("path", "extra", "status", "said"), SPEC_ROUTES)
def test_a_dashboard_spec_file_that_cannot_be_read_back_is_not_named(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    path: str,
    extra: dict[str, object],
    status: int,
    said: Callable[[Any], str],
) -> None:
    opened: list[str] = []

    def _broken(file: Path, *_args: object) -> object:
        opened.append(str(file))
        raise OSError(5, SENTINEL, str(file))

    monkeypatch.setattr(validator, "open", _broken, raising=False)

    r = client.post(path, json={"spec_yaml": "name: x", **extra}, headers=HEADERS)

    assert r.status_code == status, r.text
    assert Path(opened[0]).name not in r.text
    assert SENTINEL not in r.text
    assert "error ref " in said(r.json())
    assert opened[0] in caplog.text


def test_an_unknown_saved_view_is_refused_without_the_views_directory(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    views = tmp_path / "views"
    monkeypatch.setenv("NOVAFABRIC_VIEWS_DIR", str(views))

    r = client.delete("/api/views/nope", headers=HEADERS)

    assert r.status_code == 404, r.text
    assert str(views) not in r.text
    assert "no saved view named 'nope'" in r.json()["detail"]


@pytest.mark.parametrize("code", ["retention_policy_unavailable", "worm_state_unavailable"])
def test_a_blocked_redaction_repeats_nothing_that_was_raised(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    code: str,
) -> None:
    capsule = tmp_path / "runs" / "run-1"
    capsule.mkdir()
    (capsule / "capsule.yaml").write_text("run_id: run-1\n")
    error = capsule_delete.DeleteBlockedError(
        f"{tmp_path}/registry: {SENTINEL}", code=code, details={}
    )
    monkeypatch.setattr(capsule_delete, "check_rewritable", _raiser(error))

    r = client.post("/api/runs/run-1/redact", headers=HEADERS, json={"confirmed": True})

    assert r.status_code == 409, r.text
    _assert_withheld(r.text, tmp_path, caplog)


def test_an_unusable_manifest_repeats_nothing_that_was_raised(
    server: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    store = tmp_path / "store"
    (store / "run-1").mkdir(parents=True)
    (store / "run-1" / "capsule.yaml").write_text("run_id: run-1\n")
    server.app.dependency_overrides[deps.get_capsule_dir] = lambda: store

    def _unreadable(path: Path, **_kwargs: object) -> str:
        reason = f"[Errno 13] {SENTINEL}: '{path}'"
        raise CapsuleRequiredFileError(
            f"{path}: {reason}", rel="capsule.yaml", reason=reason
        ) from OSError(13, SENTINEL, str(path))

    monkeypatch.setattr(capsules, "read_required_capsule_member", _unreadable)

    r = server.get("/v0/capsules/run-1")

    assert r.status_code == 409, r.text
    _assert_withheld(r.text, tmp_path, caplog)


#: The routes that answer what ``_file_error`` says of a dashboard or widget file.
FILE_ERROR_ROUTES = [
    ("/api/dashboards", 200),
    ("/api/dashboards/d1", 422),
    ("/api/dashboard-widgets/calls/data", 422),
]


@pytest.mark.parametrize(("url", "status"), FILE_ERROR_ROUTES)
def test_a_dashboard_file_refusal_names_no_directory_on_any_route(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    url: str,
    status: int,
) -> None:
    # The sentence is kept and only the directory is taken out, so the marker is in its name.
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / SENTINEL))
    root = tmp_path / SENTINEL / "dashboards"
    root.mkdir(parents=True)
    for name in ("calls.widget.json", "d1.dashboard.json"):
        (root / name).write_text("{}", encoding="utf-8")
    error = DashboardError(f"nothing usable in {root}")
    monkeypatch.setattr(dashboards, "load_widget", _raiser(error))
    monkeypatch.setattr(dashboards, "load_dashboard", _raiser(error))

    r = client.get(url, headers=HEADERS)

    assert r.status_code == status, r.text
    assert "nothing usable in the dashboards directory" in r.text
    assert SENTINEL not in r.text
