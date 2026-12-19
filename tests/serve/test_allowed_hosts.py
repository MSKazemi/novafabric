"""``nova serve`` answers to the loopback names and to the hosts an operator lists.

A reverse proxy that keeps the public ``Host`` header (Caddy's default, the
example in the installation guide) is refused by the DNS-rebinding guard unless
that name is listed.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402
from typer.testing import CliRunner  # noqa: E402

from novafabric.serve.allowed_hosts import (  # noqa: E402
    AllowedHostError,
    is_allowed_host,
    resolve_allowed_hosts,
)
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "test-token-1234567890abcdef"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
PUBLIC = "nova.example.org"
#: What Caddy's ``reverse_proxy 127.0.0.1:4321`` sends on for that site.
CADDY = {
    "host": PUBLIC,
    "x-forwarded-for": "203.0.113.7",
    "x-forwarded-proto": "https",
    "x-forwarded-host": PUBLIC,
}


def test_the_host_the_caddy_example_passes_is_answered_once_listed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVAFABRIC_SERVE_ALLOWED_HOSTS", PUBLIC)
    app = create_app(
        token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "registry.db",
        static_dir=None,
    )
    with TestClient(app) as client:
        response = client.get("/api/runs", headers={**CADDY, **AUTH})
    assert response.status_code == 200, response.text


# ---------- helpers ----------


def _app(tmp_path: Path, **kwargs: Any) -> Any:
    return create_app(
        token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "registry.db",
        static_dir=kwargs.pop("static_dir", None), **kwargs,
    )


def _status(client: TestClient, *hosts: str, **extra: str) -> int:
    headers = [("host", host) for host in hosts] + [*AUTH.items(), *extra.items()]
    return client.get("/api/runs", headers=headers).status_code


@pytest.fixture(autouse=True)
def _no_hosts_from_the_environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv("NOVAFABRIC_SERVE_ALLOWED_HOSTS", raising=False)
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))


@pytest.fixture
def listed(tmp_path: Path) -> Iterator[TestClient]:
    with TestClient(_app(tmp_path, allowed_hosts=[PUBLIC, "2001:db8::1"])) as client:
        yield client


# ---------- the default is unchanged ----------


@pytest.mark.parametrize(
    "host",
    ["127.0.0.1", "127.0.0.1:4321", "localhost", "LOCALHOST:8080", "[::1]", "[::1]:4321"],
)
def test_loopback_names_are_answered_by_default(tmp_path: Path, host: str) -> None:
    with TestClient(_app(tmp_path)) as client:
        assert _status(client, host) == 200


@pytest.mark.parametrize("host", [PUBLIC, "10.0.0.1:4321", "localhost.", "[2001:db8::1]", ""])
def test_nothing_else_is_answered_by_default(tmp_path: Path, host: str) -> None:
    with TestClient(_app(tmp_path)) as client:
        assert _status(client, host) == 403


# ---------- a listed host ----------


@pytest.mark.parametrize(
    "host", [PUBLIC, f"{PUBLIC}:443", f"{PUBLIC}:8443", "Nova.Example.ORG", "[2001:DB8::1]:443",
             "[2001:db8::1]"],
)
def test_a_listed_host_is_answered(listed: TestClient, host: str) -> None:
    assert _status(listed, host) == 200


@pytest.mark.parametrize(
    "host",
    [
        "evil.example.org", f"a.{PUBLIC}", "example.org", f"{PUBLIC}.evil.test", f"x{PUBLIC}",
        f"{PUBLIC}.",  # a trailing dot is another value: exact match
        f"{PUBLIC}:", f"{PUBLIC}:abc", f"{PUBLIC}:443:1", f"{PUBLIC}:123456",
        f"user@{PUBLIC}", f"{PUBLIC}, evil.example.org", f"{PUBLIC}/", f" {PUBLIC}x",
        "2001:db8::1", "[2001:db8::2]", "[2001:db8::1]evil", "[2001:db8:0:0:0:0:0:1]",
    ],
)
def test_anything_but_the_listed_name_is_refused(listed: TestClient, host: str) -> None:
    assert _status(listed, host) == 403


def test_listing_a_host_keeps_the_loopback_names(listed: TestClient) -> None:
    assert _status(listed, "127.0.0.1:4321") == 200


@pytest.mark.parametrize(
    "hosts",
    [(PUBLIC, "evil.example.org"), ("evil.example.org", PUBLIC), (PUBLIC, PUBLIC),
     ("127.0.0.1", "evil.example.org")],
)
def test_more_than_one_host_header_is_refused(listed: TestClient, hosts: tuple[str, str]) -> None:
    assert _status(listed, *hosts) == 403


def test_no_host_header_is_refused() -> None:
    assert is_allowed_host([], frozenset({PUBLIC})) is False


@pytest.mark.parametrize(
    "forwarded", [{"x-forwarded-host": PUBLIC}, {"forwarded": f"host={PUBLIC}"}]
)
def test_a_forwarded_host_is_not_trusted(listed: TestClient, forwarded: dict[str, str]) -> None:
    assert _status(listed, "evil.example.org", **forwarded) == 403


def test_a_listed_host_still_needs_the_token(listed: TestClient) -> None:
    assert listed.get("/api/runs", headers={"host": PUBLIC}).status_code == 401


def test_listing_a_host_adds_no_cross_origin_access(listed: TestClient) -> None:
    preflight = listed.options(
        "/api/runs",
        headers={"host": PUBLIC, "origin": f"https://{PUBLIC}",
                 "access-control-request-method": "GET"},
    )
    assert "access-control-allow-origin" not in preflight.headers


def test_static_files_and_their_redirect_follow_the_same_list(tmp_path: Path) -> None:
    site = tmp_path / "site"
    (site / "dashboard").mkdir(parents=True)
    (site / "dashboard" / "index.html").write_text("<p>dashboard</p>")
    with TestClient(_app(tmp_path, static_dir=site, allowed_hosts=[PUBLIC])) as client:
        page = client.get("/dashboard/", headers={"host": PUBLIC})
        refused = client.get("/dashboard/", headers={"host": "evil.example.org"})
        moved = client.get("/dashboard", headers={"host": PUBLIC}, follow_redirects=False)
    assert (page.status_code, refused.status_code) == (200, 403)
    assert moved.headers["location"] == f"http://{PUBLIC}/dashboard/"


# ---------- WebSockets (they bypass the HTTP middleware) ----------


@pytest.fixture
def socket_client(tmp_path: Path) -> Iterator[TestClient]:
    from novafabric.cli.serve import _build_tv5_router

    tv5_router, _pipe = _build_tv5_router(TOKEN)
    app = _app(
        tmp_path, allowed_hosts=[PUBLIC], topology_enabled=True, extra_routers=[tv5_router]
    )
    with TestClient(app) as client:
        yield client


SOCKETS = ["/api/tv5/ws", "/topology/stream"]


@pytest.mark.parametrize("path", SOCKETS)
def test_a_websocket_accepts_a_listed_host(socket_client: TestClient, path: str) -> None:
    headers = {"host": f"{PUBLIC}:443", "authorization": f"Bearer {TOKEN}"}
    with socket_client.websocket_connect(path, subprotocols=["nova-tdp-v1"], headers=headers):
        pass


@pytest.mark.parametrize("path", SOCKETS)
def test_a_websocket_refuses_an_unlisted_host(socket_client: TestClient, path: str) -> None:
    with pytest.raises(WebSocketDisconnect) as refused:
        with socket_client.websocket_connect(
            path, subprotocols=["nova-tdp-v1"],
            headers={
                "host": "evil.example.org",
                "x-forwarded-host": PUBLIC,
                "authorization": f"Bearer {TOKEN}",
            },
        ):
            pass
    assert refused.value.code == 4403


# ---------- the setting ----------


def test_the_environment_lists_hosts_and_an_argument_replaces_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NOVAFABRIC_SERVE_ALLOWED_HOSTS", " A.example.org, b.example.org ,")
    assert resolve_allowed_hosts() == {"a.example.org", "b.example.org"}
    assert resolve_allowed_hosts([]) == {"a.example.org", "b.example.org"}
    assert resolve_allowed_hosts(["c.example.org"]) == {"c.example.org"}


@pytest.mark.parametrize(
    ("value", "stored"),
    [
        ("Nova.Example.ORG", PUBLIC), ("nova", "nova"), ("192.168.1.5", "192.168.1.5"),
        ("2001:DB8:0:0:0:0:0:1", "[2001:db8::1]"), ("[2001:db8::1]", "[2001:db8::1]"),
        (f"{PUBLIC}.", f"{PUBLIC}."),
    ],
)
def test_a_value_is_stored_as_a_browser_sends_it(value: str, stored: str) -> None:
    assert resolve_allowed_hosts([value]) == {stored}


@pytest.mark.parametrize(
    "value",
    [
        "*", "*.example.org", f"{PUBLIC}:443", f"https://{PUBLIC}", f"{PUBLIC}/", "a b",
        "a..b", ".example.org", "bücher.example", "[nova.example.org]", "fe80::1%eth0",
        "a" * 254, "",
    ],
)
def test_a_value_that_is_not_one_host_name_is_refused(value: str) -> None:
    with pytest.raises(AllowedHostError):
        resolve_allowed_hosts([value, PUBLIC])


@pytest.mark.parametrize(
    ("arguments", "env", "expected"),
    [
        (["--allowed-host", PUBLIC, "--allowed-host", "b.example.org"], "",
         ["b.example.org", PUBLIC]),
        ([], f"{PUBLIC}", [PUBLIC]),
        ([], "", []),
    ],
)
def test_nova_serve_passes_the_hosts_to_the_app(
    monkeypatch: pytest.MonkeyPatch, arguments: list[str], env: str, expected: list[str]
) -> None:
    import uvicorn

    import novafabric.serve.app as serve_app
    from novafabric.cli.main import app as cli

    monkeypatch.delenv("NOVAFABRIC_DB_PATH", raising=False)
    monkeypatch.delenv("NOVAFABRIC_SERVE_TOKEN", raising=False)
    monkeypatch.setenv("NOVAFABRIC_SERVE_ALLOWED_HOSTS", env)
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: None)
    seen: dict[str, Any] = {}
    real = serve_app.create_app

    def spy(*args: Any, **kwargs: Any) -> Any:
        seen.update(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(serve_app, "create_app", spy)
    result = CliRunner().invoke(
        cli, ["serve", "--experimental", "--no-browser", "--port", "4398", *arguments]
    )
    assert result.exit_code == 0, result.output
    assert seen["allowed_hosts"] == expected


@pytest.mark.parametrize(
    ("arguments", "env"), [(["--allowed-host", "*"], ""), ([], "https://x.example.org")]
)
def test_nova_serve_refuses_a_bad_host_before_it_binds(
    monkeypatch: pytest.MonkeyPatch, arguments: list[str], env: str
) -> None:
    import uvicorn

    from novafabric.cli.main import app as cli

    def bound(*_: object, **__: object) -> None:
        raise AssertionError("the server was started")

    monkeypatch.setattr(uvicorn, "run", bound)
    monkeypatch.setenv("NOVAFABRIC_SERVE_ALLOWED_HOSTS", env)
    result = CliRunner().invoke(cli, ["serve", "--experimental", "--no-browser", *arguments])
    assert result.exit_code == 2, result.output
    assert "allowed host" in result.output
