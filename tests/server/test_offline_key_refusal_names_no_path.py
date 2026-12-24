"""A server that cannot read its offline key says so without naming the file.

The refusal goes to a caller who is not signed in: any ``Bearer a.b.c`` reaches it.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402
from novafabric.server.offline_tokens import (  # noqa: E402
    generate_keypair,
    issue_token,
    revoke_token,
)


def _remove_the_key(key: Path) -> None:
    key.unlink()
    key.with_suffix(".pub").unlink()


def _damage_the_key(key: Path) -> None:
    key.with_suffix(".pub").write_text(f"not a key, from {key}")


def _use_a_key_of_another_type(key: Path) -> None:
    from cryptography.hazmat.primitives import serialization
    from cryptography.hazmat.primitives.asymmetric import ec

    key.with_suffix(".pub").write_bytes(
        ec.generate_private_key(ec.SECP256R1())
        .public_key()
        .public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    )


def _seal_the_folder(key: Path) -> None:
    (key.parent / "capsule.yaml").write_text("run_id: x\n")
    (key.parent / ".seal").mkdir()
    (key.parent / ".seal" / "manifest.dsse").write_text("{}")


def _get(key: Path, tmp_path: Path, token: str) -> tuple[int, str]:
    config = ServerConfig(
        db_path=str(tmp_path / "registry.db"),
        local_token="local-admin-token-for-tests-0123456789",
        offline_key_path=str(key),
    )
    client = TestClient(create_app(config), raise_server_exceptions=False)
    res = client.get("/v0/capsules", headers={"Authorization": f"Bearer {token}"})
    return res.status_code, res.text


@pytest.fixture
def key(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(tmp_path / "capsules"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    path = tmp_path / "keys" / "offline-key.pem"
    generate_keypair(path)
    return path


@pytest.mark.parametrize(
    "fault", [_remove_the_key, _damage_the_key, _use_a_key_of_another_type, _seal_the_folder]
)
def test_the_refusal_names_no_server_path(
    fault: Callable[[Path], None],
    key: Path,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    token = issue_token("ann", ["reader"], 1, key)
    fault(key)
    with caplog.at_level(logging.ERROR, logger="novafabric.server.auth"):
        status, text = _get(key, tmp_path, token)
    assert status == 401
    assert str(tmp_path) not in text
    assert "the server could not check it" in text
    assert "Offline token not checked" in caplog.text  # the operator is told
    assert str(key) in caplog.text  # and which file to look at


def test_a_refused_token_still_says_why(key: Path, tmp_path: Path) -> None:
    import jwt

    token = issue_token("ann", ["reader"], 1, key)
    assert _get(key, tmp_path, token)[0] == 200
    token_id = jwt.decode(token, options={"verify_signature": False})["jti"]
    revoke_token(token_id, key)
    status, text = _get(key, tmp_path, token)
    assert status == 401 and "has been revoked" in text
    status, text = _get(key, tmp_path, "a.b.c")
    assert status == 401 and "Invalid offline token" in text and "could not check" not in text
