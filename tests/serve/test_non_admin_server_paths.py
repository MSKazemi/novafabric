"""A response gives an absolute server path to an ``admin`` credential only.

Every other credential gets the path relative to the server user's home (``~/...``), or,
outside it, the last component alone. ``admin`` gets the value it always got.
"""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.capture.orchestrator import CaptureOrchestrator  # noqa: E402
from novafabric.policy import _opa_sandbox  # noqa: E402
from novafabric.serve import token_store  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.serve.introspect import iter_routes  # noqa: E402
from novafabric.serve.shown_paths import shown_path, shown_text  # noqa: E402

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
        # The audit trail and policy decisions are records, kept as written.
        record = route.path in ("/api/audit", "/api/reports/dashboard-audit")
        if "GET" not in route.methods or "{" in route.path or "stream" in route.path or record:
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
    assert full.json()["bundle_path"] == str(srv / "nova" / "evidence" / f"{run_id}.zip")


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
