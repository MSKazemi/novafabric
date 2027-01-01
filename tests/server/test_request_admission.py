"""``nova server`` checks the credential first, and bounds what it reads.

Requests are driven as raw ASGI calls (``asgi_probe``), so a test can tell
whether the body was read at all.
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("fastapi")

from asgi_probe import Answer, send_request  # noqa: E402
from fastapi.routing import iter_route_contexts  # noqa: E402

from novafabric.server import deps  # noqa: E402
from novafabric.server.api_keys import create_key  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.config import ServerConfig  # noqa: E402
from novafabric.server.offline_tokens import generate_keypair, issue_token  # noqa: E402

TOKEN = "local-token-" + "a" * 32
SCIM_TOKEN = "scim-token-" + "b" * 32
MIB = 1024 * 1024
DEFAULT_CAP = 16 * MIB
#: Routes that take no credential by design; the size cap still applies to them.
PUBLIC_WRITES = {
    "/v0/auth/device/code",
    "/v0/auth/token",
    "/v0/auth/approve",
    "/v0/auth/saml/acs",
}
JSON = {"content-type": "application/json"}
BEARER = {"authorization": f"Bearer {TOKEN}", **JSON}


def _app(tmp_path: Path, **config: Any) -> Any:
    raw: dict[str, Any] = {"db_path": str(tmp_path / "server.db"), **config}
    cfg = ServerConfig.model_validate(raw)
    cfg.local_token = TOKEN
    cfg.scim_token = SCIM_TOKEN
    app = create_app(cfg)
    (tmp_path / "runs").mkdir(exist_ok=True)
    app.dependency_overrides[deps.get_capsule_dir] = lambda: tmp_path / "runs"
    return app


def _writes(app: Any) -> list[tuple[str, str]]:
    return [
        (method, context.path)
        for context in iter_route_contexts(app.routes)
        for method in sorted((context.methods or set()) - {"GET", "HEAD", "OPTIONS"})
    ]


def _concrete(path: str) -> str:
    return re.sub(r"\{[^}]+\}", "x", path)


def _error(answer: Answer) -> dict[str, Any]:
    return json.loads(answer.body)["error"]


@pytest.mark.parametrize("scim", [False, True])
def test_every_write_route_checks_the_credential_first(tmp_path: Path, scim: bool) -> None:
    app = _app(tmp_path, scim={"enabled": scim})
    routes = [(m, p) for m, p in _writes(app) if p not in PUBLIC_WRITES]
    assert len(routes) > 30
    for method, path in routes:
        answer = send_request(
            app, method, _concrete(path), chunks=[b"{not json"], headers=JSON
        )
        expected = 404 if path.startswith("/scim/") and not scim else 401
        assert (answer.status, answer.reads) == (expected, 0), f"{method} {path}"


@pytest.mark.parametrize(
    ("authorization", "status"),
    [("Bearer wrong", 401), ("Basic abc", 401), ("", 401)],
)
def test_a_bad_credential_is_answered_401(
    tmp_path: Path, authorization: str, status: int
) -> None:
    answer = send_request(
        _app(tmp_path),
        "POST",
        "/v0/capsules/bulk-delete",
        chunks=[b"{not json"],
        headers={**JSON, "authorization": authorization},
    )
    assert (answer.status, answer.reads) == (status, 0)
    assert _error(answer)["code"] == "unauthenticated"


def test_a_valid_request_is_served(tmp_path: Path) -> None:
    app = _app(tmp_path)
    answer = send_request(
        app,
        "POST",
        "/v0/capsules/bulk-delete",
        chunks=[b'{"run_ids": ["nope"], "dry_run": true}'],
        headers=BEARER,
    )
    assert answer.status == 200, answer.body
    assert json.loads(answer.body)["results"][0]["outcome"] == "not_found"


def test_a_role_refusal_is_unchanged(tmp_path: Path) -> None:
    app = _app(tmp_path)
    key, _ = create_key("r@example.com", ["reader"], actor="t", db_path=tmp_path / "server.db")
    answer = send_request(
        app,
        "POST",
        "/v0/capsules/bulk-delete",
        chunks=[b'{"run_ids": ["nope"]}'],
        headers={**JSON, "authorization": f"Bearer {key}"},
    )
    assert answer.status == 403, answer.body
    assert answer.reads == 0, "a refused role must not get its body read"


def test_a_declared_length_over_the_limit_is_answered_413(tmp_path: Path) -> None:
    answer = send_request(
        _app(tmp_path),
        "POST",
        "/v0/capsules/bulk-delete",
        chunks=[b"{}"],
        headers=BEARER,
        declared=DEFAULT_CAP + 1,
    )
    assert (answer.status, answer.reads) == (413, 0)
    assert _error(answer)["code"] == "payload_too_large"
    assert _error(answer)["details"]["limit_bytes"] == DEFAULT_CAP


def _endless(chunk: int = 64 * 1024) -> Iterator[bytes]:
    for _ in range(1024):
        yield b"a" * chunk


@pytest.mark.parametrize(
    ("method", "path", "headers", "config"),
    [
        ("POST", "/v0/capsules/bulk-delete", BEARER, {}),
        ("POST", "/v0/assets", BEARER, {}),
        ("POST", "/v0/auth/device/code", JSON, {"demo_device_grant": True}),
        (
            "POST",
            "/scim/v2/Users",
            {"authorization": f"Bearer {SCIM_TOKEN}", **JSON},
            {"scim": {"enabled": True}},
        ),
    ],
)
def test_a_body_with_no_declared_length_stops_at_the_cap(
    tmp_path: Path,
    method: str,
    path: str,
    headers: dict[str, str],
    config: dict[str, Any],
) -> None:
    app = _app(tmp_path, max_body_bytes=256 * 1024, **config)
    answer = send_request(app, method, path, chunks=_endless(), headers=headers, chunked=True)
    assert answer.status == 413, answer.body
    assert answer.bytes_read <= 256 * 1024 + 64 * 1024
    assert _error(answer)["code"] == "payload_too_large"


def test_a_body_at_the_cap_is_read(tmp_path: Path) -> None:
    body = b'{"run_ids": ["nope"], "dry_run": true}'
    app = _app(tmp_path, max_body_bytes=len(body))
    answer = send_request(
        app, "POST", "/v0/capsules/bulk-delete", chunks=[body], headers=BEARER
    )
    assert answer.status == 200, answer.body


def test_the_cap_has_an_environment_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_SERVER_MAX_BODY_BYTES", "1000")
    assert ServerConfig().max_body_bytes == 1000
    monkeypatch.setenv("NOVAFABRIC_SERVER_MAX_BODY_BYTES", "0")
    with pytest.raises(ValueError, match="max_body_bytes"):
        ServerConfig()


# ---------- capsule upload: its own cap (server.ingest.max_upload_bytes) ----------


def _capsule_zip(run_id: str, padding: int = 0) -> bytes:
    manifest = {
        "run_id": run_id,
        "schema_version": "0.4.0",
        "status": "success",
        "created_at": "2026-01-01T00:00:00Z",
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("capsule.yaml", yaml.safe_dump(manifest))
        if padding:
            zf.writestr("pad.bin", b"\0" * padding)
    return buf.getvalue()


def _multipart(data: bytes) -> tuple[bytes, dict[str, str]]:
    body = (
        b'--BB\r\nContent-Disposition: form-data; name="capsule"; filename="c.zip"\r\n'
        b"Content-Type: application/zip\r\n\r\n" + data + b"\r\n--BB--\r\n"
    )
    return body, {
        "content-type": "multipart/form-data; boundary=BB",
        "authorization": f"Bearer {TOKEN}",
    }


def test_an_upload_checks_the_credential_first(tmp_path: Path) -> None:
    body, headers = _multipart(_capsule_zip("run-a"))
    del headers["authorization"]
    answer = send_request(_app(tmp_path), "POST", "/v0/capsules", chunks=[body], headers=headers)
    assert (answer.status, answer.reads) == (401, 0)


@pytest.mark.parametrize("chunked", [False, True])
def test_an_upload_is_bounded_by_its_own_cap_not_the_general_one(
    tmp_path: Path, chunked: bool
) -> None:
    app = _app(tmp_path, max_body_bytes=1024, ingest={"max_upload_bytes": 8 * MIB})
    body, headers = _multipart(_capsule_zip(f"run-ok-{int(chunked)}", padding=2 * MIB))
    answer = send_request(
        app, "POST", "/v0/capsules", chunks=[body], headers=headers, chunked=chunked
    )
    assert answer.status == 201, answer.body


def test_a_declared_upload_length_over_its_limit_is_answered_413(tmp_path: Path) -> None:
    app = _app(tmp_path, ingest={"max_upload_bytes": 64 * 1024})
    body, headers = _multipart(_capsule_zip("run-big", padding=MIB))
    answer = send_request(app, "POST", "/v0/capsules", chunks=[body], headers=headers)
    assert (answer.status, answer.reads) == (413, 0)
    assert _error(answer)["code"] == "payload_too_large"
    assert _error(answer)["details"] == {"limit_bytes": 65536, "received_bytes": len(body)}


def test_a_chunked_upload_stops_at_its_limit(tmp_path: Path) -> None:
    limit = 256 * 1024
    app = _app(tmp_path, ingest={"max_upload_bytes": limit})
    body, headers = _multipart(b"\0" * (32 * MIB))
    pieces = [body[i : i + 64 * 1024] for i in range(0, len(body), 64 * 1024)]
    answer = send_request(
        app, "POST", "/v0/capsules", chunks=pieces, headers=headers, chunked=True
    )
    assert answer.status == 413, answer.body
    assert _error(answer)["details"]["limit_bytes"] == limit
    assert answer.bytes_read <= limit + 2 * MIB
    assert not list((tmp_path / "runs").glob("*/capsule.yaml"))


def test_a_413_names_the_setting_that_holds_the_limit(tmp_path: Path) -> None:
    ordinary = "server.max_body_bytes (env NOVAFABRIC_SERVER_MAX_BODY_BYTES)"
    upload = (
        "server.ingest.max_upload_bytes (env NOVAFABRIC_SERVER_INGEST_MAX_UPLOAD_BYTES)"
    )
    app = _app(tmp_path, max_body_bytes=1024, ingest={"max_upload_bytes": 64 * 1024})
    bulk = "/v0/capsules/bulk-delete"

    declared = send_request(app, "POST", bulk, chunks=[b"{}"], headers=BEARER, declared=2048)
    streamed = send_request(
        app, "POST", bulk, chunks=[b"a" * 512] * 8, headers=BEARER, chunked=True
    )
    body, headers = _multipart(b"\0" * (2 * MIB))
    pieces = [body[i : i + 32 * 1024] for i in range(0, len(body), 32 * 1024)]
    streamed_upload = send_request(
        app, "POST", "/v0/capsules", chunks=pieces, headers=headers, chunked=True
    )

    for answer, setting in ((declared, ordinary), (streamed, ordinary), (streamed_upload, upload)):
        assert answer.status == 413, answer.body
        error = _error(answer)
        limit = error["details"]["limit_bytes"]
        assert error["message"].startswith(f"request body exceeds {limit} bytes")
        assert setting in error["message"]


def test_a_disabled_upload_cap_still_checks_the_caller_first(tmp_path: Path) -> None:
    app = _app(tmp_path, max_body_bytes=1024, ingest={"max_upload_bytes": 0})
    body, headers = _multipart(_capsule_zip("run-nocap", padding=2 * MIB))
    answer = send_request(app, "POST", "/v0/capsules", chunks=[body], headers=headers)
    assert answer.status == 201, answer.body
    del headers["authorization"]
    answer = send_request(app, "POST", "/v0/capsules", chunks=[body], headers=headers)
    assert (answer.status, answer.reads) == (401, 0)


def _sample(app: Any, name: str, **labels: str) -> float:
    return app.state.http_metrics.registry.get_sample_value(name, {"app": "server", **labels}) or 0.0


def _requests(app: Any, route: str, status: int, method: str = "POST") -> float:
    return _sample(
        app, "nova_http_requests_total", route=route, method=method, status=str(status)
    )


def test_an_early_refusal_is_counted_under_its_route(tmp_path: Path) -> None:
    pytest.importorskip("prometheus_client")
    app = _app(tmp_path, ingest={"max_upload_bytes": 1024})
    data, headers = _multipart(b"x" * 16)

    anonymous = {"content-type": headers["content-type"]}
    send_request(app, "POST", "/v0/capsules", chunks=[data], headers=anonymous)
    send_request(
        app, "POST", "/v0/capsules", headers=headers, declared=10 * MIB
    )
    send_request(app, "POST", "/v0/assets", headers=BEARER, declared=DEFAULT_CAP + 1)
    send_request(app, "PUT", "/v0/auth/token", headers=JSON, declared=DEFAULT_CAP + 1)

    assert _requests(app, "/v0/capsules", 401) == 1
    assert _requests(app, "/v0/capsules", 413) == 1
    assert _requests(app, "/v0/assets", 413) == 1
    assert (
        _sample(app, "nova_ingest_events_total", encoding="zip", outcome="rejected") == 2
    )
    # A method the path does not serve matches no route.
    assert _requests(app, "unmatched", 413, "PUT") == 1


def test_a_declared_length_over_the_limit_on_a_read_is_counted_under_its_route(tmp_path: Path) -> None:
    pytest.importorskip("prometheus_client")
    app = _app(tmp_path)

    answer = send_request(app, "GET", "/v0/assets", headers=BEARER, declared=DEFAULT_CAP + 1)

    assert answer.status == 413
    assert _requests(app, "/v0/assets", 413, "GET") == 1


def _offline(tmp_path: Path, name: str) -> tuple[Path, str]:
    key = tmp_path / name / "offline-key.pem"
    generate_keypair(key)
    return key, issue_token("ci-bot", ["admin"], 1, key)


OIDC = {"issuer_url": "https://idp.example.com", "audience": "nova"}


@pytest.mark.parametrize("authorization", [None, "Bearer not-a-jwt"])
def test_with_oidc_every_write_route_checks_the_credential_first(
    tmp_path: Path, authorization: str | None
) -> None:
    app = _app(tmp_path, oidc=OIDC)
    headers = {**JSON, **({"authorization": authorization} if authorization else {})}
    routes = [
        (m, p) for m, p in _writes(app) if p not in PUBLIC_WRITES and not p.startswith("/scim/")
    ]
    for method, path in routes:
        answer = send_request(
            app, method, _concrete(path), chunks=[b"{not json"], headers=headers
        )
        assert (answer.status, answer.reads) == (401, 0), f"{method} {path}"


@pytest.mark.parametrize("oidc", [False, True])
def test_an_offline_token_is_served_and_a_forged_one_is_refused(
    tmp_path: Path, oidc: bool
) -> None:
    key, token = _offline(tmp_path, "keys")
    _, forged = _offline(tmp_path, "other")
    app = _app(tmp_path, offline_key_path=str(key), **({"oidc": OIDC} if oidc else {}))
    body = json.dumps({"run_ids": ["x"], "dry_run": True}).encode()

    served = send_request(
        app,
        "POST",
        "/v0/capsules/bulk-delete",
        chunks=[body],
        headers={"authorization": f"Bearer {token}", **JSON},
    )
    refused = send_request(
        app,
        "POST",
        "/v0/capsules/bulk-delete",
        chunks=[body],
        headers={"authorization": f"Bearer {forged}", **JSON},
    )

    assert served.status == 200, served.body
    assert (refused.status, refused.reads) == (401, 0)


def test_without_authentication_the_cap_still_applies(tmp_path: Path) -> None:
    app = _app(tmp_path, insecure_no_auth=True, max_body_bytes=4096)
    body = json.dumps({"run_ids": ["x"], "dry_run": True}).encode()
    path = "/v0/capsules/bulk-delete"

    served = send_request(app, "POST", path, chunks=[body], headers=JSON)
    declared = send_request(app, "POST", path, headers=JSON, declared=4097)
    chunked = send_request(app, "POST", path, chunks=_endless(1024), headers=JSON, chunked=True)

    assert served.status == 200, served.body
    assert (declared.status, declared.reads) == (413, 0)
    assert chunked.status == 413
    assert chunked.bytes_read <= 4096 + 1024


@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("POST", "/scim/v2/Users"),
        ("PATCH", "/scim/v2/Users/{user}"),
        ("POST", "/scim/v2/Groups"),
        ("PATCH", "/scim/v2/Groups/{group}"),
        ("PUT", "/scim/v2/Groups/{group}"),
    ],
)
def test_every_scim_body_answers_413_when_it_passes_the_cap(
    tmp_path: Path, method: str, path: str
) -> None:
    app = _app(tmp_path, scim={"enabled": True}, max_body_bytes=4096)
    headers = {"authorization": f"Bearer {SCIM_TOKEN}", **JSON}

    def created(kind: str, payload: dict[str, str]) -> str:
        document = {"schemas": [f"urn:ietf:params:scim:schemas:core:2.0:{kind[:-1]}"], **payload}
        answer = send_request(
            app,
            "POST",
            f"/scim/v2/{kind}",
            chunks=[json.dumps(document).encode()],
            headers=headers,
        )
        assert answer.status == 201, answer.body
        return json.loads(answer.body)["id"]

    target = path.format(
        user=created("Users", {"userName": "u@example.com"}),
        group=created("Groups", {"displayName": "g"}),
    )

    answer = send_request(
        app, method, target, chunks=_endless(1024), headers=headers, chunked=True
    )

    assert answer.status == 413, answer.body
    assert answer.bytes_read <= 4096 + 1024


@pytest.mark.parametrize("chunked", [False, True])
def test_the_saml_assertion_consumer_is_bounded(tmp_path: Path, chunked: bool) -> None:
    pytest.importorskip("signxml")
    from test_saml_acs_flow import _config, _idp_keypair

    _, cert = _idp_keypair()
    cert_path = tmp_path / "idp.pem"
    cert_path.write_bytes(cert)
    app = _app(tmp_path, saml=_config(cert_path, experimental=True), max_body_bytes=4096)
    headers = {"content-type": "application/x-www-form-urlencoded"}

    def form() -> Iterator[bytes]:
        yield b"SAMLResponse="
        yield from _endless(1024)

    if chunked:
        answer = send_request(
            app, "POST", "/v0/auth/saml/acs", chunks=form(), headers=headers, chunked=True
        )
        assert answer.bytes_read <= 4096 + 1024
    else:
        answer = send_request(app, "POST", "/v0/auth/saml/acs", headers=headers, declared=4097)
        assert answer.reads == 0
    assert answer.status == 413, answer.body
