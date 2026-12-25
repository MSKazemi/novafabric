"""A client that hangs up, an explicit default NATS URL, unusable tokens, blank names."""

from __future__ import annotations

import socket
import socketserver
import struct
import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric import _paths
from novafabric._token_env import UnusableTokenError
from novafabric.cli.main import app

runner = CliRunner()

RUN_ID = "01HXTEST000000000000000000"


@pytest.fixture(autouse=True)
def _isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home" / "nf"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.setenv("NOVAFABRIC_DASHBOARD_AUDIT_FILE", str(tmp_path / "dashboard.jsonl"))
    for name in (
        "NOVAFABRIC_SERVER_TOKEN",
        "NOVAFABRIC_SERVE_TOKEN",
        "NOVAFABRIC_DB_PATH",
        "NOVA_NATS_URL",
        "NOVA_OIDC_ISSUER",
        "NOVA_OIDC_CLIENT_ID",
    ):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "home" / "nf").mkdir(parents=True)


# ── a client that hangs up early ────────────────────────────────────────────


class _SlowUpstream(BaseHTTPRequestHandler):
    release: threading.Event

    def do_POST(self) -> None:  # noqa: N802
        self.rfile.read(int(self.headers.get("Content-Length") or 0))
        self.release.wait(10)
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", "2")
        self.end_headers()
        self.wfile.write(b"{}")

    def log_message(self, fmt: str, *args: Any) -> None:
        return


@pytest.fixture
def upstream() -> Iterator[tuple[str, threading.Event]]:
    release = threading.Event()
    handler = type("Upstream", (_SlowUpstream,), {"release": release})
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", release
    release.set()
    server.shutdown()
    server.server_close()


def _proxy(kind: str, url: str, tmp_path: Path) -> Any:
    from novafabric.capture.capsule import CapsuleWriter
    from novafabric.proxy.api_proxy import ApiProxy
    from novafabric.proxy.mcp_proxy import MCPHttpProxy

    writer = CapsuleWriter(run_id=RUN_ID, base_dir=tmp_path / "capsules")
    writer.open()
    cls: Any = ApiProxy if kind == "api" else MCPHttpProxy
    proxy = cls(
        listen_host="127.0.0.1", listen_port=0, upstream_url=url,
        writer=writer, parent_span_id="0" * 16,
    )
    threading.Thread(target=proxy.run, daemon=True).start()
    deadline = time.monotonic() + 10
    while proxy._server is None and time.monotonic() < deadline:
        time.sleep(0.01)
    assert proxy._server is not None, "proxy did not start"
    return proxy


def _watch(monkeypatch: pytest.MonkeyPatch, port: int) -> tuple[list[Any], threading.Event]:
    """What the server on *port* reports as unhandled, and when its request ended."""
    unhandled: list[Any] = []
    done = threading.Event()
    real_shutdown_request = socketserver.TCPServer.shutdown_request

    def handle_error(server: Any, request: Any, address: Any) -> None:
        unhandled.append(address)

    def shutdown_request(server: Any, request: Any) -> None:
        real_shutdown_request(server, request)
        if server.server_address[1] == port:
            done.set()

    monkeypatch.setattr(socketserver.BaseServer, "handle_error", handle_error)
    monkeypatch.setattr(socketserver.TCPServer, "shutdown_request", shutdown_request)
    return unhandled, done


def _reset(conn: socket.socket) -> None:
    """Close with a reset, as a client that is killed does."""
    conn.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack("ii", 1, 0))
    conn.close()


