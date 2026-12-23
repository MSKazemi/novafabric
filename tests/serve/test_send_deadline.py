"""``nova serve`` closes a connection whose response makes no progress.

Real uvicorn on a loopback socket: the property is about what the transport and
the kernel still hold, which no in-process test client has.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import datetime
import ipaddress
import json
import logging
import socket
import ssl
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID
from typer.testing import CliRunner

from novafabric.serve.send_deadline import (
    DEFAULT_SEND_TIMEOUT_S,
    ENV_SEND_TIMEOUT_S,
    send_deadline_protocol,
    send_timeout_seconds,
)

#: More than the kernel's send buffer takes, so that the server has to keep some.
BIG = 16 * 1024 * 1024
TIMEOUT_S = 0.5


async def _app(scope: dict[str, Any], receive: Any, send: Any) -> None:
    if scope["type"] == "websocket":
        await receive()
        await send({"type": "websocket.accept"})
        if scope["path"] == "/ws-big":
            await send({"type": "websocket.send", "bytes": b"x" * BIG})
        else:
            for number in range(3):
                await asyncio.sleep(TIMEOUT_S * 2)
                await send({"type": "websocket.send", "text": str(number)})
        with contextlib.suppress(Exception):
            while (await receive())["type"] != "websocket.disconnect":
                pass
        return
    if scope["type"] != "http":
        return
    path = scope["path"]
    headers = [(b"content-type", b"application/octet-stream")]
    if path != "/events":
        headers.append((b"content-length", str(BIG).encode()))
    await send({"type": "http.response.start", "status": 200, "headers": headers})
    if path == "/big":  # one message, as a JSONResponse sends it
        await send({"type": "http.response.body", "body": b"x" * BIG})
    elif path == "/chunks":  # as a StreamingResponse or a download sends it
        for _ in range(BIG // 65536):
            await send({"type": "http.response.body", "body": b"x" * 65536, "more_body": True})
        await send({"type": "http.response.body", "body": b""})
    else:  # an event stream that is quiet for longer than the timeout
        for number in range(3):
            await asyncio.sleep(TIMEOUT_S * 2)
            body = f"data: {number}\n\n".encode()
            await send({"type": "http.response.body", "body": body, "more_body": True})
        await send({"type": "http.response.body", "body": b""})


@pytest.fixture(scope="module")
def certificate(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, Path]:
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    folder = tmp_path_factory.mktemp("tls")
    (folder / "cert.pem").write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    (folder / "key.pem").write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return folder / "cert.pem", folder / "key.pem"


class Served:
    def __init__(self, server: uvicorn.Server, port: int, tls: bool) -> None:
        self.server, self.port, self.tls = server, port, tls

    def connect(self, request_path: str, *, extra: str = "") -> socket.socket:
        """A connection with a small receive window that has asked and not read."""
        raw = socket.socket()
        raw.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 64 * 1024)
        raw.settimeout(20)
        raw.connect(("127.0.0.1", self.port))
        client: socket.socket = raw
        if self.tls:
            context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            context.minimum_version = ssl.TLSVersion.TLSv1_2
            context.check_hostname = False
            context.verify_mode = ssl.CERT_NONE
            client = context.wrap_socket(raw)
        client.sendall(
            f"GET {request_path} HTTP/1.1\r\nHost: localhost\r\n{extra}\r\n".encode()
        )
        return client

    def open_connections(self) -> int:
        return len(self.server.server_state.connections)

    def wait_until_closed(self, within_s: float) -> bool:
        deadline = time.monotonic() + within_s
        time.sleep(0.1)
        while self.open_connections():
            if time.monotonic() > deadline:
                return False
            time.sleep(0.05)
        return True


@contextlib.contextmanager
def serving(
    app: Any, *, loop: str = "auto", certificate: tuple[Path, Path] | None = None,
    timeout_s: float = TIMEOUT_S,
) -> Iterator[Served]:
    config = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=0,
        loop=loop,
        http=send_deadline_protocol(timeout_s) if timeout_s else "auto",
        log_level="warning",
        lifespan="off",
        ssl_certfile=str(certificate[0]) if certificate else None,
        ssl_keyfile=str(certificate[1]) if certificate else None,
        timeout_graceful_shutdown=2,
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 20
        while not server.started:
            assert thread.is_alive() and time.monotonic() < deadline, "server did not start"
            time.sleep(0.01)
        port = server.servers[0].sockets[0].getsockname()[1]
        yield Served(server, port, certificate is not None)
    finally:
        server.should_exit = True
        thread.join(20)
        assert not thread.is_alive(), "server did not stop"


@pytest.fixture(params=["auto", "asyncio"])
def loop(request: pytest.FixtureRequest) -> str:
    return str(request.param)


@pytest.fixture(params=["plain", "tls"])
def scheme(
    request: pytest.FixtureRequest, certificate: tuple[Path, Path]
) -> tuple[Path, Path] | None:
    return certificate if request.param == "tls" else None


@pytest.mark.parametrize("path", ["/big", "/chunks"])
def test_a_client_that_stops_reading_is_disconnected(
    path: str, loop: str, scheme: tuple[Path, Path] | None, caplog: pytest.LogCaptureFixture
) -> None:
    with (
        caplog.at_level(logging.WARNING, logger="novafabric.serve.send_deadline"),
        serving(_app, loop=loop, certificate=scheme) as served,
    ):
        client = served.connect(path)
        try:
            # Under the 5 s after which uvicorn closes an idle connection: that
            # close waits for the unsent bytes, so it would not end this one.
            assert served.wait_until_closed(4.0)
        finally:
            client.close()
    assert "made no progress" in caplog.text


def test_uvicorn_alone_keeps_a_stalled_send() -> None:
    """The control for the test above: its oracle does see the defect."""
    with serving(_app, timeout_s=0) as served:
        client = served.connect("/big")
        try:
            assert not served.wait_until_closed(8.0)
        finally:
            client.close()


@pytest.mark.parametrize("path", ["/big", "/chunks"])
def test_a_slow_client_that_keeps_reading_gets_everything(
    path: str, loop: str, scheme: tuple[Path, Path] | None
) -> None:
    with serving(_app, loop=loop, certificate=scheme) as served:
        client = served.connect(path, extra="Connection: close\r\n")
        started = time.monotonic()
        received = bytearray()
        with client:
            while True:
                time.sleep(0.05)
                wanted = 256 * 1024
                while wanted > 0:
                    data = client.recv(wanted)
                    if not data:
                        break
                    received += data
                    wanted -= len(data)
                if wanted > 0:
                    break
        took = time.monotonic() - started
    assert len(received.partition(b"\r\n\r\n")[2]) >= BIG
    assert received.count(b"x") >= BIG
    assert took > TIMEOUT_S * 3


def test_a_quiet_event_stream_is_not_a_stalled_send() -> None:
    with serving(_app) as served:
        with served.connect("/events", extra="Connection: close\r\n") as client:
            received = bytearray()
            while data := client.recv(65536):
                received += data
    for number in range(3):
        assert f"data: {number}".encode() in received


_UPGRADE = (
    "Upgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Version: 13\r\n"
    f"Sec-WebSocket-Key: {base64.b64encode(b'0123456789abcdef').decode()}\r\n"
)


def test_a_stalled_websocket_is_disconnected() -> None:
    with serving(_app) as served:
        client = served.connect("/ws-big", extra=_UPGRADE)
        try:
            assert served.wait_until_closed(4.0)
        finally:
            client.close()


def test_a_quiet_websocket_stays_open() -> None:
    from websockets.sync.client import connect

    with serving(_app) as served:
        with connect(f"ws://127.0.0.1:{served.port}/ws") as websocket:
            assert [websocket.recv(timeout=10) for _ in range(3)] == ["0", "1", "2"]


def test_a_stalled_report_gives_its_place_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """``GET /api/diff`` behind the cap: the stalled send ends, the next one is answered."""
    from novafabric.serve.app import create_app
    from novafabric.serve.unsent import ENV_MAX_UNSENT_REPORTS

    monkeypatch.setenv(ENV_MAX_UNSENT_REPORTS, "1")
    token = "test-token-1234567890abcdef"
    # A comparison of about 30 MB: far more than the kernel buffers take.
    for name in ("run-a", "run-b"):
        capsule = tmp_path / "runs" / name
        capsule.mkdir(parents=True)
        (capsule / "capsule.yaml").write_text(f"run_id: {name}\n")
        (capsule / "env.lock").write_text("")
        (capsule / "model-calls.jsonl").write_text("")
        (capsule / "tool-calls.jsonl").write_text(
            "".join(
                json.dumps({"tool_call_id": f"tc-{i}", "tool_name": name + "n" * 4000}) + "\n"
                for i in range(2000)
            )
        )
    app = create_app(
        token=token, capsule_dir=tmp_path / "runs", db_path=tmp_path / "registry.db",
        static_dir=None,
    )
    auth = f"Authorization: Bearer {token}\r\nConnection: close\r\n"
    path = "/api/diff?run_a=run-a&run_b=run-b"

    def status(client: socket.socket) -> int:
        return int(client.recv(32).split()[1])

    with serving(app, timeout_s=1.5) as served:
        stalled = served.connect(path, extra=auth)
        try:
            assert status(stalled) == 200
            with served.connect(path, extra=auth) as refused:
                assert status(refused) == 503
            deadline = time.monotonic() + 15
            while True:
                with served.connect(path, extra=auth) as again:
                    answered = status(again)
                    if answered == 200:
                        while again.recv(1 << 20):
                            pass
                        break
                assert answered == 503 and time.monotonic() < deadline
                time.sleep(0.2)
        finally:
            stalled.close()


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (None, DEFAULT_SEND_TIMEOUT_S),
        ("", DEFAULT_SEND_TIMEOUT_S),
        ("5", 5.0),
        ("0", 0.0),
        ("-1", DEFAULT_SEND_TIMEOUT_S),
        ("soon", DEFAULT_SEND_TIMEOUT_S),
    ],
)
def test_the_timeout_setting(
    raw: str | None, expected: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    if raw is None:
        monkeypatch.delenv(ENV_SEND_TIMEOUT_S, raising=False)
    else:
        monkeypatch.setenv(ENV_SEND_TIMEOUT_S, raw)
    assert send_timeout_seconds() == expected


@pytest.mark.parametrize(("raw", "installed"), [(None, True), ("0", False)])
def test_nova_serve_runs_with_the_send_timeout(
    raw: str | None, installed: bool, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.cli.main import app as cli

    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    if raw is None:
        monkeypatch.delenv(ENV_SEND_TIMEOUT_S, raising=False)
    else:
        monkeypatch.setenv(ENV_SEND_TIMEOUT_S, raw)
    seen: dict[str, Any] = {}
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: seen.update(k))

    result = CliRunner().invoke(cli, ["serve", "--experimental", "--no-browser"])

    assert result.exit_code == 0, result.output
    assert isinstance(seen["http"], type) is installed
    if not installed:
        assert seen["http"] == "auto"
