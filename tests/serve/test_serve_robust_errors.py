"""Bad or damaged input gets a 4xx that says so, never a 500."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from novafabric.serve.app import create_app

_RUN = "01HX0000000000000000000000"
_AUTH = {"Authorization": "Bearer t", "content-type": "application/json"}


def _client(root: Path, manifest: bytes = b"run_id: " + _RUN.encode() + b"\n") -> TestClient:
    capsule = root / "capsules" / _RUN
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_bytes(manifest)
    app = create_app(token="t", capsule_dir=root / "capsules", db_path=root / "r.db")
    return TestClient(app, base_url="http://127.0.0.1", raise_server_exceptions=False)


@pytest.mark.parametrize(
    "body",
    [
        b'{"a": 1e999}',
        b'{"a": [NaN, -Infinity]}',
        b'{"\\ud800": "\\udfff"}',
        b"[" * 990 + b"]" * 990,
    ],
    ids=["overflow", "non-finite", "lone-surrogate", "deep"],
)
def test_refused_body_that_cannot_be_repeated_is_422(tmp_path: Path, body: bytes) -> None:
    response = _client(tmp_path).post("/api/query", headers=_AUTH, content=body)
    assert response.status_code == 422, response.text[:200]
    assert response.json()["detail"]


def test_refused_body_is_still_repeated(tmp_path: Path) -> None:
    response = _client(tmp_path).post("/api/query", headers=_AUTH, content=b'{"a": 1.5}')
    assert response.status_code == 422
    assert response.json()["detail"][0]["input"] == {"a": 1.5}


@pytest.mark.parametrize(
    ("method", "path"),
    [("GET", f"/api/runs/{_RUN}/file/" + "a" * 5000), ("DELETE", "/api/views/" + "a" * 5000)],
    ids=["capsule-file", "saved-view"],
)
def test_name_too_long_for_the_filesystem_is_404(tmp_path: Path, method: str, path: str) -> None:
    response = _client(tmp_path).request(method, path, headers=_AUTH)
    assert response.status_code == 404, response.text[:200]


@pytest.mark.parametrize("manifest", [b"- a\n", b"{{{ : [\n"], ids=["list", "syntax"])
def test_forensics_timeline_of_a_damaged_manifest_is_422(
    tmp_path: Path, manifest: bytes
) -> None:
    response = _client(tmp_path, manifest).get(
        f"/api/runs/{_RUN}/forensics-timeline", headers=_AUTH
    )
    assert response.status_code == 422, response.text[:200]
    assert str(tmp_path) not in response.text


def test_forensics_timeline_of_a_readable_manifest_is_200(tmp_path: Path) -> None:
    response = _client(tmp_path).get(f"/api/runs/{_RUN}/forensics-timeline", headers=_AUTH)
    assert response.status_code == 200, response.text[:200]
