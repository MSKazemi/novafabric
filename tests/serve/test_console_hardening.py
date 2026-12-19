"""What ``nova serve`` tells and allows a caller it cannot trust (console hardening)."""

from __future__ import annotations

import asyncio
from collections.abc import MutableMapping
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402

from novafabric.serve import token_store  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "console-token-0123456789abcdefABCDEF"
HOST = {"host": "127.0.0.1:4321"}
AUTH = {**HOST, "Authorization": f"Bearer {TOKEN}"}
DETAIL = {"db_path", "keystore_ok", "opa_available", "novaseal_configured", "backend_type"}


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    for name in ("NOVA_OIDC_ISSUER", "NOVA_OIDC_CLIENT_ID", "NOVAFABRIC_SERVE_ALLOWED_HOSTS"):
        monkeypatch.delenv(name, raising=False)


def _client(tmp_path: Path, **kwargs: object) -> TestClient:
    runs = tmp_path / "runs"
    runs.mkdir(exist_ok=True)
    app = create_app(token=TOKEN, capsule_dir=runs, db_path=tmp_path / "registry.db", **kwargs)  # type: ignore[arg-type]
    return TestClient(app)


def _issued(scope: str) -> dict[str, str]:
    secret = f"issued-{scope}-token-abcdefghijklmnop"
    token_store.issue(f"test-{scope}", secret, scope)
    return {**HOST, "Authorization": f"Bearer {secret}"}


# ---------- health and the API document ----------


@pytest.mark.parametrize("authorization", [None, "Bearer wrong", "Basic abc", "Bearer "])
def test_anonymous_health_is_ok_and_version_only(
    tmp_path: Path, authorization: str | None
) -> None:
    headers = dict(HOST)
    if authorization is not None:
        headers["Authorization"] = authorization
    response = _client(tmp_path, loopback_bind=True).get("/api/health", headers=headers)
    assert response.status_code == 200
    assert set(response.json()) == {"ok", "version"}


def test_health_detail_needs_a_credential_that_can_read(tmp_path: Path) -> None:
    client = _client(tmp_path)
    for headers in (AUTH, _issued("read")):
        assert DETAIL <= set(client.get("/api/health", headers=headers).json())


def test_health_detail_reaches_a_browser_session(tmp_path: Path) -> None:
    client = _client(tmp_path)
    page = {**HOST, "X-Nova-Session": "open", "Sec-Fetch-Site": "same-origin"}
    opened = client.post(
        "/api/session", headers={**page, "Authorization": f"Bearer {TOKEN}"}, json={}
    )
    page["X-Nova-Session"] = opened.json()["page_key"]
    assert DETAIL <= set(client.get("/api/health", headers=page).json())


@pytest.mark.parametrize(
    "shared", [{}, {"loopback_bind": True, "allowed_hosts": ["nova.example.org"]}]
)
def test_openapi_needs_a_credential_on_a_shared_server(
    tmp_path: Path, shared: dict[str, object]
) -> None:
    client = _client(tmp_path, **shared)
    refused = client.get("/api/openapi.json", headers=HOST)
    assert refused.status_code == 401
    assert "paths" not in refused.json()
    assert client.head("/api/openapi.json", headers=HOST).status_code == 401
    for headers in (AUTH, _issued("read")):
        assert "paths" in client.get("/api/openapi.json", headers=headers).json()


def test_openapi_stays_open_on_a_local_server(tmp_path: Path) -> None:
    client = _client(tmp_path, loopback_bind=True)
    assert client.get("/api/openapi.json", headers=HOST).status_code == 200


# ---------- Strict-Transport-Security ----------


@pytest.mark.parametrize(
    ("url", "sent"),
    [
        ("https://nova.example.org:4321", True),
        ("https://127.0.0.1:4321", False),
        ("https://localhost", False),
        ("https://[::1]:4321", False),
        ("http://nova.example.org:4321", False),
    ],
)
def test_hsts_only_over_tls_to_a_name_that_is_not_loopback(
    tmp_path: Path, url: str, sent: bool
) -> None:
    client = _client(tmp_path, allowed_hosts=["nova.example.org"])
    client.base_url = url  # type: ignore[assignment]
    host = url.split("://", 1)[1]
    for path in ("/api/health", "/no/such/page"):
        response = client.get(path, headers={"host": host})
        assert response.status_code in (200, 404)
        expected = "max-age=31536000" if sent else None
        assert response.headers.get("strict-transport-security") == expected


# ---------- live streams: the page's Origin, and how many at once ----------

OWN = "http://127.0.0.1:4321"
SOCKETS = ["/topology/stream", "/api/tv5/ws"]


def _stream_client(tmp_path: Path) -> TestClient:
    from novafabric.cli.serve import _build_tv5_router

    tv5_router, _pipe = _build_tv5_router(TOKEN)
    return _client(tmp_path, topology_enabled=True, extra_routers=[tv5_router])


def _open(client: TestClient, path: str, headers: dict[str, str]) -> object:
    return client.websocket_connect(path, headers=headers, subprotocols=["nova-tdp-v1"])


def _close_code(client: TestClient, path: str, headers: dict[str, str]) -> int:
    with pytest.raises(WebSocketDisconnect) as refused:
        with _open(client, path, headers):  # type: ignore[attr-defined]
            pass
    return refused.value.code


