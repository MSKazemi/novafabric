"""``POST /api/compliance/audit/bundle`` hands an auditor what ``nova audit bundle`` would.

The route used to answer ``ok`` with no word of a seal that fails verification.
"""

from __future__ import annotations

import base64
import io
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from novafabric.serve.app import create_app

from .test_uncovered_evidence import _capsule, _isolated, app, runner  # noqa: F401


def _post(capsule: Path) -> Any:
    client = TestClient(create_app(capsule_dir=capsule.parent, token="t"))
    return client.post(
        "/api/compliance/audit/bundle",
        headers={"host": "127.0.0.1:4321", "Authorization": "Bearer t"},
        json={"profile": "nist-ai-rmf"},
    )


def _members(response: Any) -> list[str]:
    raw = base64.b64decode(response.json()["content_base64"])
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        return zf.namelist()


def test_the_route_refuses_a_broken_seal_as_the_cli_does(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    capsule = _capsule(tmp_path, "covered")
    (capsule / "redaction-proof.json").write_text("{}")  # edited after sealing
    out = tmp_path / "cli.zip"
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(capsule.parent))
    cli = runner.invoke(app, ["audit", "bundle", "-o", str(out)])
    assert cli.exit_code != 0 and not out.exists()

    response = _post(capsule)

    assert response.status_code == 409, response.json()
    assert capsule.name in response.json()["detail"]
    assert "seal does not verify" in response.json()["detail"]
    assert str(tmp_path) not in response.json()["detail"]


def test_the_route_leaves_out_what_no_seal_covers(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, "covered")
    (capsule / "added-later.json").write_text("{}")
    response = _post(capsule)
    assert response.status_code == 200, response.json()
    members = _members(response)
    assert f"capsules/{capsule.name}/capsule.yaml" in members
    assert f"capsules/{capsule.name}/added-later.json" not in members
    assert len(members) == len(set(members))
    assert response.json()["findings"] == []
