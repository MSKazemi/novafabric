"""Half a surrogate pair in a JSON body is refused, not answered with a 500."""

from __future__ import annotations

from pathlib import Path

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.serve.app import create_app  # noqa: E402

#: As a JSON body writes it.
_HALF = "\\ud800"


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    app = create_app(token="t", capsule_dir=tmp_path / "runs", db_path=tmp_path / "i.db")
    return TestClient(
        app,
        base_url="http://127.0.0.1",
        headers={"Authorization": "Bearer t"},
        raise_server_exceptions=False,
    )


@pytest.mark.parametrize(
    ("url", "body", "field"),
    [
        ("/api/assets", '{"spec_yaml": "H", "confirmed": true}', "spec_yaml"),
        ("/api/assets/a/1/promote", '{"to_status": "H", "confirmed": true}', "to_status"),
        (
            "/api/assets/a/1/promote",
            '{"to_status": "staging", "actor": "H", "confirmed": true}',
            "actor",
        ),
        ("/api/assets/a/rollback", '{"actor": "H", "confirmed": true}', "actor"),
        ("/api/assets/a/rollback", '{"reason": "H", "confirmed": true}', "reason"),
        ("/api/assets/x/approve", '{"role": "H", "confirmed": true}', "role"),
        ("/api/assets/x/approve", '{"role": "r", "actor": "H", "confirmed": true}', "actor"),
        ("/api/assets/x/approve", '{"role": "r", "note": "H", "confirmed": true}', "note"),
        (
            "/api/compliance/erasure/request",
            '{"subject_id": "H", "confirmed": true}',
            "subject_id",
        ),
        (
            "/api/compliance/erasure/request",
            '{"subject_id": "a", "reason": "H", "confirmed": true}',
            "reason",
        ),
        (
            "/api/compliance/erasure/request",
            '{"subject_id": "a", "capsule_ids": ["H"], "confirmed": true}',
            "capsule_ids",
        ),
    ],
)
def test_text_with_no_utf8_form_is_refused_by_field_name(
    client: TestClient, url: str, body: str, field: str
) -> None:
    resp = client.post(
        url,
        content=body.replace('"H"', f'"{_HALF}"'),
        headers={"content-type": "application/json"},
    )

    assert resp.status_code == 422
    assert resp.json()["detail"] == f"{field} is not valid Unicode text"
