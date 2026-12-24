"""``GET /api/seal/policy`` and ``GET /v0/seal/policy`` with a stored policy they cannot read.

The store holds whatever was put in it. What is not a policy is refused with fixed text,
never a 500, and the reason goes to the server log.
"""

from __future__ import annotations

import base64
import json
import logging
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.promote.policy_store import PolicyStore  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402
from novafabric.server.app import create_app as create_server_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402
from novafabric.trust.novaseal.config import resolve_merkle_db_path  # noqa: E402

TOKEN = "seal-policy-token"
HEADERS = {"host": "127.0.0.1:4321", "authorization": f"Bearer {TOKEN}"}
STORED = "STORED-CONTENT"
SURFACES = ["serve", "server"]


def _nested(depth: int) -> str:
    return '{"a":' + "[" * depth + "]" * depth + "}"


def _envelope(payload: object) -> str:
    if isinstance(payload, bytes):
        payload = base64.urlsafe_b64encode(payload).decode()
    return json.dumps({"payloadType": STORED, "payload": payload})


def _get(tmp_path: Path, surface: str, monkeypatch: pytest.MonkeyPatch, stored: str) -> Any:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    db = resolve_merkle_db_path()
    db.parent.mkdir(parents=True, exist_ok=True)
    policies = PolicyStore(db)
    policies.put(stored)
    policies.close()
    if surface == "serve":
        app = create_app(token=TOKEN, capsule_dir=tmp_path, db_path=tmp_path / "r.db")
        return TestClient(app, raise_server_exceptions=False).get(
            "/api/seal/policy", headers=HEADERS
        )
    app = create_server_app(
        ServerConfig(db_path=str(tmp_path / "server.db"), insecure_no_auth=True)
    )
    return TestClient(app, raise_server_exceptions=False).get("/v0/seal/policy")


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize(
    "stored",
    [
        "",
        STORED,
        "null",
        "5",
        f'["{STORED}"]',
        '"payloadType payload"',
        _nested(300),  # read, but too deep to answer
        _nested(100_000),
        '{"a": "\\ud800"}',
        '{"\\ud800": 1}',
        _envelope(None),
        _envelope([STORED]),
        _envelope("A"),
        _envelope("\u00e9!"),
        _envelope(STORED.encode()),
        _envelope(b"\xff"),
        _envelope(b"[]"),
    ],
)
def test_a_stored_policy_that_is_no_policy_is_422(
    surface: str,
    stored: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        response = _get(tmp_path, surface, monkeypatch, stored)
    assert response.status_code == 422, response.text
    assert "the stored promotion policy cannot be read" in response.text
    assert STORED not in response.text and str(tmp_path) not in response.text
    ref = response.text.split("error ref ", 1)[1].split(")", 1)[0]
    assert any(ref in record.getMessage() for record in caplog.records)


@pytest.mark.parametrize("surface", SURFACES)
@pytest.mark.parametrize("wrap", [json.dumps, lambda p: _envelope(json.dumps(p).encode())])
def test_a_policy_is_answered_even_when_verification_would_refuse_it(
    surface: str, wrap: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The route shows what is stored; it does not judge it."""
    policy = {"proposer_key_ids": ["alice"], "rules": [{"unknown": True}]}
    response = _get(tmp_path, surface, monkeypatch, wrap(policy))
    assert response.status_code == 200, response.text
    assert response.json()["predicate"] == policy and response.json()["version"] == 1
