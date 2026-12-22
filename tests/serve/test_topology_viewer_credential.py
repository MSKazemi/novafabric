"""The credential a topology viewer on another origin receives instead of the server token.

``POST /api/topology/credential`` mints a read-scope token that lives 15 minutes. It works on
the viewer's routes and both WebSockets, is refused every write, can neither mint nor renew
itself, and ends (its open sockets are closed) when it is revoked or expires. The server
token behaves as before.
"""

from __future__ import annotations

import time
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from starlette.websockets import WebSocketDisconnect  # noqa: E402

from novafabric.serve import app as app_module  # noqa: E402
from novafabric.serve import token_store  # noqa: E402

TOKEN = "stream-session-token-0123456789"
HOST = "127.0.0.1:4321"
BEARER = {"host": HOST, "authorization": f"Bearer {TOKEN}"}
START = datetime(2026, 12, 22, 12, 0, 0, tzinfo=timezone.utc)
SOCKETS = ["/topology/stream", "/api/tv5/ws"]


def _app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recheck: str = "0.05") -> FastAPI:
    from novafabric.cli.serve import _build_tv5_router

    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("NOVA_SERVE_STREAM_RECHECK_SECONDS", recheck)
    (tmp_path / "capsules").mkdir(exist_ok=True)
    tv5_router, _pipe = _build_tv5_router(TOKEN)
    return app_module.create_app(
        token=TOKEN,
        capsule_dir=tmp_path / "capsules",
        db_path=None,
        topology_enabled=True,
        extra_routers=[tv5_router],
    )


@pytest.fixture()
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    return _app(tmp_path, monkeypatch)


@pytest.fixture()
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app) as c:
        yield c


def _mint(client: TestClient) -> dict[str, Any]:
    res = client.post("/api/topology/credential", headers=BEARER)
    assert res.status_code == 200, res.text
    assert res.headers["cache-control"] == "private, no-store"
    body: dict[str, Any] = res.json()
    return body


def _viewer(token: str) -> dict[str, str]:
    return {"host": HOST, "authorization": f"Bearer {token}"}


def _connect(client: TestClient, path: str, headers: dict[str, str]) -> Any:
    return client.websocket_connect(path, headers=headers, subprotocols=["nova-tdp-v1"])


def _close_code(ws: Any) -> int:
    """The code the server closed *ws* with. Frames sent before the close are skipped."""
    while True:
        message = ws.receive()
        if message["type"] == "websocket.close":
            return int(message["code"])


def test_the_server_token_mints_a_short_lived_read_token(client: TestClient) -> None:
    body = _mint(client)

    assert body["scope"] == "read"
    assert body["expires_in"] == 900
    assert body["token"] != TOKEN
    ends = datetime.fromisoformat(body["expires_at"])
    assert timedelta(seconds=800) < ends - datetime.now(tz=timezone.utc) <= timedelta(seconds=900)
    # Stored as a digest of a read record with an end, like any issued token.
    record = token_store.find_active(body["token"])
    assert record is not None
    assert (record["scope"], record["label"]) == ("read", "topology-viewer")
    assert "token" not in record
    assert body["token"] not in token_store.tokens_path().read_text()


def test_the_credential_reads_what_the_viewer_needs(client: TestClient) -> None:
    headers = _viewer(_mint(client)["token"])

    for path in ("/api/topology/snapshot", "/topology/cluster-list", "/topology/cluster-edges"):
        assert client.get(path, headers=headers).status_code == 200, path


def test_the_credential_is_refused_every_write(client: TestClient) -> None:
    headers = _viewer(_mint(client)["token"])

    assert client.post("/api/topology/seed", headers=headers).status_code == 403
    assert (
        client.post("/api/admin/tokens", headers=headers, json={"label": "x", "confirmed": True})
        .status_code
        == 403
    )
    assert client.delete("/api/admin/tokens/anything", headers=headers).status_code == 403


def test_the_credential_cannot_mint_or_renew_itself(client: TestClient) -> None:
    headers = _viewer(_mint(client)["token"])

    assert client.post("/api/topology/credential", headers=headers).status_code == 403
    assert len(token_store.load()) == 1