@pytest.mark.parametrize("kind", ["api", "mcp"])
@pytest.mark.parametrize("sent", [b'{"model"', b""])
def test_a_client_that_hangs_up_mid_request_is_not_a_traceback(
    kind: str,
    sent: bytes,
    upstream: tuple[str, threading.Event],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proxy = _proxy(kind, upstream[0], tmp_path)
    port = proxy._server.server_address[1]
    unhandled, done = _watch(monkeypatch, port)
    conn = socket.create_connection(("127.0.0.1", port), 5)
    head = f"POST /v1/x HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nContent-Length: 100\r\n\r\n"
    conn.sendall(head.encode() + sent)
    time.sleep(0.2)
    _reset(conn)
    assert done.wait(10)
    proxy._server.shutdown()
    assert unhandled == []


def test_a_client_that_leaves_before_the_answer_is_not_a_traceback(
    upstream: tuple[str, threading.Event], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    url, release = upstream
    proxy = _proxy("api", url, tmp_path)
    port = proxy._server.server_address[1]
    unhandled, done = _watch(monkeypatch, port)
    conn = socket.create_connection(("127.0.0.1", port), 5)
    head = f"POST /v1/x HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nContent-Length: 2\r\n\r\n"
    conn.sendall(head.encode() + b"{}")
    time.sleep(0.2)
    _reset(conn)
    time.sleep(0.2)
    release.set()
    assert done.wait(10)
    proxy._server.shutdown()
    assert unhandled == []
    # The call was made, so it is still recorded.
    calls = tmp_path / "capsules" / RUN_ID / "model-calls.jsonl"
    assert len(calls.read_text().splitlines()) == 1


# ── lineage consume ─────────────────────────────────────────────────────────


class _Reached(RuntimeError):
    pass


def test_lineage_consume_connects_to_the_default_url_when_it_is_named(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("nats")
    pytest.importorskip("kuzu")
    reached: list[str] = []

    async def connect(url: str, **kwargs: object) -> None:
        reached.append(url)
        raise _Reached("stop here")

    monkeypatch.setattr("novafabric.lineage.consumer.connect_for_command", connect)
    result = runner.invoke(app, ["lineage", "consume", "--nats-url", "nats://localhost:4222"])
    assert reached == ["nats://localhost:4222"], result.output


def test_lineage_consume_with_no_url_says_how_to_name_one() -> None:
    result = runner.invoke(app, ["lineage", "consume"])
    assert result.exit_code == 1, result.output
    assert "--nats-url" in " ".join(result.output.split())


# ── tokens no HTTP header can carry ─────────────────────────────────────────


def test_serve_names_a_token_file_that_is_not_utf8() -> None:
    from novafabric.serve.auth import generate_token

    _paths.serve_token_path().write_bytes(b"\xff\xfesecretpart\n")
    with pytest.raises(UnusableTokenError) as caught:
        generate_token()
    assert str(_paths.serve_token_path()) in str(caught.value)
    assert "secretpart" not in str(caught.value)


@pytest.mark.parametrize("value", ["a\x01secretpart", "caf\u00e9-secretpart", "one\ntwo-secretpart"])
def test_an_environment_token_no_header_can_carry_is_refused(
    value: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.serve import auth
    from novafabric.server import local_token

    for name, read in (
        ("NOVAFABRIC_SERVE_TOKEN", auth.generate_token),
        ("NOVAFABRIC_SERVER_TOKEN", local_token.generate_token),
        ("NOVAFABRIC_SERVER_TOKEN", local_token.ensure_local_token),
    ):
        monkeypatch.setenv(name, value)
        with pytest.raises(UnusableTokenError) as caught:
            read()
        assert name in str(caught.value)
        assert "secretpart" not in str(caught.value)


def test_server_start_refuses_an_environment_token_no_header_can_carry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    uvicorn = pytest.importorskip("uvicorn")

    def no_listener(*args: object, **kwargs: object) -> None:
        raise AssertionError("the server started with an unusable token")

    monkeypatch.setattr(uvicorn, "run", no_listener)
    monkeypatch.setenv("NOVAFABRIC_SERVER_TOKEN", "a\x01secretpart")
    result = runner.invoke(app, ["server", "start"])
    assert result.exit_code == 2, (result.output, result.exception)
    assert "NOVAFABRIC_SERVER_TOKEN" in result.output
    assert "secretpart" not in result.output


def test_server_preflight_fails_an_environment_token_no_header_can_carry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pytest.importorskip("uvicorn")
    monkeypatch.setenv("NOVAFABRIC_SERVER_TOKEN", "a\x01secretpart")
    result = runner.invoke(app, ["doctor", "--check-server"])
    assert result.exit_code == 1, result.output
    assert "cannot carry" in " ".join(result.output.split()), result.output
    assert "secretpart" not in result.output


@pytest.mark.parametrize("content", [b"\xff\xfesecretpart\n", b"a\x01secretpart\n"])
def test_a_scoped_link_is_not_signed_with_an_unusable_token(content: bytes) -> None:
    from novafabric.cli.serve import _issued_link
    from novafabric.serve.link_files import link_dir

    _paths.serve_token_path().write_bytes(content)
    with pytest.raises(UnusableTokenError) as caught:
        _issued_link(link_dir(), "read")
    assert str(_paths.serve_token_path()) in str(caught.value)
    assert "secretpart" not in str(caught.value)


# ── blank names over HTTP ───────────────────────────────────────────────────

_TOKEN = "test-local-token-blank-names"
_ADMIN = {"Authorization": f"Bearer {_TOKEN}"}


def _server(tmp_path: Path) -> Any:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.server.app import create_app
    from novafabric.server.config import ServerConfig

    config = ServerConfig(db_path=str(tmp_path / "registry.db"), local_token=_TOKEN)
    return TestClient(create_app(config), raise_server_exceptions=False)


@pytest.mark.parametrize("name", ["", "   ", "\t\n"])
def test_server_answers_422_to_a_blank_name(name: str, tmp_path: Path) -> None:
    from novafabric.server import api_keys, rbac_store

    with _server(tmp_path) as client:
        for path, body in (
            ("/v0/admin/roles", {"subject": name, "role": "reader"}),
            ("/v0/api-keys", {"owner": name, "roles": ["reader"]}),
        ):
            response = client.post(path, json=body, headers=_ADMIN)
            assert response.status_code == 422, (path, response.text)
    db = tmp_path / "registry.db"
    assert rbac_store.list_assignments(db_path=db) == []
    assert api_keys.list_keys(db_path=db) == []


def test_server_still_revokes_a_blank_name_an_earlier_version_stored(tmp_path: Path) -> None:
    from novafabric.server import rbac_store

    db = tmp_path / "registry.db"
    with _server(tmp_path) as client:
        rbac_store.assign_role("  ", "reader", "test", db_path=db)
        response = client.delete("/v0/admin/roles/%20%20/reader", headers=_ADMIN)
        assert response.status_code == 200, response.text
    assert rbac_store.list_assignments(db_path=db) == []


@pytest.mark.parametrize("name", ["", "   "])
def test_dashboard_answers_422_to_a_blank_name(name: str, tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app
    from novafabric.server import rbac_store

    db = tmp_path / "registry.db"
    client = TestClient(create_app(token=_TOKEN, capsule_dir=tmp_path / "runs", db_path=db))
    headers = {**_ADMIN, "host": "127.0.0.1:4321"}
    body = {"subject": name, "role": "reader"}
    response = client.post("/api/admin/roles", json=body, headers=headers)
    assert response.status_code == 422, response.text
    assert rbac_store.list_assignments() == []


def test_server_answers_422_to_a_blank_principal_and_still_removes_one(tmp_path: Path) -> None:
    from novafabric.server import workspace_store

    db = tmp_path / "registry.db"
    with _server(tmp_path) as client:
        orgs = client.get("/v0/orgs", headers=_ADMIN)
        body = {"org_id": orgs.json()["orgs"][0]["id"], "slug": "w", "name": "w"}
        workspace = client.post("/v0/workspaces", json=body, headers=_ADMIN)
        ws_id = workspace.json()["workspace"]["id"]
        path = f"/v0/workspaces/{ws_id}/memberships"
        refused = client.post(path, json={"principal": "  ", "role": "reader"}, headers=_ADMIN)
        assert refused.status_code == 422, refused.text
        # An earlier version could store one.
        workspace_store.add_membership("  ", "workspace", ws_id, "reader", "test", db_path=db)
        removed = client.delete(f"{path}/%20%20/reader", headers=_ADMIN)
        assert removed.status_code == 200, removed.text


# ── a stored server token that cannot be used ──────────────────────────────


@pytest.mark.parametrize("extra", [[], ["--workers", "2", "--backend", "postgres"]])
def test_server_start_refuses_an_unusable_token_file_before_any_worker(
    extra: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    uvicorn = pytest.importorskip("uvicorn")

    def no_listener(*args: object, **kwargs: object) -> None:
        raise AssertionError("the server started with an unusable token")

    monkeypatch.setattr(uvicorn, "run", no_listener)
    monkeypatch.setattr("novafabric.cli.server._launch_workers", no_listener)
    if extra:
        monkeypatch.setenv("NOVAFABRIC_POSTGRES_DSN", "postgresql://127.0.0.1:1/none")
    _paths.server_token_path().write_bytes(b"a\x01secretpart\n")
    result = runner.invoke(app, ["server", "start", *extra])
    assert result.exit_code == 2, (result.output, result.exception)
    lines = [line for line in result.output.splitlines() if "Refusing to start" in line]
    assert len(lines) == 1, result.output
    assert str(_paths.server_token_path()) in lines[0]
    assert "NOVAFABRIC_SERVER_TOKEN" in lines[0]
    assert "secretpart" not in result.output


def test_a_worker_started_over_an_unusable_token_file_stops_the_server(
    caplog: pytest.LogCaptureFixture,
) -> None:
    pytest.importorskip("fastapi")
    from novafabric.server.factory import make_app

    _paths.server_token_path().write_bytes(b"a\x01secretpart\n")
    with pytest.raises(SystemExit) as stopped:
        make_app()
    # uvicorn's STARTUP_FAILURE: the supervisor stops instead of restarting the worker.
    assert stopped.value.code == 3
    assert str(_paths.server_token_path()) in caplog.text
    assert "secretpart" not in caplog.text


def test_an_app_that_resolves_the_token_on_a_request_answers_401(tmp_path: Path) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.server.app import create_app
    from novafabric.server.config import ServerConfig

    _paths.server_token_path().write_bytes(b"a\x01secretpart\n")
    config = ServerConfig(db_path=str(tmp_path / "registry.db"))
    with TestClient(create_app(config), raise_server_exceptions=False) as client:
        response = client.get("/v0/assets", headers=_ADMIN)
    assert response.status_code == 401, response.text
    assert "secretpart" not in response.text
