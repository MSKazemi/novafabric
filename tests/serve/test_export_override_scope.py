"""Waiving the redaction check of a server export needs ``operate``.

The RO-Crate, audit-bundle and BagIt routes are ``read``: they hand out what the
caller may already read. A body that sets ``allow_unsafe_skips`` lets out a
capsule that redaction did not clear, so it needs the scope of the evidence
export route, which takes the same field. ``audit`` does not include ``operate``.
"""
from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "server-token-for-tests"
ADMIN = {"authorization": f"Bearer {TOKEN}"}
RUN = "01HZ8T0A00YZ2K7N9DPBYK2W01"

#: route -> (body without the waiver, audit action of the export)
ROUTES: dict[str, tuple[dict[str, Any], str]] = {
    "/api/compliance/export/rocrate": ({"run_id": RUN}, "export_rocrate"),
    "/api/compliance/audit/bundle": ({}, "export_audit_bundle"),
    "/api/compliance/examiner/bagit": ({"run_id": RUN}, "export_examiner"),
}
IDS = ["rocrate", "audit-bundle", "bagit"]


def _capsule(root: Path, proof: str) -> None:
    capsule = root / "capsules" / RUN
    (capsule / "inputs").mkdir(parents=True)
    (capsule / "outputs").mkdir()
    (capsule / "capsule.yaml").write_text(
        yaml.safe_dump({"run_id": RUN, "status": "success", "created_at": "2026-07-15T09:00:00Z"})
    )
    (capsule / "model-calls.jsonl").write_text(json.dumps({"model": "gpt-4"}) + "\n")
    (capsule / "lineage.jsonl").write_text(json.dumps({"edge_type": "contains"}) + "\n")
    (capsule / "redaction-proof.json").write_text(proof)


def _client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, proof: str) -> TestClient:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "dash.jsonl"))
    _capsule(tmp_path, proof)
    return TestClient(
        create_app(
            token=TOKEN, capsule_dir=tmp_path / "capsules", db_path=tmp_path / "r.db",
            static_dir=None,
        ),
        base_url="http://127.0.0.1:4321",
    )


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[TestClient]:
    """A server whose one capsule records an unsafe skip."""
    proof = '{"unsafe_skips": [{"path": "model-calls.jsonl"}]}'
    with _client(tmp_path, monkeypatch, proof) as test_client:
        yield test_client


def _holding(client: TestClient, scope: str) -> dict[str, str]:
    minted = client.post(
        "/api/admin/tokens",
        headers=ADMIN,
        json={"label": scope, "scope": scope, "confirmed": True},
    )
    assert minted.status_code == 200, minted.text
    return {"authorization": f"Bearer {minted.json()['token']}"}


def _records(tmp_path: Path, action: str) -> list[dict[str, Any]]:
    log = tmp_path / "dash.jsonl"
    lines = log.read_text().splitlines() if log.exists() else []
    return [r for r in map(json.loads, lines) if r["action"] == action]


@pytest.mark.parametrize("scope", ["read", "audit"])
@pytest.mark.parametrize("path", ROUTES, ids=IDS)
def test_below_operate_the_waiver_is_403_and_recorded(
    client: TestClient, tmp_path: Path, path: str, scope: str
) -> None:
    body, action = ROUTES[path]
    refused = client.post(
        path, headers=_holding(client, scope), json={**body, "allow_unsafe_skips": True}
    )

    assert refused.status_code == 403, refused.text
    assert "scope 'operate' required" in refused.json()["detail"]
    (denial,) = _records(tmp_path, "authz.denied")
    assert (denial["required_scope"], denial["held_scope"]) == ("operate", scope)
    assert [r["result"] for r in _records(tmp_path, action)] == ["error"]


@pytest.mark.parametrize("path", ROUTES, ids=IDS)
def test_operate_may_waive_and_the_export_is_recorded(
    client: TestClient, tmp_path: Path, path: str
) -> None:
    body, action = ROUTES[path]
    waived = client.post(
        path, headers=_holding(client, "operate"), json={**body, "allow_unsafe_skips": True}
    )

    assert waived.status_code == 200, waived.text
    (record,) = _records(tmp_path, action)
    assert record["result"] == "ok"
    assert record["args"]["allow_unsafe_skips"] is True
    assert "--allow-unsafe-skips" in record["cli_equivalent"]


@pytest.mark.parametrize("extra", [{}, {"allow_unsafe_skips": False}], ids=["absent", "false"])
@pytest.mark.parametrize("path", ROUTES, ids=IDS)
def test_without_the_waiver_read_still_reaches_the_redaction_check(
    client: TestClient, path: str, extra: dict[str, Any]
) -> None:
    body, _ = ROUTES[path]
    answer = client.post(path, headers=_holding(client, "read"), json={**body, **extra})
    assert answer.status_code == 409, answer.text


@pytest.mark.parametrize("path", ROUTES, ids=IDS)
def test_read_still_exports_a_capsule_the_check_clears(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    body, _ = ROUTES[path]
    with _client(tmp_path, monkeypatch, "{}") as client:
        answer = client.post(path, headers=_holding(client, "read"), json=body)
    assert answer.status_code == 200, answer.text


def test_the_audit_bundle_refusal_names_the_capsule(client: TestClient, tmp_path: Path) -> None:
    refused = client.post("/api/compliance/audit/bundle", headers=ADMIN, json={})

    assert refused.status_code == 409, refused.text
    assert refused.json()["detail"].startswith(f"capsule {RUN}: ")
    assert str(tmp_path) not in refused.text


def test_a_format_that_ignores_the_field_asks_no_more_of_read(client: TestClient) -> None:
    answer = client.post(
        "/api/compliance/examiner/pccp",
        headers=_holding(client, "read"),
        json={"run_id": RUN, "allow_unsafe_skips": True},
    )
    assert answer.status_code == 200, answer.text


def test_a_folder_name_that_is_not_utf8_still_gives_a_sendable_refusal() -> None:
    """The 409 names the folder, and the response is UTF-8: the name must encode."""
    from novafabric.serve.safe_errors import client_error_text

    text = client_error_text(
        RuntimeError("refused"), where="POST /x", run_id="bad\udcff", message="not exported"
    )

    assert text.startswith("capsule bad\\udcff: not exported")
    text.encode("utf-8")
