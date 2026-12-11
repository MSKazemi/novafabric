"""``/v0/seal/{id}/verify`` reports no check as passed when a bypass skipped them."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from fastapi.testclient import TestClient

from novafabric.promote.verifier import VerifyResult
from novafabric.server.app import create_app
from novafabric.server.config import ServerConfig


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    # ADR-0184: anonymous access requires the explicit insecure opt-out.
    cfg = ServerConfig(db_path=str(tmp_path / "test.db"), insecure_no_auth=True)
    return TestClient(create_app(cfg), raise_server_exceptions=False)


def _verify(client: TestClient, result: VerifyResult) -> dict[str, Any]:
    with (
        patch("novafabric.server.routes.seal.verify_sod", return_value=result),
        patch("novafabric.server.routes.seal.PolicyStore"),
        patch("novafabric.server.routes.seal.PromoteBundleStore"),
    ):
        response = client.post("/v0/seal/cap-1/verify")
    assert response.status_code == 200
    body: dict[str, Any] = response.json()
    return body


def test_a_bypass_reports_no_passed_checks(client: TestClient) -> None:
    body = _verify(
        client,
        VerifyResult(
            passed=True, exit_code=0, message="bypass active until later", bypass_used=True
        ),
    )

    assert body["passed"] is True
    assert body["message"] == "bypass active until later"
    assert body["check_results"] == []


def test_a_verified_chain_still_reports_all_five(client: TestClient) -> None:
    body = _verify(client, VerifyResult(passed=True, exit_code=0, message="ok"))

    assert [c["passed"] for c in body["check_results"]] == [True] * 5


def test_a_failed_check_is_still_named(client: TestClient) -> None:
    body = _verify(client, VerifyResult(passed=False, exit_code=6, message="self-approval"))

    assert body["check_results"][-1] == {
        "check": 4,
        "name": "No self-approval",
        "passed": False,
        "message": "self-approval",
    }