def test_a_viewer_token_minted_by_an_admin_token_is_allowed_but_a_read_token_is_not(
    client: TestClient,
) -> None:
    token_store.issue("ops", "admin-issued-token-abcdefghijklmnop", "admin")
    res = client.post("/api/topology/credential", headers=_viewer("admin-issued-token-abcdefghijklmnop"))
    assert res.status_code == 200
    token_store.issue("reader", "read-issued-token-abcdefghijklmnopqr", "read")
    res = client.post("/api/topology/credential", headers=_viewer("read-issued-token-abcdefghijklmnopqr"))
    assert res.status_code == 403


def test_a_credential_opens_the_stream_ticket_and_the_sockets(client: TestClient) -> None:
    headers = _viewer(_mint(client)["token"])

    for stream in ("topology", "tv5"):
        res = client.post("/api/stream-ticket", headers=headers, json={"stream": stream})
        assert res.status_code == 200, (stream, res.text)
    for path in SOCKETS:
        with _connect(client, path, headers):
            pass


def test_a_token_without_read_is_refused_the_sockets(client: TestClient) -> None:
    """The WebSockets need ``read`` or more: an unknown scope holds nothing."""
    token_store.issue("odd", "odd-scope-token-abcdefghijklmnop", "audit")
    headers = _viewer("odd-scope-token-abcdefghijklmnop")
    # audit satisfies read; that opens it. A damaged scope does not.
    token_store.tokens_path().write_text(
        token_store.tokens_path().read_text().replace('"scope": "audit"', '"scope": "bogus"')
    )
    for path in SOCKETS:
        with pytest.raises(WebSocketDisconnect) as refused:
            with _connect(client, path, headers):
                pass
        assert refused.value.code == 4401
    res = client.post("/api/stream-ticket", headers=headers, json={"stream": "topology"})
    assert res.status_code in (401, 403)


@pytest.mark.parametrize("path", SOCKETS)
def test_an_open_socket_is_closed_when_the_credential_is_revoked(
    client: TestClient, path: str
) -> None:
    body = _mint(client)
    fingerprint = token_store.fingerprint(body["token"])

    with _connect(client, path, _viewer(body["token"])) as ws:
        assert client.delete(f"/api/admin/tokens/{fingerprint}", headers=BEARER).status_code == 200
        assert _close_code(ws) == 4401


@pytest.mark.parametrize("path", SOCKETS)
def test_an_open_socket_is_closed_when_the_credential_expires(
    client: TestClient, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    body = _mint(client)
    with _connect(client, path, _viewer(body["token"])) as ws:
        # Time passes on the server: the token's end is now behind it.
        monkeypatch.setattr(token_store, "_now", lambda: START + timedelta(days=3650))
        assert _close_code(ws) == 4401
    for p in SOCKETS:
        with pytest.raises(WebSocketDisconnect) as refused:
            with _connect(client, p, _viewer(body["token"])):
                pass
        assert refused.value.code == 4401
    assert client.get("/api/topology/snapshot", headers=_viewer(body["token"])).status_code == 401


@pytest.mark.parametrize("path", SOCKETS)
def test_the_server_token_socket_is_never_closed_by_the_recheck(
    client: TestClient, path: str
) -> None:
    with _connect(client, path, BEARER) as ws:
        time.sleep(0.4)  # several re-check intervals
        ws.send_text('{"type": "subscribe", "topologyId": "default"}')
        if path == "/api/tv5/ws":
            assert ws.receive_json() == {"type": "subscribed", "topologyId": "default"}
        else:
            ws.send_text('{"type": "subgraph_collapse"}')
            assert ws.receive_bytes()  # an answer: the socket is still open


def test_ending_all_sessions_also_revokes_the_viewer_credentials(
    client: TestClient, tmp_path: Path
) -> None:
    from novafabric.serve import link_files

    viewer = _mint(client)["token"]
    token_store.issue("someone-else", "unrelated-token-abcdefghijklmnopqr", "read")
    assert client.get("/api/topology/snapshot", headers=_viewer(viewer)).status_code == 200

    revoked = link_files.end_all_sessions(tmp_path / "links")

    assert revoked == 1
    assert client.get("/api/topology/snapshot", headers=_viewer(viewer)).status_code == 401
    # Other tokens stay valid, as the command says.
    other = _viewer("unrelated-token-abcdefghijklmnopqr")
    assert client.get("/api/topology/snapshot", headers=other).status_code == 200
