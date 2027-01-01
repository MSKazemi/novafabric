"""`nova server revoke-token --server URL` revokes in a server's registry (A13, step 3).

Without ``--server`` the command marks ``<key-stem>-tokens.db`` beside the key,
which a ``.pub``-only server never reads. With it, the command calls
``POST /v0/admin/offline-tokens/{jti}/revoke``. These tests drive the real
server app through a TestClient standing in for ``httpx.post``, and pin the
exit codes: 0 revoked or already revoked, 1 refused or unreachable, 2 usage.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("jwt")
pytest.importorskip("fastapi")

import httpx  # noqa: E402
import jwt  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

import novafabric.server.auth as auth_mod  # noqa: E402
from novafabric.cli.main import app  # noqa: E402
from novafabric.serve import audit as audit_mod  # noqa: E402
from novafabric.server.app import create_app  # noqa: E402
from novafabric.server.auth import JwksCache  # noqa: E402
from novafabric.server.config import OidcConfig, ServerConfig  # noqa: E402
from novafabric.server.offline_tokens import generate_keypair, issue_token  # noqa: E402

runner = CliRunner()

_BASE = "http://nova.test"


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(JwksCache, "_fetch", lambda self: None)
    monkeypatch.setattr(auth_mod, "_jwks_cache", None)
    monkeypatch.delenv("NOVA_ADMIN_TOKEN", raising=False)
    monkeypatch.delenv("FORCE_COLOR", raising=False)
    # Never fall back to the developer's real `nova login` credentials.
    monkeypatch.setattr("novafabric.cli.login.get_token", lambda url: None)


@pytest.fixture
def audit_calls(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    calls: list[dict[str, Any]] = []

    def _record(**kwargs: Any) -> dict[str, Any]:
        calls.append(kwargs)
        return kwargs

    monkeypatch.setattr(audit_mod, "append", _record)
    return calls


class _Server:
    """A ``.pub``-only server plus an issuer key, wired behind ``httpx.post``."""

    def __init__(self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.key = tmp_path / "issuer" / "offline-key.pem"
        generate_keypair(self.key)
        pub = tmp_path / "server-keys" / "offline-key.pub"
        pub.parent.mkdir(parents=True)
        pub.write_bytes(self.key.with_suffix(".pub").read_bytes())
        cfg = ServerConfig(
            db_path=str(tmp_path / "registry.db"),
            oidc=OidcConfig(),
            offline_key_path=str(pub),
        )
        self.client = TestClient(create_app(cfg), raise_server_exceptions=False)
        self.posts: list[dict[str, Any]] = []

        def _post(
            url: str, headers: dict[str, str], json: Any, timeout: float
        ) -> httpx.Response:
            self.posts.append({"url": url, "headers": dict(headers), "json": json})
            assert url.startswith(_BASE)
            return self.client.post(url[len(_BASE):], headers=headers, json=json)

        monkeypatch.setattr(httpx, "post", _post)

    def token(self, subject: str, roles: list[str]) -> str:
        return issue_token(subject, roles, 1, self.key)

    def status(self, token: str) -> int:
        resp = self.client.get("/v0/assets", headers={"Authorization": f"Bearer {token}"})
        return resp.status_code


def _jti(token: str) -> str:
    return str(jwt.decode(token, options={"verify_signature": False})["jti"])


def _revoke(*args: str) -> Any:
    return runner.invoke(app, ["server", "revoke-token", *args])


def test_server_flag_revokes_on_a_pub_only_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, audit_calls: list[dict[str, Any]]
) -> None:
    srv = _Server(tmp_path, monkeypatch)
    admin = srv.token("ops@example.com", ["admin"])
    target = srv.token("ci-bot", ["reader"])
    assert srv.status(target) == 200

    def _no_local_store(key_path: Any) -> Any:
        raise AssertionError("--server must not resolve the local key path")

    monkeypatch.setattr("novafabric.cli.server._resolve_key_path", _no_local_store)
    result = _revoke(
        _jti(target), "--server", _BASE + "/", "--token", admin, "--reason", "leaked"
    )

    assert result.exit_code == 0, result.output
    assert f"Token '{_jti(target)}' revoked on {_BASE}." in result.output
    assert srv.status(target) == 401
    assert srv.status(admin) == 200
    post = srv.posts[-1]
    assert post["url"] == f"{_BASE}/v0/admin/offline-tokens/{_jti(target)}/revoke"
    assert post["headers"]["Authorization"] == f"Bearer {admin}"
    assert post["json"] == {"reason": "leaked"}
    assert any(c.get("action") == "revoke_offline_token" for c in audit_calls)


def test_revoking_twice_exits_0_and_says_already_revoked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, audit_calls: list[dict[str, Any]]
) -> None:
    srv = _Server(tmp_path, monkeypatch)
    admin = srv.token("ops@example.com", ["admin"])
    jti = _jti(srv.token("ci-bot", ["reader"]))

    first = _revoke(jti, "--server", _BASE, "--token", admin)
    second = _revoke(jti, "--server", _BASE, "--token", admin)

    assert first.exit_code == 0, first.output
    assert second.exit_code == 0, second.output
    assert "already revoked" in second.output


def test_admin_token_from_env_is_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, audit_calls: list[dict[str, Any]]
) -> None:
    srv = _Server(tmp_path, monkeypatch)
    admin = srv.token("ops@example.com", ["admin"])
    monkeypatch.setenv("NOVA_ADMIN_TOKEN", admin)
    target = srv.token("ci-bot", ["reader"])

    result = _revoke(_jti(target), "--server", _BASE)

    assert result.exit_code == 0, result.output
    assert srv.posts[-1]["headers"]["Authorization"] == f"Bearer {admin}"
    assert srv.status(target) == 401


def test_stored_login_credentials_are_the_last_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, audit_calls: list[dict[str, Any]]
) -> None:
    srv = _Server(tmp_path, monkeypatch)
    admin = srv.token("ops@example.com", ["admin"])
    seen: list[str] = []

    def _get_token(url: str) -> str:
        seen.append(url)
        return admin

    monkeypatch.setattr("novafabric.cli.login.get_token", _get_token)
    result = _revoke(_jti(srv.token("ci-bot", ["reader"])), "--server", _BASE + "/")

    assert result.exit_code == 0, result.output
    assert seen == [_BASE]


def test_a_non_admin_token_is_refused_with_exit_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, audit_calls: list[dict[str, Any]]
) -> None:
    srv = _Server(tmp_path, monkeypatch)
    reader = srv.token("someone", ["reader"])
    target = srv.token("ci-bot", ["reader"])

    result = _revoke(_jti(target), "--server", _BASE, "--token", reader)

    assert result.exit_code == 1, result.output
    assert "HTTP 403" in result.output
    assert reader not in result.output
    assert srv.status(target) == 200


def test_no_token_at_all_is_refused_with_exit_1(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, audit_calls: list[dict[str, Any]]
) -> None:
    srv = _Server(tmp_path, monkeypatch)
    target = srv.token("ci-bot", ["reader"])

    result = _revoke(_jti(target), "--server", _BASE)

    assert result.exit_code == 1, result.output
    assert "Authorization" not in srv.posts[-1]["headers"]
    assert "admin bearer token" in result.output
    assert srv.status(target) == 200


def test_an_unreachable_server_exits_1(monkeypatch: pytest.MonkeyPatch) -> None:
    def _post(url: str, headers: dict[str, str], json: Any, timeout: float) -> Any:
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(httpx, "post", _post)
    result = _revoke("abc-123", "--server", _BASE, "--token", "secret-admin-token")

    assert result.exit_code == 1, result.output
    assert "Could not reach" in result.output
    assert "secret-admin-token" not in result.output


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (200, "<html>login</html>"),  # a proxy's sign-in page
        (200, '{"ok": true}'),  # JSON without "revoked": true
        (200, '{"revoked": "yes"}'),  # truthy but not True
        (500, "boom"),
        (404, '{"detail": "Not Found"}'),  # a server without the route
    ],
    ids=["html-200", "json-no-revoked", "revoked-not-bool", "http-500", "http-404"],
)
def test_anything_but_a_confirmed_revocation_exits_1(
    monkeypatch: pytest.MonkeyPatch, status: int, body: str
) -> None:
    request = httpx.Request("POST", _BASE)

    def _post(url: str, headers: dict[str, str], json: Any, timeout: float) -> Any:
        return httpx.Response(status, text=body, request=request)

    monkeypatch.setattr(httpx, "post", _post)
    result = _revoke("abc-123", "--server", _BASE, "--token", "t")

    assert result.exit_code == 1, result.output
    assert "revoked on" not in result.output


@pytest.mark.parametrize(
    "args",
    [
        ["a/b", "--server", _BASE],  # path separator in the token id
        ["x" * 129, "--server", _BASE],  # over the route's 128-char bound
        ["abc", "--server", "nova.test"],  # no scheme
        ["abc", "--server", "file:///etc/passwd"],
        ["abc", "--server", _BASE, "--reason", "r" * 1025],
        ["abc", "--server", _BASE, "--key-path", "/tmp/k.pem"],
        ["abc", "--token", "t"],  # --token without --server
        ["abc", "--reason", "r"],  # --reason without --server
    ],
    ids=[
        "slash-in-id",
        "id-too-long",
        "url-no-scheme",
        "url-file-scheme",
        "reason-too-long",
        "key-path-with-server",
        "token-without-server",
        "reason-without-server",
    ],
)
def test_usage_errors_exit_2_without_a_request(
    monkeypatch: pytest.MonkeyPatch, args: list[str]
) -> None:
    calls: list[str] = []

    def _post(*a: Any, **kw: Any) -> Any:
        calls.append("post")
        raise AssertionError("no request on a usage error")

    monkeypatch.setattr(httpx, "post", _post)
    result = _revoke(*args)

    assert result.exit_code == 2, result.output
    assert calls == []


def test_without_server_the_local_store_is_still_used(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The local-file behaviour is unchanged and makes no HTTP request."""

    def _post(*a: Any, **kw: Any) -> Any:
        raise AssertionError("local mode must not call a server")

    monkeypatch.setattr(httpx, "post", _post)
    key = tmp_path / "offline.pem"
    issued = runner.invoke(
        app,
        ["server", "issue-token", "--subject", "a@example.com", "--roles", "reader",
         "--expires-in", "1d", "--key-path", str(key)],
    )
    assert issued.exit_code == 0, issued.output
    jti = _jti(issued.output.strip().splitlines()[-1].strip())

    result = _revoke(jti, "--key-path", str(key))

    assert result.exit_code == 0, result.output
    assert f"Token '{jti}' revoked." in result.output


def test_an_admin_token_over_plain_http_to_another_host_is_warned_about(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, audit_calls: list[dict[str, Any]]
) -> None:
    srv = _Server(tmp_path, monkeypatch)
    admin = srv.token("ops@example.com", ["admin"])

    result = _revoke(_jti(srv.token("ci-bot", ["reader"])), "--server", _BASE, "--token", admin)

    assert result.exit_code == 0, result.output
    assert "sent unencrypted over HTTP to nova.test" in result.output