@pytest.mark.parametrize("path", SOCKETS)
@pytest.mark.parametrize(
    "origin",
    [
        "https://evil.example.org",
        "http://127.0.0.1:9999",  # another service on this host
        "http://localhost:4321",  # not the name that was asked
        "null",
        "http://[",
        "",
    ],
)
def test_socket_refuses_another_origin(tmp_path: Path, path: str, origin: str) -> None:
    client = _stream_client(tmp_path)
    assert _close_code(client, path, {**AUTH, "origin": origin}) == 4403


@pytest.mark.parametrize("path", SOCKETS)
@pytest.mark.parametrize(
    "headers",
    [
        AUTH,  # not a browser: no Origin
        {**AUTH, "origin": OWN},
        {**AUTH, "host": "localhost", "origin": "http://LOCALHOST:80"},
    ],
)
def test_socket_opens_for_its_own_origin_or_none(
    tmp_path: Path, path: str, headers: dict[str, str]
) -> None:
    with _open(_stream_client(tmp_path), path, headers):  # type: ignore[attr-defined]
        pass


def _events_status(client: TestClient, path: str, headers: dict[str, str]) -> int:
    """The status of an event stream whose client leaves after the first chunk."""

    async def run() -> int:
        status: list[int] = []
        answered = asyncio.Event()
        requests = [{"type": "http.request", "body": b"", "more_body": False}]

        async def receive() -> dict[str, object]:
            if requests:
                return requests.pop()
            await answered.wait()
            return {"type": "http.disconnect"}

        async def send(message: MutableMapping[str, Any]) -> None:
            if message["type"] == "http.response.start":
                status.append(message["status"])
            else:
                answered.set()

        scope = {
            "type": "http", "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1", "method": "GET", "scheme": "http", "path": path,
            "raw_path": path.encode(), "query_string": b"", "root_path": "",
            "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()],
            "client": ("127.0.0.1", 50000), "server": ("127.0.0.1", 4321),
        }
        await asyncio.wait_for(client.app(scope, receive, send), timeout=10)
        return status[0]

    return asyncio.run(run())


@pytest.mark.parametrize("path", SOCKETS)
def test_one_credential_holds_only_so_many_sockets(
    tmp_path: Path, path: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_SERVE_MAX_STREAMS_PER_CREDENTIAL", "2")
    client = _stream_client(tmp_path)
    with _open(client, path, AUTH), _open(client, SOCKETS[0], AUTH):  # type: ignore[attr-defined]
        assert _close_code(client, path, AUTH) == 4429
        for events in ("/api/runs/stream", "/metrics/stream"):
            assert _events_status(client, events, AUTH) == 429
        # Another credential has its own count.
        assert _events_status(client, "/api/runs/stream", _issued("read")) == 200
    with _open(client, path, AUTH):  # type: ignore[attr-defined]
        pass


@pytest.mark.parametrize("events", ["/api/runs/stream", "/metrics/stream"])
def test_an_event_stream_gives_its_place_back_when_the_client_leaves(
    tmp_path: Path, events: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_SERVE_MAX_STREAMS_PER_CREDENTIAL", "1")
    client = _stream_client(tmp_path)
    for _ in range(3):
        assert _events_status(client, events, AUTH) == 200


# ---------- validate ----------


def _capsule(tmp_path: Path, lineage: bytes) -> str:
    run = tmp_path / "runs" / "01TEST00000000000000000001"
    run.mkdir(parents=True)
    (run / "capsule.yaml").write_text("run_id: 01TEST00000000000000000001\n")
    (run / "lineage.jsonl").write_bytes(lineage)
    return f"/api/runs/{run.name}/validate"


def test_validate_refuses_a_lineage_file_over_the_bound(tmp_path: Path) -> None:
    url = _capsule(tmp_path, b"\n" * 16_000_001)
    response = _client(tmp_path, loopback_bind=True).post(url, headers=AUTH)
    assert response.status_code == 413
    assert "lineage.jsonl" in response.json()["detail"]
    assert "nova validate" in response.json()["detail"]


def test_validate_runs_off_the_event_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    on_loop: list[bool] = []

    def recording(*_args: object, **_kwargs: object) -> None:
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            on_loop.append(False)
        else:
            on_loop.append(True)

    url = _capsule(tmp_path, b"{}\nnot json\n")
    monkeypatch.setattr("jsonschema.validate", recording)
    response = _client(tmp_path).post(url, headers=AUTH)
    assert response.status_code == 200
    assert any("lineage.jsonl line 2" in e for e in response.json()["errors"])
    assert on_loop and not any(on_loop)


@pytest.mark.parametrize("path", SOCKETS)
def test_socket_accepts_the_origin_of_a_listed_host(tmp_path: Path, path: str) -> None:
    """A proxy that rewrites ``Host`` is served once the public name is listed."""
    from novafabric.cli.serve import _build_tv5_router

    tv5_router, _pipe = _build_tv5_router(TOKEN)
    client = _client(
        tmp_path,
        topology_enabled=True,
        extra_routers=[tv5_router],
        allowed_hosts=["nova.example.org"],
    )
    with _open(client, path, {**AUTH, "origin": "https://Nova.Example.org"}):  # type: ignore[attr-defined]
        pass
    for origin in ("https://evil.example.org", "null", "ftp://nova.example.org"):
        assert _close_code(client, path, {**AUTH, "origin": origin}) == 4403


def test_the_docs_page_says_how_to_fetch_the_document_with_a_token(tmp_path: Path) -> None:
    page = _client(tmp_path, loopback_bind=True).get("/api/docs", headers=HOST).text
    assert "Authorization: Bearer" in page
