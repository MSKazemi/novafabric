"""Credentials on the live streams of ``nova serve``.

Two Server-Sent Events streams (``/api/runs/stream``, ``/metrics/stream``) and two
WebSockets (``/topology/stream``, ``/api/tv5/ws``) stay open for as long as a tab
does. These tests pin:

* an open stream re-checks its token on an interval and on revocation;
* a single-use stream ticket replaces the token in the URL;
* uvicorn's log lines never carry a token or ticket value.

The SSE routes are driven as raw ASGI calls: an endless response cannot be closed
from ``TestClient``.
"""

from __future__ import annotations

import asyncio
import json
import logging
import socket
import threading
import time
from collections.abc import Iterator
from contextlib import suppress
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
VIEWER = "stream-viewer-token-abcdefghij"
HOST = "127.0.0.1:4321"
BEARER = {"host": HOST, "authorization": f"Bearer {TOKEN}"}
VIEWER_BEARER = {"host": HOST, "authorization": f"Bearer {VIEWER}"}
RECHECK_ENV = "NOVA_SERVE_STREAM_RECHECK_SECONDS"
#: How long a test waits for a stream to end before calling it still open. Well under the
#: 15 s default interval, so an app that ignores the interval a test sets fails.
WAIT_S = 3.0
#: How long a test waits for a response to begin. No test is about how fast that is, and
#: the first request on a new app prepares its routes on the event loop (FastAPI does it
#: lazily), which alone has outlasted WAIT_S on a loaded machine. Only stops a hang.
START_S = 60.0

SSE_STREAMS = ["/api/runs/stream", "/metrics/stream"]
STREAM_NAMES = {"/api/runs/stream": "runs", "/metrics/stream": "metrics"}


class Built:
    def __init__(self, app: FastAPI, buses: list[Any]) -> None:
        self.app = app
        self.buses = buses

    @property
    def client(self) -> TestClient:
        return TestClient(self.app)


@pytest.fixture()
def build(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    """Build the app as ``nova serve --topology`` does, with a chosen interval."""
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "audit.jsonl"))
    buses: list[Any] = []

    class RecordingBus(app_module._RunEventBus):
        def __init__(self) -> None:
            super().__init__()
            buses.append(self)

    monkeypatch.setattr(app_module, "_RunEventBus", RecordingBus)

    def _build(recheck: str = "0.05") -> Built:
        from novafabric.cli.serve import _build_tv5_router

        monkeypatch.setenv(RECHECK_ENV, recheck)
        (tmp_path / "capsules").mkdir(exist_ok=True)
        tv5_router, _pipe = _build_tv5_router(TOKEN)
        app = app_module.create_app(
            token=TOKEN,
            capsule_dir=tmp_path / "capsules",
            db_path=None,
            topology_enabled=True,
            extra_routers=[tv5_router],
        )
        token_store.issue("viewer", VIEWER, "read")
        return Built(app, buses)

    return _build


