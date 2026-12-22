"""A running server must not gain a second organization it would refuse to restart with.

``check_multi_org_shared_store`` refuses to START with more than one organization unless
``i_accept_shared_capsule_store`` is set (the capsule store is not partitioned by
organization). ``POST /v0/orgs`` must apply the same rule while running.
"""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402

BODY = {"slug": "other", "name": "Other"}


def _config(tmp_path: Path, **kwargs: object) -> ServerConfig:
    return ServerConfig(
        db_path=str(tmp_path / "registry.db"),
        capsule_dir=str(tmp_path / "capsules"),
        insecure_no_auth=True,
        **kwargs,  # type: ignore[arg-type]
    )


def test_a_second_organization_is_refused_without_the_acknowledgement(tmp_path: Path) -> None:
    with TestClient(create_app(_config(tmp_path)), raise_server_exceptions=False) as client:
        before = client.get("/v0/orgs").json()["orgs"]
        assert len(before) == 1  # the default organization

        answer = client.post("/v0/orgs", json=BODY)

        assert answer.status_code == 409, answer.text
        error = answer.json()["error"]
        assert error["code"] == "shared_capsule_store_not_acknowledged"
        assert "--i-accept-shared-capsule-store" in error["message"]
        assert "design/" not in error["message"]  # no private path in an API answer
        assert client.get("/v0/orgs").json()["orgs"] == before


def test_the_refusal_leaves_a_server_that_still_restarts(tmp_path: Path) -> None:
    config = _config(tmp_path)
    with TestClient(create_app(config), raise_server_exceptions=False) as client:
        assert client.post("/v0/orgs", json=BODY).status_code == 409

    with TestClient(create_app(config), raise_server_exceptions=False) as again:
        assert len(again.get("/v0/orgs").json()["orgs"]) == 1


def test_a_second_organization_is_created_with_the_acknowledgement(tmp_path: Path) -> None:
    config = _config(tmp_path, i_accept_shared_capsule_store=True)
    with TestClient(create_app(config), raise_server_exceptions=False) as client:
        answer = client.post("/v0/orgs", json=BODY)

        assert answer.status_code == 201, answer.text
        assert {o["slug"] for o in client.get("/v0/orgs").json()["orgs"]} >= {"other"}


def test_the_acknowledged_server_restarts_with_both_organizations(tmp_path: Path) -> None:
    config = _config(tmp_path, i_accept_shared_capsule_store=True)
    with TestClient(create_app(config), raise_server_exceptions=False) as client:
        assert client.post("/v0/orgs", json=BODY).status_code == 201

    with TestClient(create_app(config), raise_server_exceptions=False) as again:
        assert len(again.get("/v0/orgs").json()["orgs"]) == 2


def test_a_duplicate_slug_is_still_a_slug_conflict_with_the_acknowledgement(tmp_path: Path) -> None:
    config = _config(tmp_path, i_accept_shared_capsule_store=True)
    with TestClient(create_app(config), raise_server_exceptions=False) as client:
        assert client.post("/v0/orgs", json=BODY).status_code == 201

        again = client.post("/v0/orgs", json=BODY)

        assert again.status_code == 409
        assert again.json()["error"]["code"] != "shared_capsule_store_not_acknowledged"
