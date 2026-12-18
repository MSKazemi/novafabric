"""An archive the server cannot open is a 422 that says ``valid: false``, never a 500."""

from __future__ import annotations

import io
import struct
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

TOKEN = "evidence-unreadable-token-0123456789"
AUTH_HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}


def _archive(damage: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("manifest.json", '{"artifacts": []}')
    raw = bytearray(buf.getvalue())
    central = raw.find(b"PK\x01\x02")
    if damage == "newer-version":
        struct.pack_into("<H", raw, central + 6, 100)
    else:  # the name claims UTF-8 and is not
        struct.pack_into("<H", raw, central + 8, 0x800)
        raw[central + 46] = 0xFF
    return bytes(raw)


@pytest.fixture(params=["newer-version", "not-utf8-name"])
def client(
    request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> TestClient:
    home = tmp_path / "home"
    home.mkdir()
    evidence = tmp_path / "evidence"
    evidence.mkdir()
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(home / "audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_EVIDENCE_DIR", str(evidence))
    for name in (
        "NOVAFABRIC_SEAL_CONFIG",
        "NOVAFABRIC_SEAL_DB_PATH",
        "NOVAFABRIC_CAPSULE_DIR",
        "NOVAFABRIC_EVIDENCE_TRUSTED_KEYS",
    ):
        monkeypatch.delenv(name, raising=False)
    (evidence / "unreadable.zip").write_bytes(_archive(request.param))
    runs = tmp_path / "runs"
    runs.mkdir()

    from novafabric.serve.app import create_app

    app = create_app(token=TOKEN, capsule_dir=runs, db_path=tmp_path / "r.db")
    return TestClient(app, raise_server_exceptions=False)


@pytest.mark.parametrize(
    ("method", "path"),
    [("POST", "/api/evidence/unreadable/verify"), ("GET", "/api/evidence/unreadable")],
)
def test_an_unreadable_archive_is_not_valid(client: TestClient, method: str, path: str) -> None:
    r = client.request(method, path, headers=AUTH_HEADERS)

    assert r.status_code == 422, r.text
    assert r.json()["valid"] is False
    assert "not a valid ZIP" in r.json()["detail"]


def test_the_list_route_still_answers(client: TestClient) -> None:
    r = client.get("/api/evidence", headers=AUTH_HEADERS)

    assert r.status_code == 200, r.text
    assert [b["verified"] for b in r.json()["bundles"]] == [False]


def test_an_encrypted_manifest_does_not_break_the_list(
    client: TestClient, tmp_path: Path
) -> None:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("manifest.json", '{"artifacts": []}')
    raw = bytearray(buf.getvalue())
    struct.pack_into("<H", raw, 6, 1)
    struct.pack_into("<H", raw, raw.find(b"PK\x01\x02") + 8, 1)
    (tmp_path / "evidence" / "unreadable.zip").write_bytes(bytes(raw))

    r = client.get("/api/evidence", headers=AUTH_HEADERS)

    assert r.status_code == 200, r.text
    assert [b["verified"] for b in r.json()["bundles"]] == [False]