class Stream:
    """One raw ASGI request whose response body is read as it arrives."""

    def __init__(
        self,
        app: FastAPI,
        path: str,
        *,
        method: str = "GET",
        query: str = "",
        headers: dict[str, str] | None = None,
    ) -> None:
        self.status = 0
        self.body = b""
        self._started = asyncio.Event()
        self._gone = asyncio.Event()
        self._request_sent = False
        scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": method,
            "scheme": "http",
            "path": path,
            "raw_path": path.encode(),
            "root_path": "",
            "query_string": query.encode(),
            "headers": [
                (k.encode(), v.encode()) for k, v in (headers or {"host": HOST}).items()
            ],
            "client": ("127.0.0.1", 50000),
            "server": ("127.0.0.1", 4321),
        }
        self.task = asyncio.create_task(app(scope, self._receive, self._send))

    async def _receive(self) -> dict[str, Any]:
        if not self._request_sent:
            self._request_sent = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await self._gone.wait()
        return {"type": "http.disconnect"}

    async def _send(self, message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            self.status = message["status"]
            self._started.set()
        elif message["type"] == "http.response.body":
            self.body += message.get("body", b"")

    async def started(self) -> int:
        await asyncio.wait_for(self._started.wait(), START_S)
        return self.status

    async def ends_within(self, seconds: float) -> bool:
        done, _ = await asyncio.wait({self.task}, timeout=seconds)
        return bool(done)

    async def close(self) -> None:
        self._gone.set()
        if not await self.ends_within(0.5):
            self.task.cancel()
            await asyncio.wait({self.task}, timeout=WAIT_S)


def _viewer_fp() -> str:
    record = token_store.find_active(VIEWER)
    assert record is not None
    return str(record["fingerprint"])


# ---------------------------------------------------------------------------
# 1. An open stream stops when its token is revoked
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("path", SSE_STREAMS)
def test_an_open_stream_ends_after_its_token_is_revoked(build: Any, path: str) -> None:
    built = build()

    async def scenario() -> None:
        stream = Stream(built.app, path, headers=VIEWER_BEARER)
        try:
            assert await stream.started() == 200
            assert not await stream.ends_within(0.3), "the stream ended while still valid"
            # Revoked by another process: only the store changes.
            assert token_store.revoke(_viewer_fp())
            assert await stream.ends_within(WAIT_S), f"{path} is still open after revocation"
        finally:
            await stream.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("path", SSE_STREAMS)
def test_a_revocation_while_a_stream_is_opening_is_not_missed(build: Any, path: str) -> None:
    """The token passed admission and is revoked before the stream's body starts, so
    no wake-up can reach the stream: it must not wait for the interval, or send."""
    built = build("30")
    auth = built.app.state.stream_auth
    make_stream = auth.event_stream

    def revoke_after_admission(*args: Any, **kwargs: Any) -> Any:
        assert token_store.revoke(_viewer_fp())
        auth.token_revoked()
        return make_stream(*args, **kwargs)

    auth.event_stream = revoke_after_admission

    async def scenario() -> None:
        stream = Stream(built.app, path, headers=VIEWER_BEARER)
        try:
            assert await stream.started() == 200
            assert await stream.ends_within(WAIT_S), f"{path} is still open after revocation"
            assert stream.body == b"", "data reached a revoked token"
        finally:
            await stream.close()

    asyncio.run(scenario())
    # A body that never ran cannot unsubscribe itself: the response has to.
    assert all(not bus._queues for bus in built.buses)


def test_a_revocation_before_a_socket_is_watched_still_closes_it(build: Any) -> None:
    """The same gap for a WebSocket: revoked between ``open`` and ``watch_socket``."""
    auth = build("30").app.state.stream_auth
    credential = auth.open("/api/tv5/ws", token=VIEWER, ticket=None)
    assert token_store.revoke(_viewer_fp())
    auth.token_revoked()

    async def scenario() -> None:
        closed: asyncio.Future[int] = asyncio.get_running_loop().create_future()

        class Socket:
            async def close(self, code: int) -> None:
                closed.set_result(code)

        stop = auth.watch_socket(Socket(), credential)
        try:
            assert await asyncio.wait_for(closed, WAIT_S) == 4401
        finally:
            stop()

    asyncio.run(scenario())


@pytest.mark.parametrize("path", SSE_STREAMS)
def test_the_revoke_route_ends_the_stream_without_waiting(build: Any, path: str) -> None:
    built = build("30")

    async def scenario() -> None:
        stream = Stream(built.app, path, headers=VIEWER_BEARER)
        try:
            assert await stream.started() == 200
            revoke = Stream(
                built.app,
                f"/api/admin/tokens/{_viewer_fp()}",
                method="DELETE",
                headers=BEARER,
            )
            assert await revoke.started() == 200
            assert await stream.ends_within(WAIT_S), f"{path} is still open after revocation"
        finally:
            await stream.close()

    asyncio.run(scenario())


def test_a_streamed_run_whose_seal_is_broken_says_so(
    build: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from _sealed_capsule import seal_home, sealed_capsule

    built = build()
    seal_home(tmp_path / "home", monkeypatch)
    ok = sealed_capsule(tmp_path / "capsules" / "run-ok")
    bad = sealed_capsule(tmp_path / "capsules" / "run-bad")
    (bad / "outputs" / "stdout.txt").write_text("edited after sealing\n")
    rows = [
        {"run_id": "run-ok", "capsule_path": str(ok)},
        {"run_id": "run-bad", "capsule_path": str(bad)},
    ]

    async def scenario() -> bytes:
        stream = Stream(built.app, "/api/runs/stream", headers=BEARER)
        try:
            assert await stream.started() == 200
            for row in rows:
                built.buses[0].publish(row)
            async with asyncio.timeout(WAIT_S):
                while stream.body.count(b"data: ") < len(rows):
                    await asyncio.sleep(0.02)
            return stream.body
        finally:
            await stream.close()

    body = asyncio.run(scenario())
    sent = [json.loads(line[6:]) for line in body.split(b"\n") if line.startswith(b"data: ")]
    assert {r["run_id"]: r.get("seal_invalid") for r in sent} == {"run-ok": None, "run-bad": True}
    # The published row is shared by every stream: it is not changed.
    assert all("seal_invalid" not in row for row in rows)


def test_a_run_published_after_revocation_is_not_delivered(build: Any) -> None:
    built = build()

    async def scenario() -> None:
        stream = Stream(built.app, "/api/runs/stream", headers=VIEWER_BEARER)
        try:
            assert await stream.started() == 200
            built.buses[0].publish({"run_id": "before-revocation"})
            await asyncio.sleep(0.2)
            assert token_store.revoke(_viewer_fp())
            await asyncio.sleep(0.5)
            built.buses[0].publish({"run_id": "after-revocation"})
            await asyncio.sleep(0.3)
            assert b"before-revocation" in stream.body
            assert b"after-revocation" not in stream.body, "a row reached a revoked token"
        finally:
            await stream.close()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("scope", "by_ticket", "full"),
    [("read", False, False), ("read", True, False), ("admin", False, True), ("admin", True, True)],
)
def test_a_streamed_run_names_the_server_path_to_admin_only(
    build: Any, scope: str, by_ticket: bool, full: bool
) -> None:
    built = build()
    secret = f"stream-{scope}-issued-token-abcdefgh"
    token_store.issue(f"issued-{scope}", secret, scope)
    headers = {"host": HOST, "authorization": f"Bearer {secret}"}
    query = ""
    if by_ticket:
        minted = built.client.post(
            "/api/stream-ticket", json={"stream": "runs"}, headers=headers
        )
        query, headers = f"ticket={minted.json()['ticket']}", {"host": HOST}
    row = {"run_id": "01X", "capsule_path": "/srv/nova/runs/01X"}

    async def scenario() -> None:
        stream = Stream(built.app, "/api/runs/stream", query=query, headers=headers)
        try:
            assert await stream.started() == 200
            built.buses[0].publish(row)
            await asyncio.sleep(0.2)
            sent = json.loads(stream.body.split(b"data: ", 1)[1].split(b"\n", 1)[0])
            assert sent["capsule_path"] == (row["capsule_path"] if full else "01X")
        finally:
            await stream.close()

    asyncio.run(scenario())
    assert row["capsule_path"] == "/srv/nova/runs/01X"


@pytest.mark.parametrize("path", SSE_STREAMS)
def test_the_server_token_stream_stays_open(build: Any, path: str) -> None:
    built = build()

    async def scenario() -> None:
        stream = Stream(built.app, path, headers=BEARER)
        try:
            assert await stream.started() == 200
            assert not await stream.ends_within(0.4)
        finally:
            await stream.close()

    asyncio.run(scenario())


@pytest.mark.parametrize("path", ["/topology/stream", "/api/tv5/ws"])
def test_websockets_accept_an_issued_read_token_and_refuse_an_unknown_one(
    build: Any, path: str
) -> None:
    """An issued token that holds ``read`` opens a WebSocket (the topology viewer's
    short-lived credential); a token the store does not know does not."""
    client = build().client
    with client.websocket_connect(
        path, headers=VIEWER_BEARER, subprotocols=["nova-tdp-v1"]
    ):
        pass
    with pytest.raises(WebSocketDisconnect) as refused:
        with client.websocket_connect(
            path,
            headers={"host": HOST, "authorization": "Bearer not-a-token-of-this-server"},
            subprotocols=["nova-tdp-v1"],
        ):
            pass
    assert refused.value.code == 4401


@pytest.mark.parametrize(
    ("raw", "seconds"),
    [("", 15.0), ("5", 5.0), ("0.5", 0.5), ("30", 30.0), ("600", 30.0), ("0", 15.0),
     ("-1", 15.0), ("nan", 15.0), ("soon", 15.0)],
)
def test_the_interval_is_bounded(raw: str, seconds: float, monkeypatch: pytest.MonkeyPatch) -> None:
    from novafabric.serve.stream_auth import recheck_seconds

    monkeypatch.setenv(RECHECK_ENV, raw)
    assert recheck_seconds() == seconds


# ---------------------------------------------------------------------------
# 2. Single-use stream tickets
# ---------------------------------------------------------------------------


def _ticket(client: TestClient, stream: str, headers: dict[str, str] = BEARER) -> str:
    res = client.post("/api/stream-ticket", headers=headers, json={"stream": stream})
    assert res.status_code == 200, res.text
    body = res.json()
    assert body["stream"] == stream
    assert 0 < body["expires_in"] <= 60
    assert res.headers["cache-control"] == "private, no-store"
    return str(body["ticket"])


async def _status(app: FastAPI, path: str, query: str) -> int:
    stream = Stream(app, path, query=query)
    try:
        return await stream.started()
    finally:
        await stream.close()


@pytest.mark.parametrize("path", SSE_STREAMS)
def test_a_ticket_opens_its_stream_once(build: Any, path: str) -> None:
    built = build()
    ticket = _ticket(built.client, STREAM_NAMES[path])

    async def scenario() -> tuple[int, int]:
        return (
            await _status(built.app, path, f"ticket={ticket}"),
            await _status(built.app, path, f"ticket={ticket}"),
        )

    assert asyncio.run(scenario()) == (200, 401)


def test_a_ticket_presented_twice_at_once_opens_one_stream(build: Any) -> None:
    built = build()
    ticket = _ticket(built.client, "runs")

    async def scenario() -> list[int]:
        return sorted(
            await asyncio.gather(
                *(_status(built.app, "/api/runs/stream", f"ticket={ticket}") for _ in range(2))
            )
        )

    assert asyncio.run(scenario()) == [200, 401]


def test_concurrent_redemptions_of_one_ticket_have_one_winner() -> None:
    from novafabric.serve.stream_auth import StreamAuth, StreamRefusedError

    auth = StreamAuth(TOKEN, recheck_s=15)
    threads = 16
    for _ in range(20):
        ticket = auth.mint_ticket("runs", TOKEN)
        start = threading.Barrier(threads)
        won: list[bool] = []

        def redeem(ticket: str = ticket, start: threading.Barrier = start) -> None:
            start.wait(timeout=5)
            try:
                auth.redeem_ticket(ticket, "/api/runs/stream")
            except StreamRefusedError:
                won.append(False)
            else:
                won.append(True)

        workers = [threading.Thread(target=redeem) for _ in range(threads)]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(timeout=10)
        assert sorted(won) == [False] * (threads - 1) + [True]


def test_a_ticket_opens_only_the_stream_it_names(build: Any) -> None:
    built = build()
    ticket = _ticket(built.client, "runs")

    async def scenario() -> tuple[int, int]:
        return (
            await _status(built.app, "/metrics/stream", f"ticket={ticket}"),
            # The wrong guess consumed it.
            await _status(built.app, "/api/runs/stream", f"ticket={ticket}"),
        )

    assert asyncio.run(scenario()) == (401, 401)


def test_an_expired_ticket_is_refused(build: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    built = build()
    ticket = _ticket(built.client, "runs")
    store = built.app.state.stream_auth.tickets
    later = store.clock() + store.ttl_s + 1
    monkeypatch.setattr(store, "clock", lambda: later)
    assert asyncio.run(_status(built.app, "/api/runs/stream", f"ticket={ticket}")) == 401


def test_revoking_the_minting_token_voids_its_ticket(build: Any) -> None:
    built = build()
    ticket = _ticket(built.client, "runs", VIEWER_BEARER)
    assert token_store.revoke(_viewer_fp())
    assert asyncio.run(_status(built.app, "/api/runs/stream", f"ticket={ticket}")) == 401


def test_a_ticket_stream_ends_when_the_minting_token_is_revoked(build: Any) -> None:
    built = build()
    ticket = _ticket(built.client, "runs", VIEWER_BEARER)

    async def scenario() -> None:
        stream = Stream(built.app, "/api/runs/stream", query=f"ticket={ticket}")
        try:
            assert await stream.started() == 200
            assert token_store.revoke(_viewer_fp())
            assert await stream.ends_within(WAIT_S), "still open after revocation"
        finally:
            await stream.close()

    asyncio.run(scenario())


def test_minting_needs_the_token_in_the_header(build: Any) -> None:
    client = build().client
    body = {"stream": "runs"}
    assert client.post("/api/stream-ticket", headers={"host": HOST}, json=body).status_code == 401
    in_url = client.post(f"/api/stream-ticket?token={TOKEN}", headers={"host": HOST}, json=body)
    assert in_url.status_code == 401
    unknown = client.post("/api/stream-ticket", headers=BEARER, json={"stream": "everything"})
    assert unknown.status_code == 422


def test_a_ticket_is_not_a_token(build: Any) -> None:
    client = build().client
    ticket = _ticket(client, "runs")
    assert client.get(f"/api/runs?ticket={ticket}", headers={"host": HOST}).status_code == 401
    as_bearer = {"host": HOST, "authorization": f"Bearer {ticket}"}
    assert client.get("/api/runs", headers=as_bearer).status_code == 401


def _signed_in_then_out(app: FastAPI, stream: str) -> str:
    """A ticket minted by a dashboard session that has since logged out."""
    client = TestClient(app, base_url=f"http://{HOST}")
    opened = client.post(
        "/api/session",
        json={"ticket": app.state.browser_sessions.mint_link_ticket()},
        headers={"x-nova-session": "new", "sec-fetch-site": "same-origin"},
    )
    assert opened.status_code == 200, opened.text
    page = {"x-nova-session": opened.json()["page_key"], "sec-fetch-site": "same-origin"}
    ticket = _ticket(client, stream, page)
    assert client.delete("/api/session", headers=page).status_code == 200
    return ticket


@pytest.mark.parametrize("path", SSE_STREAMS)
def test_a_ticket_of_a_logged_out_session_opens_no_event_stream(build: Any, path: str) -> None:
    built = build()
    ticket = _signed_in_then_out(built.app, STREAM_NAMES[path])
    assert asyncio.run(_status(built.app, path, f"ticket={ticket}")) == 401


@pytest.mark.parametrize(
    ("name", "path"), [("topology", "/topology/stream"), ("tv5", "/api/tv5/ws")]
)
def test_a_ticket_of_a_logged_out_session_opens_no_websocket(
    build: Any, name: str, path: str
) -> None:
    built = build()
    ticket = _signed_in_then_out(built.app, name)
    with pytest.raises(WebSocketDisconnect) as refused:
        with built.client.websocket_connect(
            f"{path}?ticket={ticket}", headers={"host": HOST}, subprotocols=["nova-tdp-v1"]
        ):
            pass
    assert refused.value.code == 4401


@pytest.mark.parametrize(
    ("name", "path"), [("topology", "/topology/stream"), ("tv5", "/api/tv5/ws")]
)
def test_a_ticket_opens_a_websocket_once(build: Any, name: str, path: str) -> None:
    client = build().client
    ticket = _ticket(client, name)
    url = f"{path}?ticket={ticket}"
    with client.websocket_connect(url, headers={"host": HOST}, subprotocols=["nova-tdp-v1"]):
        pass
    with pytest.raises(WebSocketDisconnect) as refused:
        with client.websocket_connect(url, headers={"host": HOST}, subprotocols=["nova-tdp-v1"]):
            pass
    assert refused.value.code == 4401


@pytest.mark.parametrize("name", ["topology", "tv5"])
def test_an_issued_read_token_gets_a_websocket_ticket_and_one_without_read_does_not(
    build: Any, name: str
) -> None:
    client = build().client
    res = client.post("/api/stream-ticket", headers=VIEWER_BEARER, json={"stream": name})
    assert res.status_code == 200, res.text
    assert res.json()["stream"] == name

    token_store.issue("nothing", "stream-no-scope-token-abcdefghij", "audit")
    token_store.tokens_path().write_text(
        token_store.tokens_path().read_text().replace('"scope": "audit"', '"scope": "bogus"')
    )
    refused = client.post(
        "/api/stream-ticket",
        headers={"host": HOST, "authorization": "Bearer stream-no-scope-token-abcdefghij"},
        json={"stream": name},
    )
    assert refused.status_code in (401, 403), refused.text
    assert "ticket" not in refused.json()


@pytest.mark.parametrize("path", ["/topology/stream", "/api/tv5/ws"])
def test_a_websocket_refuses_a_header_token_whose_scope_does_not_hold_read(
    build: Any, path: str
) -> None:
    """A known token is not enough: the scope is checked before the socket is accepted."""
    client = build().client
    token_store.issue("nothing", "stream-no-scope-token-abcdefghij", "audit")
    token_store.tokens_path().write_text(
        token_store.tokens_path().read_text().replace('"scope": "audit"', '"scope": "bogus"')
    )
    with pytest.raises(WebSocketDisconnect) as refused:
        with client.websocket_connect(
            path,
            headers={"host": HOST, "authorization": "Bearer stream-no-scope-token-abcdefghij"},
            subprotocols=["nova-tdp-v1"],
        ):
            pass
    assert refused.value.code == 4401


@pytest.mark.parametrize("path", ["/api/runs/stream", "/metrics/stream"])
def test_the_query_token_opens_no_event_stream(build: Any, path: str) -> None:
    built = build()
    assert asyncio.run(_status(built.app, path, f"token={TOKEN}")) == 401


@pytest.mark.parametrize("path", ["/topology/stream", "/api/tv5/ws"])
def test_a_websocket_takes_the_server_token_in_the_header_only(build: Any, path: str) -> None:
    client = build().client
    bearer = {"host": HOST, "authorization": f"Bearer {TOKEN}"}
    with client.websocket_connect(path, headers=bearer, subprotocols=["nova-tdp-v1"]):
        pass
    with pytest.raises(WebSocketDisconnect) as refused:
        with client.websocket_connect(
            f"{path}?token={TOKEN}", headers={"host": HOST}, subprotocols=["nova-tdp-v1"]
        ):
            pass
    assert refused.value.code == 4401


# ---------------------------------------------------------------------------
# 3. Server logs carry no token or ticket
# ---------------------------------------------------------------------------


@pytest.fixture()
def served(build: Any) -> Iterator[tuple[Built, int]]:
    """The app behind a real uvicorn with its access log ON, as an embedder might run it."""
    # A plain import: where the dashboard is installed these are too, and this
    # test must run there, not skip.
    import uvicorn

    built = build()
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(
            built.app, log_config=None, access_log=True, log_level="info", lifespan="off",
            timeout_graceful_shutdown=2,
        )
    )
    thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.02)
    assert server.started
    try:
        yield built, port
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        sock.close()


