"""A response gives an absolute server path to an ``admin`` credential only.

Every other credential gets the path relative to the server user's home (``~/...``), or,
outside it, the last component alone. ``admin`` gets the value it always got.
"""

from __future__ import annotations

import base64
import io
import json
import shutil
import subprocess
import sys
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric import _fast_yaml  # noqa: E402
from novafabric.capture.finalize import FINALIZATION_ERROR_KEY  # noqa: E402
from novafabric.capture.orchestrator import CaptureOrchestrator  # noqa: E402
from novafabric.policy import _opa_sandbox  # noqa: E402
from novafabric.query.content_index import fts5_available, maybe_index_capsule  # noqa: E402
from novafabric.registry.runs_cache import build_runs_index  # noqa: E402
from novafabric.registry.store import get_connection, init_schema  # noqa: E402
from novafabric.serve import token_store  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.introspect import iter_routes  # noqa: E402
from novafabric.serve.shown_paths import (  # noqa: E402
    WITHHELD_REASON,
    shown_manifest,
    shown_manifest_text,
    shown_path,
    shown_record,
    shown_text,
)

ADMIN = "server-token-0123456789abcdef"
HOST = {"host": "127.0.0.1:4321"}


def _headers(token: str) -> dict[str, str]:
    return {**HOST, "Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# The rule
# ---------------------------------------------------------------------------


def test_the_rule(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    home = tmp_path / "home"
    monkeypatch.setenv("HOME", str(home))
    inside = home / "data" / "runs"
    outside = tmp_path / "srv" / "runs"

    assert shown_path(inside, full=False) == "~/data/runs"
    assert shown_path(home, full=False) == "~"
    assert shown_path(outside, full=False) == "runs"
    assert shown_path(f"{home}/../srv/runs", full=False) == "runs"
    assert shown_path(f"{home}-other/runs", full=False) == "runs"
    assert shown_path("views/a.yaml", full=False) == "views/a.yaml"
    # The root has no last component, and an empty text would hide that there is a value.
    for root in ("/", "/..", "/srv/.."):
        assert shown_path(root, full=False) == "/"
    assert shown_path(outside, full=True) == str(outside)
    assert shown_text(f"bad file {outside}/a.yaml", outside, full=False) == "bad file runs/a.yaml"
    assert shown_text(f"at {outside}", outside, full=True) == f"at {outside}"


def test_a_home_of_slash_does_not_show_every_path(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", "/")
    assert shown_path("/srv/nova/runs", full=False) == "runs"


# ---------------------------------------------------------------------------
# Through HTTP
# ---------------------------------------------------------------------------


@pytest.fixture
def srv(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The server's data, outside the server user's home."""
    home = tmp_path / "home"
    home.mkdir()
    root = tmp_path / "srv"
    for name in ("nova", "views", "backups"):
        (root / name).mkdir(parents=True)
    (root / "views" / "broken.yaml").write_text("x: [", encoding="utf-8")
    (root / "collector.json").write_text(json.dumps({"version": "1"}), encoding="utf-8")
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(root / "nova"))
    monkeypatch.setenv("NOVAFABRIC_VIEWS_DIR", str(root / "views"))
    monkeypatch.setenv("NOVA_BACKUP_DIR", str(root / "backups"))
    monkeypatch.setenv("NOVA_COLLECTOR_HEALTH_FILE", str(root / "collector.json"))
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_DIR", str(root / "evidence"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(root / "dashboard.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(root / "audit.jsonl"))
    return root


@pytest.fixture
def client(srv: Path) -> Iterator[TestClient]:
    (srv / "runs").mkdir()
    app = create_app(
        token=ADMIN, capsule_dir=srv / "runs", db_path=srv / "registry.db", static_dir=None
    )
    yield TestClient(app, raise_server_exceptions=False)


def _mint(scope: str) -> str:
    secret = f"issued-{scope}-token-abcdefghijklmnop"
    token_store.issue(f"test-{scope}", secret, scope)
    return secret


@pytest.mark.parametrize("scope", ["read", "operate", "audit"])
def test_no_listing_gives_a_non_admin_a_server_path(
    client: TestClient, srv: Path, scope: str
) -> None:
    headers = _headers(_mint(scope))
    leaking = []
    for route in iter_routes(client.app):
        if "GET" not in route.methods or "{" in route.path or "stream" in route.path:
            continue
        body = client.get(route.path, headers=headers).text
        if str(srv.parent) in body:
            leaking.append(route.path)
    assert leaking == []


def _field(body: dict[str, Any], dotted: str) -> Any:
    value: Any = body
    for key in dotted.split("."):
        value = value[key]
    return value


def _check(body: dict[str, Any], name: str) -> str:
    (check,) = [c for c in body["checks"] if c["name"] == name]
    return str(check.get("db_path") or check["detail"])


@pytest.mark.parametrize(
    ("route", "field", "below"),
    [
        ("/api/runs", "capsule_dir", "runs"),
        ("/api/health", "db_path", "registry.db"),
        ("/api/kg/status", "db_path", None),
        ("/api/views", "views_dir", "views"),
        ("/api/aibom/status", "capsule_directory", "runs"),
        ("/api/infra/backups", "directory", "backups"),
        ("/api/infra/collector", "source", "collector.json"),
        ("/api/ops/daemon-status", "socket_path", None),
        ("/api/policy/list", "policy_db", None),
        ("/api/policy/list", "bundle_path", "policies"),
    ],
)
def test_admin_keeps_the_full_path_and_read_gets_the_name(
    client: TestClient, route: str, field: str, below: str | None
) -> None:
    full = _field(client.get(route, headers=_headers(ADMIN)).json(), field)
    assert Path(full).is_absolute()

    shown = _field(client.get(route, headers=_headers(_mint("read"))).json(), field)
    assert shown == Path(full).name
    if below is not None:
        assert shown == below


def test_doctor_shows_paths_to_admin_only(client: TestClient, srv: Path) -> None:
    full = client.get("/api/doctor", headers=_headers(ADMIN)).json()
    assert _check(full, "capsule_dir") == str(srv / "runs")
    assert _check(full, "registry_db") == str(srv / "registry.db")
    assert Path(_check(full, "novaseal_db")).is_absolute()

    short = client.get("/api/doctor", headers=_headers(_mint("read"))).json()
    assert _check(short, "capsule_dir") == "runs"
    assert _check(short, "registry_db") == "registry.db"
    assert "/" not in _check(short, "novaseal_db")


def test_doctor_counts_one_asset_in_the_singular(client: TestClient, srv: Path) -> None:
    def detail() -> str:
        body = client.get("/api/doctor", headers=_headers(ADMIN)).json()
        (check,) = [c for c in body["checks"] if c["name"] == "registry_db"]
        return str(check["detail"])

    assert detail() == "0 assets"
    conn = get_connection(srv / "registry.db")
    conn.execute(
        "INSERT INTO assets (id, name, version, asset_type, status, created_at, spec_json) "
        "VALUES ('a1', 'bot', '1.0.0', 'agent', 'staging', '2026-05-12T10:00:00+00:00', '{}')"
    )
    conn.commit()
    conn.close()
    assert detail() == "1 asset"


def test_under_home_a_non_admin_gets_a_home_relative_path(
    client: TestClient, srv: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(srv.parent))
    headers = _headers(_mint("read"))
    assert client.get("/api/runs", headers=headers).json()["capsule_dir"] == "~/srv/runs"
    assert client.get("/api/health", headers=headers).json()["db_path"] == "~/srv/registry.db"


def test_kg_notes_name_no_server_path_to_non_admins(client: TestClient, srv: Path) -> None:
    for route in ("/api/kg/status", "/v1/kg/status", "/api/kg/topology"):
        assert str(srv) in client.get(route, headers=_headers(ADMIN)).json()["note"]
        assert str(srv) not in client.get(route, headers=_headers(_mint("read"))).json()["note"]
    audit_note = client.get("/v1/kg/audit", headers=_headers(_mint("audit"))).json()["note"]
    assert str(srv) not in audit_note


def test_saved_view_writes_and_refusals_name_no_server_path_to_operate(
    client: TestClient, srv: Path
) -> None:
    operate = _headers(_mint("operate"))
    body = {"name": "Mine", "f": "model:gpt-4o"}

    saved = client.post("/api/views", json=body, headers=operate)
    assert saved.status_code == 200, saved.text
    assert saved.json()["path"] == "mine.yaml"
    clash = client.post("/api/views", json=body, headers=operate)
    assert clash.status_code == 409
    assert str(srv) not in clash.text and "views/mine.yaml" in clash.text
    missing = client.delete("/api/views/absent", headers=operate)
    assert missing.status_code == 404
    assert str(srv) not in missing.text
    deleted = client.delete("/api/views/mine", headers=operate)
    assert deleted.json()["deleted"] == "mine.yaml"

    full = client.post("/api/views", json=body, headers=_headers(ADMIN))
    assert full.json()["path"] == str(srv / "views" / "mine.yaml")


def test_evidence_export_names_the_bundle_in_full_to_admin_only(srv: Path) -> None:
    runs = srv / "runs"
    capsule = CaptureOrchestrator(base_dir=runs).run(command=[sys.executable, "-c", "pass"])
    run_id = capsule.capsule_dir.name
    client = TestClient(
        create_app(token=ADMIN, capsule_dir=runs, db_path=srv / "registry.db", static_dir=None)
    )
    url, confirm = f"/api/evidence/{run_id}", {"confirmed": True}

    short = client.post(url, json=confirm, headers=_headers(_mint("operate")))
    assert short.status_code == 200, short.text
    assert short.json()["bundle_path"] == f"{run_id}.zip"

    full = client.post(url, json=confirm, headers=_headers(ADMIN))
    assert full.json()["bundle_path"] == str(srv / "evidence" / f"{run_id}.zip")


def test_policy_test_output_names_the_bundle_in_full_to_admin_only(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fake_run_opa(
        sandbox: object, sub: str, args: list[str], **kwargs: object
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.CompletedProcess(args, 0, f"{args[0]}/a_test.rego: PASS\n", "")

    monkeypatch.setattr(_opa_sandbox, "prepare", lambda: object())
    monkeypatch.setattr(_opa_sandbox, "run_opa", fake_run_opa)

    full = client.post("/api/policy/test", json={}, headers=_headers(ADMIN)).json()
    assert Path(full["bundle_path"]).is_absolute() and full["bundle_path"] in full["output"]

    short = client.post("/api/policy/test", json={}, headers=_headers(_mint("read"))).json()
    assert short["bundle_path"] == "policies"
    assert short["output"] == "policies/a_test.rego: PASS\n"


def test_the_api_document_does_not_call_itself_read_only(client: TestClient) -> None:
    info = client.get("/api/openapi.json", headers=_headers(ADMIN)).json()["info"]
    assert "read-only" not in info["description"].lower()
    assert "token" in info["description"]
    assert "change state" in info["description"]


# ---------------------------------------------------------------------------
# Records, run routes and POST answers
# ---------------------------------------------------------------------------


def test_the_record_rule(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    home = tmp_path / "home dir"
    monkeypatch.setenv("HOME", str(home))
    record = {
        "args": {"output_path": "/srv/nova/a.zip", "key": f"{home}/k.pem", "n": 1},
        "cli_equivalent": "nova replay /srv/runs/01X --output=/srv/out/b.zip",
        "error": "[Errno 2] No such file: '/srv/x/y.yaml'",
        "list": ["file:///srv/x/z", None],
        "resource": "GET /api/runs/{run_id}",
        "url": "see https://example.org/a/b, or n/a",
    }
    before = json.dumps(record)

    assert shown_record(record, full=False) == {
        "args": {"output_path": "a.zip", "key": "~/k.pem", "n": 1},
        "cli_equivalent": "nova replay 01X --output=b.zip",
        "error": "[Errno 2] No such file: 'y.yaml'",
        "list": ["file://z", None],
        "resource": "GET /api/runs/{run_id}",
        "url": "see https://example.org/a/b, or n/a",
    }
    assert json.dumps(record) == before, "the record given was changed"
    assert shown_record(record, full=True) == record


@pytest.mark.parametrize(
    ("stored", "shown"),
    [
        ("file://localhost/srv/nova/att.sig", "file://att.sig"),
        ("FILE://fileserver.internal/srv/nova/att.sig", "FILE://att.sig"),
        ("see file://[::1]/srv/nova/att.sig.", "see file://att.sig."),
        ("file://localhost{home}/k.pem", "file://~/k.pem"),
        ("file://~/k.pem", "file://~/k.pem"),
        ("file:////srv/nova/att.sig", "file://att.sig"),
        ("https://localhost/srv/nova/att.sig", "https://localhost/srv/nova/att.sig"),
    ],
)
def test_a_file_url_that_names_a_host_is_shortened_too(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stored: str, shown: str
) -> None:
    home = tmp_path / "home dir"
    monkeypatch.setenv("HOME", str(home))
    stored = stored.format(home=home)

    assert shown_record({"ref": stored}, full=False) == {"ref": shown}
    command = shown_record({"cli_equivalent": stored}, full=False)["cli_equivalent"]
    assert command == shown
    assert shown_record({"ref": stored}, full=True) == {"ref": stored}


@pytest.fixture
def ran(client: TestClient, srv: Path) -> str:
    """One captured run, with its evidence export and a dry-run replay on record."""
    capsule = CaptureOrchestrator(base_dir=srv / "runs").run(
        command=[sys.executable, "-c", "pass"]
    )
    run_id = capsule.capsule_dir.name
    admin = _headers(ADMIN)
    for url in (f"/api/evidence/{run_id}", f"/api/runs/{run_id}/replay/dry-run"):
        done = client.post(url, json={"confirmed": True}, headers=admin)
        assert done.status_code == 200, done.text
    return run_id


def _assert_admin_only(
    client: TestClient, srv: Path, method: str, url: str, scope: str, **kwargs: Any
) -> None:
    short = client.request(method, url, headers=_headers(_mint(scope)), **kwargs)
    assert short.status_code == 200, short.text
    assert str(srv) not in short.text, short.text
    full = client.request(method, url, headers=_headers(ADMIN), **kwargs)
    assert full.status_code == 200, full.text
    assert str(srv) in full.text, "the route answered no path, so it tested nothing"


@pytest.mark.parametrize(
    "url",
    [
        "/api/audit",
        "/api/reports/dashboard-audit",
        "/api/reports/dashboard-audit?format=csv",
        "/api/reports/dashboard-audit/export",
        "/api/policy/explain?decision_id={audit_id}",
    ],
)
def test_records_name_server_paths_to_admin_only_and_stay_as_written(
    client: TestClient, srv: Path, ran: str, url: str
) -> None:
    log = srv / "dashboard.jsonl"
    (export,) = [
        entry
        for entry in map(json.loads, log.read_text(encoding="utf-8").splitlines())
        if entry["action"] == "export_evidence"
    ]
    written = log.read_bytes()

    _assert_admin_only(client, srv, "GET", url.format(audit_id=export["audit_id"]), "audit")

    assert log.read_bytes() == written
    assert str(srv / "runs" / ran) in export["cli_equivalent"]


@pytest.mark.parametrize(
    ("method", "url", "body"),
    [
        ("GET", "/api/runs", None),
        ("GET", "/api/runs/search", None),
        ("GET", "/api/filter/runs", None),
        ("GET", "/api/runs/{run_id}", None),
        ("GET", "/api/runs/{run_id}/ledger", None),
        ("GET", "/api/runs/{run_id}/replayability", None),
        ("GET", "/api/assure/{run_id}", None),
        ("POST", "/api/compliance/audit/report", {"run_id": "{run_id}"}),
        ("POST", "/api/aibom/generate", {"run_id": "{run_id}", "force": True}),
    ],
)
def test_run_routes_name_server_paths_to_admin_only(
    client: TestClient,
    srv: Path,
    ran: str,
    method: str,
    url: str,
    body: dict[str, Any] | None,
) -> None:
    if body and "run_id" in body:
        body = {**body, "run_id": ran}
    kwargs: dict[str, Any] = {} if body is None else {"json": body}
    _assert_admin_only(client, srv, method, url.format(run_id=ran), "operate", **kwargs)


def test_a_run_known_only_from_the_index_names_no_server_path(
    client: TestClient, srv: Path, ran: str
) -> None:
    client.get("/api/runs", headers=_headers(ADMIN))
    client.post("/api/ingest-capsule", json={"run_id": ran}, headers=_headers(ADMIN))
    shutil.rmtree(srv / "runs" / ran)
    _assert_admin_only(client, srv, "GET", f"/api/runs/{ran}", "read")


def test_kg_answers_name_server_paths_to_admin_only(
    client: TestClient, srv: Path, ran: str
) -> None:
    pytest.importorskip("kuzu")
    _assert_admin_only(
        client, srv, "POST", "/api/kg/ingest", "operate", json={"capsule_path": ran}
    )
    _assert_admin_only(client, srv, "POST", "/api/kg/ingest-all", "operate", json={})
    _assert_admin_only(client, srv, "GET", "/v1/kg/audit", "audit")


# ---------------------------------------------------------------------------
# Why a capsule was left unsealed
# ---------------------------------------------------------------------------


@pytest.fixture
def unsealed(srv: Path, ran: str) -> str:
    """The run, left unsealed for a reason that names a file outside the capsule."""
    path = srv / "runs" / ran / "capsule.yaml"
    manifest = yaml.safe_load(path.read_text(encoding="utf-8"))
    reason = f"NovaSeal config error: {srv}/etc/novaseal.yaml: " + "no key " * 30 + "\n\nat last"
    manifest["metadata"] = {**(manifest.get("metadata") or {}), FINALIZATION_ERROR_KEY: reason}
    path.write_text(_fast_yaml.dump(manifest), encoding="utf-8")
    return ran


@pytest.mark.parametrize("query", ["", "?limit=5"])
@pytest.mark.parametrize("scope", ["read", "operate", "audit"])
def test_the_run_page_gives_the_unsealed_reason_to_admin_only(
    client: TestClient, srv: Path, unsealed: str, scope: str, query: str
) -> None:
    url = f"/api/runs/{unsealed}{query}"
    _assert_admin_only(client, srv, "GET", url, scope)
    full = client.get(url, headers=_headers(ADMIN)).json()["manifest"]
    short = client.get(url, headers=_headers(_mint(scope))).json()["manifest"]
    assert full["metadata"][FINALIZATION_ERROR_KEY].endswith("at last")
    assert short["metadata"][FINALIZATION_ERROR_KEY] == WITHHELD_REASON
    full["metadata"][FINALIZATION_ERROR_KEY] = WITHHELD_REASON
    assert short == full, "more than the reason differs"


@pytest.mark.parametrize("scope", ["read", "operate", "audit"])
def test_the_manifest_file_gives_the_unsealed_reason_to_admin_only(
    client: TestClient, srv: Path, unsealed: str, scope: str
) -> None:
    url = f"/api/runs/{unsealed}/file/capsule.yaml"
    stored = (srv / "runs" / unsealed / "capsule.yaml").read_text(encoding="utf-8")
    assert client.get(url, headers=_headers(ADMIN)).json()["content"] == stored

    content = client.get(url, headers=_headers(_mint(scope))).json()["content"]
    expected = yaml.safe_load(stored)
    expected["metadata"][FINALIZATION_ERROR_KEY] = WITHHELD_REASON
    assert yaml.safe_load(content) == expected


def test_a_manifest_without_a_reason_is_shown_as_it_is(
    client: TestClient, srv: Path, ran: str
) -> None:
    stored = (srv / "runs" / ran / "capsule.yaml").read_text(encoding="utf-8")
    read = _headers(_mint("read"))
    assert client.get(f"/api/runs/{ran}/file/capsule.yaml", headers=read).json()["content"] == stored
    assert client.get(f"/api/runs/{ran}", headers=read).json()["manifest"] == yaml.safe_load(stored)


_REST = "  other: kept\nstatus: success\n"


@pytest.mark.parametrize(
    "value",
    [
        "/srv/x/novaseal.yaml",
        '"/srv/x/novaseal.yaml: \\\n    more\\n\\\n\n    /srv/end"',
        "'/srv/x/novaseal.yaml: it''s\n\n\n    /srv/end'",
        "|-\n    /srv/x/novaseal.yaml\n\n    /srv/end",
    ],
)
@pytest.mark.parametrize("cut", [False, True])
def test_the_reason_is_withheld_in_every_yaml_form(value: str, cut: bool) -> None:
    head = f"metadata:\n  a: b\n  finalization_error: {value}"
    text = head if cut else f"{head}\n{_REST}"  # a long file is shown cut, so not valid YAML
    shown = shown_manifest_text(text, full=False)
    assert "/srv" not in shown
    assert shown.startswith("metadata:\n  a: b\n")
    assert yaml.safe_load(shown)["metadata"][FINALIZATION_ERROR_KEY] == WITHHELD_REASON
    assert cut or shown.endswith(f"\n{_REST}")
    assert shown_manifest_text(text, full=True) == text


@pytest.mark.parametrize(
    "text",
    [
        '{"metadata": {"finalization_error": "/srv/x"}, "status": "success"}',
        'metadata: {finalization_error: "/srv/x"}\n',
        'metadata:\n  "finalization_error": /srv/x\n',
        'metadata:\n  "finalization\\u005ferror": /srv/x\n',
        "metadata:\n  ? finalization_error\n  : /srv/x\n",
    ],
)
def test_a_manifest_in_another_form_does_not_show_the_reason(text: str) -> None:
    assert "/srv" not in shown_manifest_text(text, full=False)


@pytest.mark.parametrize("metadata", [None, "text", [1], {}, {"a": "/srv/x"}])
def test_metadata_without_a_reason_is_left_alone(metadata: object) -> None:
    manifest = {"metadata": metadata, "status": "success"}
    assert shown_manifest(manifest, full=False) == manifest


def test_the_manifest_given_is_not_changed() -> None:
    manifest = {"metadata": {FINALIZATION_ERROR_KEY: "/srv/x", "a": 1}}
    assert shown_manifest(manifest, full=False)["metadata"] == {
        FINALIZATION_ERROR_KEY: WITHHELD_REASON, "a": 1,
    }
    assert manifest["metadata"][FINALIZATION_ERROR_KEY] == "/srv/x"
    assert shown_manifest(manifest, full=True) is manifest


@pytest.mark.parametrize("scope", ["read", "operate", "audit"])
def test_an_ro_crate_gives_the_unsealed_reason_to_admin_only(
    client: TestClient, srv: Path, unsealed: str, scope: str
) -> None:
    def crate(token: str) -> tuple[bytes, int]:
        done = client.post(
            "/api/compliance/export/rocrate", json={"run_id": unsealed}, headers=_headers(token)
        )
        assert done.status_code == 200, done.text
        packed = zipfile.ZipFile(io.BytesIO(base64.b64decode(done.json()["zip_base64"])))
        graph = json.loads(packed.read("ro-crate-metadata.json"))["@graph"]
        (entity,) = [e for e in graph if e["@id"] == "capsule.yaml"]
        return packed.read("capsule.yaml"), entity["contentSize"]

    stored = (srv / "runs" / unsealed / "capsule.yaml").read_bytes()
    assert crate(ADMIN) == (stored, len(stored))
    data, size = crate(_mint(scope))
    assert size == len(data)
    expected = yaml.safe_load(stored)
    expected["metadata"][FINALIZATION_ERROR_KEY] = WITHHELD_REASON
    assert yaml.safe_load(data) == expected


def _list_runs_in_the_registry(srv: Path) -> None:
    conn = get_connection(srv / "registry.db")
    init_schema(conn)
    build_runs_index(srv / "runs", conn)
    conn.commit()
    conn.close()


def test_a_search_of_every_scope_names_server_paths_to_admin_only(
    client: TestClient, srv: Path, ran: str
) -> None:
    if not fts5_available():
        pytest.skip("this SQLite has no FTS5")
    _list_runs_in_the_registry(srv)

    _assert_admin_only(client, srv, "GET", f"/api/runs/search?scope=all&q={ran}", "operate")


def test_the_content_search_does_not_hold_the_reason_a_capsule_was_left_unsealed(
    client: TestClient, srv: Path, ran: str
) -> None:
    if not fts5_available():
        pytest.skip("this SQLite has no FTS5")
    manifest_file = srv / "runs" / ran / "capsule.yaml"
    manifest = yaml.safe_load(manifest_file.read_text(encoding="utf-8"))
    manifest.setdefault("metadata", {}).update(
        {FINALIZATION_ERROR_KEY: f"cannot read {srv}/zzreason.key", "team": "zzteam"}
    )
    manifest_file.write_text(_fast_yaml.dump(manifest), encoding="utf-8")
    _list_runs_in_the_registry(srv)
    # Content is indexed by the capsule watcher, which a test client does not start.
    conn = get_connection(srv / "registry.db")
    maybe_index_capsule(conn, srv / "runs" / ran, ran)
    conn.commit()
    conn.close()

    def found(query: str) -> list[str]:
        url = f"/api/runs/search?scope=content&q={query}"
        body = client.get(url, headers=_headers(ADMIN)).json()
        return [item["run_id"] for item in body["items"]]

    assert found("zzteam") == [ran], "the rest of the metadata is still searched"
    assert found("zzreason") == []
