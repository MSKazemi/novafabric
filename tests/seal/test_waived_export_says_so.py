"""A waived export over HTTP says what the seal does not cover, as the CLI does."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from .test_uncovered_evidence import _capsule, _isolated  # noqa: F401

_SAID = "LLM02 skipped (unsafe): redaction proof is not covered by the seal"


def _dashboard(capsule: Path, body: dict[str, Any]) -> Any:
    from novafabric.serve.app import create_app

    client = TestClient(create_app(capsule_dir=capsule.parent, token="t"))
    return client.post(
        f"/api/evidence/{capsule.name}",
        headers={"host": "127.0.0.1:4321", "Authorization": "Bearer t"},
        json={"confirmed": True, **body},
    )


def _server(capsule: Path, body: dict[str, Any]) -> Any:
    from novafabric.server import deps
    from novafabric.server.app import create_app
    from novafabric.server.config import ServerConfig

    cfg = ServerConfig(db_path=str(capsule.parent / "server.db"), insecure_no_auth=True)
    server = create_app(cfg)
    server.dependency_overrides[deps.get_capsule_dir] = lambda: capsule.parent
    return TestClient(server).post("/v0/evidence", json={"run_id": capsule.name, **body})


_CREATED = {_dashboard: 200, _server: 202}


@pytest.mark.parametrize("post", [_dashboard, _server], ids=["dashboard", "server"])
def test_a_waived_export_names_the_uncovered_proof(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, post: Any
) -> None:
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_DIR", str(tmp_path / "evidence"))
    response = post(_capsule(tmp_path, "unnamed"), {"allow_unsafe_skips": True})
    assert response.status_code == _CREATED[post], response.text
    assert any(_SAID in note for note in response.json()["seal_notes"])


@pytest.mark.parametrize("post", [_dashboard, _server], ids=["dashboard", "server"])
def test_an_export_of_a_covered_proof_has_no_note(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, post: Any
) -> None:
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_DIR", str(tmp_path / "evidence"))
    response = post(_capsule(tmp_path, "covered"), {})
    assert response.status_code == _CREATED[post], response.text
    assert response.json()["seal_notes"] == []