def test_uvicorn_logs_carry_no_token_or_ticket(
    served: tuple[Built, int], caplog: pytest.LogCaptureFixture
) -> None:
    from websockets.sync import client as client_lib

    _built, port = served
    ticket = "not-a-real-ticket-0123456789"
    host = f"127.0.0.1:{port}"
    with caplog.at_level(logging.INFO):
        for logger in ("uvicorn.access", "uvicorn.error"):
            caplog.set_level(logging.INFO, logger=logger)
        for query in (f"ticket={ticket}", f"token={TOKEN}x"):
            with socket.create_connection(("127.0.0.1", port), timeout=5) as conn:
                conn.sendall(
                    f"GET /api/runs/stream?{query} HTTP/1.1\r\nHost: {host}\r\n"
                    "Connection: close\r\n\r\n".encode()
                )
                assert b" 401 " in conn.recv(64)
        # Refused now; its request line still reaches the log, which must redact it.
        with suppress(Exception):
            with client_lib.connect(f"ws://{host}/api/tv5/ws?token={TOKEN}", open_timeout=5):
                pass
        time.sleep(0.2)
    lines = [r.getMessage() for r in caplog.records if r.name.startswith("uvicorn")]
    assert any("/api/runs/stream" in line for line in lines), json.dumps(lines)
    assert any("/api/tv5/ws" in line for line in lines), json.dumps(lines)
    for secret in (TOKEN, ticket):
        assert not [line for line in lines if secret in line], lines


# ---------------------------------------------------------------------------
# 3. The run stream says it is alive in a way a browser can see
# ---------------------------------------------------------------------------


def test_the_run_stream_sends_a_named_heartbeat_event(
    build: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """An SSE comment is invisible to ``EventSource``: a stream that went quiet could
    never be told from a stream with nothing to say. A named event is delivered."""
    monkeypatch.setattr(app_module, "RUN_STREAM_HEARTBEAT_SECONDS", 0.05)
    built = build()

    async def scenario() -> bytes:
        stream = Stream(built.app, "/api/runs/stream", headers=BEARER)
        try:
            assert await stream.started() == 200
            async with asyncio.timeout(WAIT_S):
                while b"event: heartbeat" not in stream.body:
                    await asyncio.sleep(0.02)
            return stream.body
        finally:
            await stream.close()

    body = asyncio.run(scenario())
    assert b"event: heartbeat\ndata: {}\n\n" in body
    # It is not a run: an old client's onmessage never sees it.
    assert not any(
        line.startswith(b"data: ") and line != b"data: {}" for line in body.split(b"\n")
    )
