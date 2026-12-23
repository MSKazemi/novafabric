"""The system card export returns the public key that checks the card, and only that.

The route signs with a server-held key and writes no card file, so the response is
all a caller has: the envelope, and the public half of the signing key. No private
key material may appear in it, on success or on any refusal or failure.
"""
from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.evidence.signing import generate_keypair
from novafabric.serve.app import create_app

TOKEN = "system-card-key-token"
HEADERS = {"host": "127.0.0.1:4321", "authorization": f"Bearer {TOKEN}"}
RUN = "01SYSTEMCARDKEYRUN00000000"


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    for name in ("NOVAFABRIC_SEAL_CONFIG", "NOVAFABRIC_SEAL_DB_PATH", "NOVAFABRIC_CAPSULE_DIR"):
        monkeypatch.delenv(name, raising=False)


def _client(tmp_path: Path) -> TestClient:
    (tmp_path / "runs").mkdir(exist_ok=True)
    return TestClient(
        create_app(token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "reg.db"),
        raise_server_exceptions=False,
    )


def _capsule(tmp_path: Path) -> Path:
    capsule = tmp_path / "runs" / RUN
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text(f"run_id: {RUN}\nmodel: m\n")
    return capsule


def _export(tmp_path: Path) -> Any:
    return _client(tmp_path).post(f"/api/runs/{RUN}/export-system-card", headers=HEADERS)


def _private_fragments(pem: bytes) -> list[str]:
    """Every string that would show *pem*, a private key, had leaked into a response."""
    body = [line for line in pem.decode().splitlines() if line and not line.startswith("-----")]
    fragments = ["PRIVATE KEY", *body]
    key = serialization.load_pem_private_key(pem, password=None)
    if isinstance(key, Ed25519PrivateKey):
        seed = key.private_bytes(
            serialization.Encoding.Raw,
            serialization.PrivateFormat.Raw,
            serialization.NoEncryption(),
        )
        fragments += [seed.hex(), base64.b64encode(seed).decode()]
    return fragments


def _assert_no_private_key(text: str, pem: bytes) -> None:
    for fragment in _private_fragments(pem):
        assert fragment not in text


def test_the_returned_key_verifies_the_returned_card(tmp_path: Path) -> None:
    _capsule(tmp_path)

    body = _export(tmp_path).json()

    public_pem = body["public_key_pem"]
    assert public_pem.startswith("-----BEGIN PUBLIC KEY-----\n")
    keyid = "sha256:" + hashlib.sha256(public_pem.encode()).hexdigest()
    assert body["sealed"]["signatures"][0]["keyid"] == keyid
    # The command the dashboard prints, on the two files it offers for download.
    card, key = tmp_path / "card.intoto.json", tmp_path / "card.pub.pem"
    card.write_text(json.dumps(body["sealed"], indent=2))
    key.write_text(public_pem)
    result = CliRunner().invoke(app, ["verify-envelope", str(card), "--key", str(key)])
    assert result.exit_code == 0, result.output


def test_a_signed_response_holds_no_private_key(tmp_path: Path) -> None:
    _capsule(tmp_path)

    response = _export(tmp_path)

    assert response.json()["ok"] is True, response.text
    _assert_no_private_key(response.text, (tmp_path / "home" / "keys" / "ed25519.pem").read_bytes())


def test_the_key_is_derived_from_the_signing_key_not_read_from_the_pub_file(
    tmp_path: Path,
) -> None:
    _capsule(tmp_path)
    private_path, public_path = generate_keypair(tmp_path / "home" / "keys")
    expected = public_path.read_text()
    # A private key sitting where the public half belongs must never be served.
    public_path.write_bytes(private_path.read_bytes())

    response = _export(tmp_path)

    assert response.json()["public_key_pem"] == expected
    _assert_no_private_key(response.text, private_path.read_bytes())


def test_an_unusable_signing_key_is_not_echoed(tmp_path: Path) -> None:
    _capsule(tmp_path)
    wrong = rsa.generate_private_key(public_exponent=65537, key_size=2048).private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    keys = tmp_path / "home" / "keys"
    keys.mkdir(parents=True)
    (keys / "ed25519.pem").write_bytes(wrong)

    response = _export(tmp_path)

    body = response.json()
    assert body["ok"] is False, response.text
    assert "public_key_pem" not in body
    _assert_no_private_key(response.text, wrong)


@pytest.mark.parametrize(
    ("name", "content"),
    [("eval_result.json", "not json"), (".seal/manifest.dsse", "{}")],
    ids=["unbuildable-card", "broken-seal"],
)
def test_a_refused_or_failed_export_holds_no_key(
    tmp_path: Path, name: str, content: str
) -> None:
    target = _capsule(tmp_path) / name
    target.parent.mkdir(exist_ok=True)
    target.write_text(content)
    private_path, _ = generate_keypair(tmp_path / "home" / "keys")

    response = _export(tmp_path)

    assert response.json().get("ok") is not True, response.text
    assert "public_key_pem" not in response.text
    assert "PUBLIC KEY" not in response.text
    _assert_no_private_key(response.text, private_path.read_bytes())
