"""``nova kg ingest --source nats`` and ``nova collector rebuild`` with a URL that cannot work.

As for ``nova lineage consume``: a host name that does not exist ends the first connection at
its first attempt, a server that may still be starting is tried as often as before. Through the
real nats-py client; only the socket layer below it is replaced.
"""

from __future__ import annotations

import asyncio
import json
import socket
import ssl
from pathlib import Path

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app

pytest.importorskip("nats")
pytest.importorskip("kuzu")

URL = "nats://user:" + "hidden" + "-word@nowhere.invalid:4222"
CONSUME = ["lineage", "consume", "--nats-url"]
KG_INGEST = ["kg", "ingest", "--source", "nats", "--path", "kg.kuzu", "--nats-url"]
REBUILD = ["collector", "rebuild", "--target", "out", "--nats-url"]
ALL = pytest.mark.parametrize(
    "command", [CONSUME, KG_INGEST, REBUILD], ids=["consume", "kg ingest", "rebuild"]
)
NO_SUCH_NAME = socket.gaierror(socket.EAI_NONAME, "Name or service not known")


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home" / "nf"))
    for name in ("NOVA_NATS_URL", "NOVA_KUZU_PATH", "NOVA_NATS_STREAM", "NOVA_NATS_SUBJECT"):
        monkeypatch.delenv(name, raising=False)


def _attempts(monkeypatch: pytest.MonkeyPatch, command: list[str], error: Exception) -> tuple[int, str]:
    """Run *command* on a network that answers with *error*; no pause is waited for."""
    attempts = 0
    real_sleep = asyncio.sleep

    async def open_connection(*_: object, **__: object) -> None:
        nonlocal attempts
        attempts += 1
        raise error

    async def sleep(_delay: float, *_: object) -> None:
        await real_sleep(0)

    monkeypatch.setattr(asyncio, "open_connection", open_connection)
    monkeypatch.setattr(asyncio, "sleep", sleep)
    result = CliRunner().invoke(app, [*command, URL])
    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 1, result.output
    assert "Traceback" not in result.output and "hidden" not in result.output
    return attempts, " ".join(result.output.split())


@pytest.mark.parametrize("command", [KG_INGEST, REBUILD], ids=["kg ingest", "collector rebuild"])
@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (NO_SUCH_NAME, "its host name does not exist"),
        (UnicodeError("label too long"), "it does not hold a usable host name"),
    ],
    ids=["no such name", "not a host name"],
)
def test_a_url_that_cannot_work_is_refused_at_the_first_attempt(
    command: list[str], error: Exception, reason: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts, output = _attempts(monkeypatch, command, error)
    assert attempts == 1
    assert f"cannot use the NATS URL: {reason}. Check --nats-url" in output


@pytest.mark.parametrize(
    ("command", "expected"), [(KG_INGEST, 61), (REBUILD, 2)], ids=["kg ingest", "collector rebuild"]
)
def test_a_server_that_refuses_is_tried_as_often_as_before(
    command: list[str], expected: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempts, output = _attempts(monkeypatch, command, ConnectionRefusedError(111, "refused"))
    assert attempts == expected
    assert "NoServersError" in output


def _certificate_error() -> ssl.SSLCertVerificationError:
    error = ssl.SSLCertVerificationError(1, "certificate verify failed: self-signed certificate")
    assert isinstance(error, ValueError)  # so it once passed for a bad host name
    return error


@ALL
@pytest.mark.parametrize("wrapped", [False, True], ids=["direct", "wrapped"])
def test_a_certificate_that_fails_verification_is_named_as_such(
    command: list[str], wrapped: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    error: Exception = _certificate_error()
    if wrapped:  # as the WebSocket client may do
        error, cause = OSError("cannot connect"), error
        error.__cause__ = cause
    attempts, output = _attempts(monkeypatch, command, error)
    assert attempts == 1
    assert "the server's TLS certificate could not be verified" in output
    assert "host name" not in output and "--nats-url" not in output


class _Writer:
    """The writing half of a connection that the broker resets once it is asked for a PONG."""

    def __init__(self, reader: asyncio.StreamReader) -> None:
        self._reader = reader

    def write(self, data: bytes) -> None:
        if b"PING" in data:
            self._reader.set_exception(ConnectionResetError(104, "reset by peer"))

    def writelines(self, _data: object) -> None: ...
    def close(self) -> None: ...
    async def drain(self) -> None: ...
    async def wait_closed(self) -> None: ...
    def is_closing(self) -> bool:
        return False


@pytest.mark.parametrize(
    ("command", "tries_again"),
    [(CONSUME, True), (KG_INGEST, True), (REBUILD, False)],
    ids=["consume", "kg ingest", "rebuild"],
)
def test_a_name_the_cluster_advertised_is_not_blamed_on_the_url(
    command: list[str], tries_again: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The broker names a server nobody can look up, then drops the connection."""
    info = b"INFO " + json.dumps({"connect_urls": ["internal.invalid:4222"]}).encode() + b"\r\n"
    tried: list[str] = []
    real_sleep = asyncio.sleep

    async def open_connection(host: str, *_: object, **__: object) -> tuple[object, _Writer]:
        tried.append(host)
        if host == "internal.invalid":
            raise NO_SUCH_NAME
        reader = asyncio.StreamReader()
        reader.feed_data(info)
        return reader, _Writer(reader)

    async def sleep(_delay: float, *_: object) -> None:
        await real_sleep(0)

    monkeypatch.setattr(asyncio, "open_connection", open_connection)
    monkeypatch.setattr(asyncio, "sleep", sleep)
    result = CliRunner().invoke(app, [*command, URL])
    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 1, result.output
    output = " ".join(result.output.split())
    assert "cannot use the NATS URL" not in output
    if tries_again:
        assert "internal.invalid" in tried
        assert tried.count("nowhere.invalid") > 2
