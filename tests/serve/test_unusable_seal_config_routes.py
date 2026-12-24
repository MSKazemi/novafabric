"""With a ``novaseal.yaml`` that cannot be used, a route says so and reads no other log."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from novafabric.compliance.export._seal_guard import CapsuleSealInvalidError
from novafabric.serve.app import create_app
from novafabric.serve.safe_errors import client_error_text
from novafabric.server.errors import ValidationError
from novafabric.server.routes.seal import _merkle_db_path
from novafabric.trust.novaseal.removed_seal import CONFIG_NOT_USABLE

TOKEN = "test-token-unusable-seal-config"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
MARK = "not-a-" + "real-pw"


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for name in ("NOVAFABRIC_SEAL_CONFIG", "NOVAFABRIC_SEAL_DB_PATH", "NOVAFABRIC_CAPSULE_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path))
    (tmp_path / "runs" / "plain").mkdir(parents=True)
    (tmp_path / "runs" / "plain" / "capsule.yaml").write_text("run_id: plain\nstatus: success\n")
    (tmp_path / "novaseal.yaml").write_text(f"merkle_db: *{MARK}\n")
    return tmp_path


@pytest.fixture
def client(home: Path) -> TestClient:
    return TestClient(
        create_app(capsule_dir=home / "runs", token=TOKEN), raise_server_exceptions=False
    )


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("GET", "/api/seal/policy"),
        ("GET", "/api/seal/log/verify"),
        ("POST", "/api/seal/plain/verify"),
    ],
)
def test_a_seal_route_answers_422_and_creates_no_log(
    client: TestClient, home: Path, method: str, path: str
) -> None:
    answer = client.request(method, path, headers=HEADERS)
    assert answer.status_code == 422, answer.text
    assert MARK not in answer.text and str(home) not in answer.text
    assert not (home / "novaseal-merkle.db").exists()


@pytest.mark.parametrize("path", ["/api/seal/policy", "/api/seal/log/verify"])
def test_a_named_config_that_is_missing_is_not_no_config(
    client: TestClient, home: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    (home / "novaseal.yaml").unlink()
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(home / "nowhere.yaml"))
    answer = client.get(path, headers=HEADERS)
    assert answer.status_code == 422, answer.text
    assert str(home) not in answer.text
    assert not (home / "novaseal-merkle.db").exists()


def test_the_policy_route_works_without_a_config(client: TestClient, home: Path) -> None:
    (home / "novaseal.yaml").unlink()
    answer = client.get("/api/seal/policy", headers=HEADERS)
    assert (answer.status_code, answer.json()["configured"]) == (200, False)


def test_run_verify_says_what_was_not_checked(client: TestClient, home: Path) -> None:
    answer = client.post("/api/runs/plain/verify", headers=HEADERS)
    body = answer.json()
    assert body["sealed"] is False
    assert body["sealed_manifest_digest_status"] == "removal_not_checked"
    assert CONFIG_NOT_USABLE in body["message"]
    assert MARK not in answer.text and str(home) not in answer.text


def test_an_export_refusal_names_no_path(home: Path) -> None:
    refusal = CapsuleSealInvalidError(
        home / "runs" / "plain", "seal_config_unusable", f"{home}/novaseal.yaml is not valid YAML"
    )
    with pytest.raises(HTTPException) as caught:
        client_error_text(refusal, where="export")
    assert caught.value.status_code == 409
    assert "could not be checked" in caught.value.detail
    assert str(home) not in caught.value.detail


def test_the_team_server_reads_no_other_policy_store(home: Path) -> None:
    with pytest.raises(ValidationError) as caught:
        _merkle_db_path()
    assert str(home) not in str(caught.value) and MARK not in str(caught.value)
