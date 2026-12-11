"""A damaged ``manifest.dsse.tsr`` (or run envelope) is a failed timestamp, never a 500.

``verify_bundle_archive`` reports a damaged member as a problem, but the serve
layer's timestamp check read ``manifest.dsse.tsr`` and
``attestations/run.intoto.json`` a second time with no guard. A corrupt deflate
stream raised ``zlib.error`` out of :func:`verify_bundle_handle`, and the list
route's verdict cache caught neither that nor the ``RuntimeError`` an encrypted
member raises, so one such bundle in the evidence directory turned
``GET /api/evidence`` into a 500 for every bundle.
"""

from __future__ import annotations

import io
import json
import struct
import zipfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from novafabric.serve import evidence_verify

TOKEN = "evidence-damaged-token-0123456789"
AUTH_HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}

TSR = "manifest.dsse.tsr"
ENVELOPE = "attestations/run.intoto.json"


def _no_chain(token: bytes, data: bytes) -> bool | None:
    return None


def _corrupt_deflate(raw: bytes, member: str) -> bytes:
    """*raw* with *member*'s deflate stream starting with a reserved block type.

    The first compressed byte becomes ``0xFF`` (BFINAL=1, BTYPE=11), which zlib
    rejects with ``zlib.error: invalid block type`` before any CRC is compared.
    """
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        info = zf.getinfo(member)
    assert info.compress_type == zipfile.ZIP_DEFLATED
    offset = info.header_offset
    name_len, extra_len = struct.unpack("<HH", raw[offset + 26 : offset + 30])
    data_at = offset + 30 + name_len + extra_len
    patched = bytearray(raw)
    patched[data_at] = 0xFF
    return bytes(patched)


def _bundle(damaged: str) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("manifest.json", json.dumps({"artifacts": []}))
        zf.writestr(
            ENVELOPE,
            json.dumps({"payload": "e30=", "signatures": []}) * 40,
            compress_type=zipfile.ZIP_DEFLATED,
        )
        zf.writestr(TSR, b"\x30\x82" + b"\x01" * 2048, compress_type=zipfile.ZIP_DEFLATED)
    return _corrupt_deflate(buf.getvalue(), damaged)


@pytest.mark.parametrize("damaged", [TSR, ENVELOPE])
def test_a_damaged_member_is_a_failed_timestamp_not_an_exception(damaged: str) -> None:
    check = evidence_verify.verify_bundle_handle(
        io.BytesIO(_bundle(damaged)), trusted_public_pems=[], tsa_chain_check=_no_chain
    )

    assert check.timestamp_ok is False
    assert check.ok is False
    assert any("unreadable" in e for e in check.timestamp_errors), check.timestamp_errors


def test_the_verdict_cache_reports_a_damaged_token_as_unverified() -> None:
    cache = evidence_verify.BundleVerdictCache()

    verdict = cache.verdict(
        io.BytesIO(_bundle(TSR)), "damaged", trusted_public_pems=[], tsa_chain_check=_no_chain
    )

    assert verdict.verified is False


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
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
    (evidence / "damaged.zip").write_bytes(_bundle(TSR))
    runs = tmp_path / "runs"
    runs.mkdir()

    from novafabric.serve.app import create_app

    app = create_app(token=TOKEN, capsule_dir=runs, db_path=tmp_path / "r.db")
    return TestClient(app, raise_server_exceptions=False)


def test_the_list_route_still_answers_with_a_damaged_bundle_present(client: TestClient) -> None:
    r = client.get("/api/evidence", headers=AUTH_HEADERS)

    assert r.status_code == 200, r.text
    listed: dict[str, Any] = {b["bundle_id"]: b for b in r.json()["bundles"]}
    assert listed["damaged"]["verified"] is False


def test_the_verify_route_reports_the_damaged_token(client: TestClient) -> None:
    r = client.post("/api/evidence/damaged/verify", headers=AUTH_HEADERS)

    assert r.status_code == 200, r.text
    body = r.json()
    assert body["valid"] is False
    assert body["timestamp_ok"] is False
