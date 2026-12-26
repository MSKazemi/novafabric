"""The ``422`` answer is bounded, and unchanged for an ordinary mistake."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from cryptography.hazmat.primitives import serialization  # noqa: E402
from cryptography.hazmat.primitives.asymmetric import ec, ed25519  # noqa: E402
from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from pydantic import BaseModel  # noqa: E402

from novafabric.collector_app.app import create_collector_app  # noqa: E402
from novafabric.serve.app import create_app as create_serve_app  # noqa: E402
from novafabric.serve.validation_errors import install_bounded_validation_errors  # noqa: E402
from novafabric.server.app import create_app as create_server_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402

TOKEN = "token-" + "a" * 40
H = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
CEILING = 256 * 1024


class _Item(BaseModel):
    name: str
    size: int


class _Body(BaseModel):
    items: list[_Item] = []
    counts: dict[str, int] = {}


def _client(*, bounded: bool) -> TestClient:
    app = FastAPI()
    if bounded:
        install_bounded_validation_errors(app)

    @app.post("/x")
    async def _route(body: _Body) -> None:
        return None

    return TestClient(app)


@pytest.mark.parametrize(
    "payload",
    [
        {"items": [{"name": "a"}]},
        {"items": [{"name": 1, "size": "x"}], "counts": {"a": "b"}},
        {"items": "nope"},
    ],
)
def test_an_ordinary_mistake_is_answered_as_by_the_framework(payload: dict[str, Any]) -> None:
    ours = _client(bounded=True).post("/x", json=payload)
    theirs = _client(bounded=False).post("/x", json=payload)
    assert (ours.status_code, ours.content) == (theirs.status_code, theirs.content)


def test_many_errors_are_counted_rather_than_listed() -> None:
    body = _client(bounded=True).post("/x", json={"counts": {str(i): "x" for i in range(5000)}})
    assert body.status_code == 422
    assert len(body.json()["detail"]) == 100
    assert body.json()["errors_omitted"] == 4900
    assert len(body.content) < CEILING


@pytest.mark.parametrize(
    "payload",
    [
        {"items": "x" * 1_000_000},
        {"items": [["y" * 100] * 10_000]},
        {"counts": {"k" * 1_000_000: "x"}},
        {"items": [{"pad": "z" * 1_000_000}] * 3},
    ],
    ids=["long-string", "wide-list", "long-key", "missing-fields"],
)
def test_a_large_value_is_not_echoed(payload: dict[str, Any]) -> None:
    body = _client(bounded=True).post("/x", json=payload)
    assert body.status_code == 422
    assert len(body.content) < 16 * 1024
    assert body.json()["detail"][0]["type"]


_LONG_INT = int("9" * 4300)


@pytest.mark.parametrize(
    "payload",
    [
        {"items": [[_LONG_INT] * 220]},
        {"items": [{"deep": [[_LONG_INT]] * 200}]},
        {"items": "\x01" * 1900},
    ],
    ids=["large-numbers", "nested-large-numbers", "escaped-characters"],
)
def test_a_value_is_measured_as_it_would_be_written(payload: dict[str, Any]) -> None:
    body = _client(bounded=True).post("/x", json=payload)
    assert body.status_code == 422
    assert len(body.content) < 4 * 1024
    assert body.json()["detail"][0]["type"]


def test_the_largest_answer_is_bounded() -> None:
    worst = {f"{i:03d}" + "\x01" * 300: "\x01" * 330 for i in range(500)}
    body = _client(bounded=True).post("/x", json={"counts": worst})
    assert body.status_code == 422
    assert len(body.content) < CEILING * 2


def test_large_numbers_are_not_echoed_by_a_server_route(tmp_path: Path) -> None:
    cfg = ServerConfig(db_path=str(tmp_path / "s.db"))
    cfg.local_token = TOKEN
    client = TestClient(create_server_app(cfg))
    response = client.post("/v0/api-keys", json={"owner": [_LONG_INT] * 220}, headers=H)
    assert response.status_code == 422
    assert len(response.content) < 4 * 1024


def test_collector_events_stop_at_the_first_bad_item() -> None:
    client = TestClient(create_collector_app(), client=("127.0.0.1", 5000))
    response = client.post("/capsule", json={"capsule_id": "c", "events": [{}] * 1000}, headers=H)
    assert response.status_code == 422, response.text[:300]
    assert [e["loc"] for e in response.json()["detail"]] == [["body", "events", 0, "event_type"]]


def test_server_list_fields_stop_at_the_first_bad_item(tmp_path: Path) -> None:
    cfg = ServerConfig(db_path=str(tmp_path / "s.db"))
    cfg.local_token = TOKEN
    client = TestClient(create_server_app(cfg))
    response = client.post(
        "/v0/capsules/bulk-delete",
        content=json.dumps({"run_ids": [1] * 100_000}),
        headers={**H, "content-type": "application/json"},
    )
    assert response.status_code == 422
    assert len(response.content) < 1024
    assert [e["loc"] for e in response.json()["detail"]] == [["body", "run_ids", 0]]


@pytest.mark.parametrize("app_name", ["server", "serve", "collector"])
def test_every_app_bounds_its_answer(tmp_path: Path, app_name: str) -> None:
    if app_name == "server":
        cfg = ServerConfig(db_path=str(tmp_path / "s.db"))
        cfg.local_token = TOKEN
        client = TestClient(create_server_app(cfg))
        path, payload = "/v0/api-keys", {"owner": ["o" * 100] * 10_000}
    elif app_name == "serve":
        client = TestClient(
            create_serve_app(token=TOKEN, capsule_dir=tmp_path, db_path=tmp_path / "r.db")
        )
        path, payload = "/api/views", {"name": ["o" * 100] * 10_000}
    else:
        client = TestClient(create_collector_app(), client=("127.0.0.1", 5000))
        path, payload = "/capsule", {"events": [{"pad": "o" * 100}] * 10_000}
    response = client.post(path, json=payload, headers=H)
    assert response.status_code == 422, response.text[:300]
    assert len(response.content) < CEILING


def _private_key_forms() -> dict[str, str]:
    """One fresh Ed25519 private key, and an EC one, in the forms a person could paste."""
    key = ed25519.Ed25519PrivateKey.generate()
    seed = key.private_bytes(
        serialization.Encoding.Raw,
        serialization.PrivateFormat.Raw,
        serialization.NoEncryption(),
    )
    pkcs8 = key.private_bytes(
        serialization.Encoding.DER,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    )
    sec1 = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.DER,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption(),
    )
    return {
        "raw-base64": base64.b64encode(seed).decode(),
        "raw-hex": seed.hex(),
        "pkcs8-base64": base64.b64encode(pkcs8).decode(),
        "pkcs8-hex": pkcs8.hex(),
        "sec1-base64": base64.b64encode(sec1).decode(),
        "jwk-text": json.dumps(_jwk(seed)),
        "openssh-hex": _openssh_hex(key),
        "body-as-text": json.dumps({"private_key": base64.b64encode(pkcs8).decode()}),
    }


def _openssh_hex(key: ed25519.Ed25519PrivateKey) -> str:
    armoured = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.OpenSSH,
        serialization.NoEncryption(),
    )
    return base64.b64decode(b"".join(armoured.splitlines()[1:-1])).hex()


def _secret_part(secret: str) -> str:
    """What must not come back: of JSON text, its key (the quotes of JSON text are escaped)."""
    if not secret.startswith("{"):
        return secret
    body = json.loads(secret)
    return str(body.get("d") or body["private_key"])


def _jwk(seed: bytes) -> dict[str, str]:
    d = base64.urlsafe_b64encode(seed).decode().rstrip("=")
    return {"kty": "OKP", "crv": "Ed25519", "x": "x" * 43, "d": d}


def _card_verify(tmp_path: Path, payload: Any) -> Any:
    app = create_serve_app(
        token=TOKEN,
        capsule_dir=tmp_path,
        db_path=tmp_path / "r.db",
        console_read_enabled=True,
    )
    return TestClient(app).post("/api/console/read/eval-card-verify", json=payload, headers=H)


@pytest.mark.parametrize(
    "form", ["raw-base64", "raw-hex", "pkcs8-base64", "pkcs8-hex", "sec1-base64", "jwk-text"]
)
def test_a_private_key_pasted_where_a_public_one_is_asked_is_not_echoed(
    tmp_path: Path, form: str
) -> None:
    secret = _private_key_forms()[form]
    response = _card_verify(tmp_path, {"ref": "help@1.0.0", "trusted_key": secret})
    assert response.status_code == 422, response.text[:300]
    assert _secret_part(secret) not in response.text
    error = response.json()["detail"][0]
    assert error["loc"] == ["body", "trusted_key"]
    assert error["msg"]


@pytest.mark.parametrize("shape", ["object-in-the-field", "whole-body", "beside-a-missing-field"])
def test_a_private_key_is_not_echoed_wherever_the_request_puts_it(
    tmp_path: Path, shape: str
) -> None:
    seed = bytes(range(32))
    jwk = _jwk(seed)
    payload: Any = {
        "object-in-the-field": {"ref": "help@1.0.0", "trusted_key": jwk},
        "whole-body": jwk,
        "beside-a-missing-field": {"trusted_key": base64.b64encode(seed).decode()},
    }[shape]
    response = _card_verify(tmp_path, payload)
    assert response.status_code == 422, response.text[:300]
    for secret in (jwk["d"], base64.b64encode(seed).decode()):
        assert secret not in response.text


@pytest.mark.parametrize(
    "form",
    ["pkcs8-base64", "pkcs8-hex", "sec1-base64", "jwk-text", "openssh-hex", "body-as-text"],
)
def test_a_recognisable_private_key_is_not_echoed_from_any_field(form: str) -> None:
    secret = _private_key_forms()[form]
    client = _client(bounded=True)
    for payload in ({"items": secret}, {"counts": {"a": secret}}):
        response = client.post("/x", json=payload)
        assert response.status_code == 422
        assert _secret_part(secret) not in response.text


def test_a_jwk_object_with_a_private_part_is_not_echoed_from_any_field() -> None:
    jwk = _jwk(bytes(range(32)))
    response = _client(bounded=True).post("/x", json={"items": [jwk]})
    assert response.status_code == 422
    assert jwk["d"] not in response.text


@pytest.mark.parametrize(
    "value",
    [
        "a" * 64,  # a sha256 digest
        "MCowBQYDK2VwAyEA" + "A" * 43 + "=",  # an Ed25519 public key
        "not a key at all, only a long enough sentence of ordinary words",
        json.dumps({"kty": "OKP", "crv": "Ed25519", "x": "x" * 43}),  # a public JWK
    ],
    ids=["digest", "public-key", "sentence", "public-jwk"],
)
def test_a_value_that_is_no_private_key_is_still_echoed(value: str) -> None:
    payload = {"counts": {"a": value}}
    ours = _client(bounded=True).post("/x", json=payload)
    theirs = _client(bounded=False).post("/x", json=payload)
    assert (ours.status_code, ours.content) == (theirs.status_code, theirs.content)
