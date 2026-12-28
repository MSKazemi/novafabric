"""An OpenLineage endpoint that answers a little at a time must not hold the caller.

``urlopen(timeout=)`` bounds each socket read, so a capture waited for as long as
the endpoint kept sending, and never started its workload. Each POST now has a
total deadline.
"""
from __future__ import annotations

import socket
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.lineage._ol_transport import (
    DeadlineExceededError,
    emit_http,
    emit_if_configured,
)

_SECRET = "s3cret-token-value"
_EVENTS: list[dict[str, Any]] = [{"eventType": "START"}]
_OK = b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\n\r\n"


def _read_request(connection: socket.socket) -> None:
    """The whole request: closing with a body still unread would reset the connection."""
    data = b""
    while chunk := connection.recv(65536):
        data += chunk
        head, separator, body = data.partition(b"\r\n\r\n")
        if not separator:
            continue
        length = 0
        for line in head.lower().split(b"\r\n"):
            if line.startswith(b"content-length:"):
                length = int(line.split(b":", 1)[1])
        if len(body) >= length:
            return


class _Stub:
    """A loopback endpoint: ``trickle`` never finishes its headers, ``silent`` sends
    nothing, ``ok`` answers at once."""

    def __init__(self, mode: str) -> None:
        self._mode = mode
        self._stop = threading.Event()
        self._server = socket.create_server(("127.0.0.1", 0))
        self._server.settimeout(0.1)
        self.url = f"http://127.0.0.1:{self._server.getsockname()[1]}"
        self.requests = 0
        self._threads = [threading.Thread(target=self._accept, daemon=True)]
        self._threads[0].start()

    def _accept(self) -> None:
        while not self._stop.is_set():
            try:
                connection, _ = self._server.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            thread = threading.Thread(target=self._answer, args=(connection,), daemon=True)
            self._threads.append(thread)
            thread.start()

    def _answer(self, connection: socket.socket) -> None:
        with connection:
            try:
                connection.settimeout(10)
                _read_request(connection)
                self.requests += 1
                if self._mode == "ok":
                    connection.sendall(_OK)
                    return
                if self._mode == "trickle":
                    connection.sendall(b"HTTP/1.1 200 OK\r\nX-Pad: ")
                while not self._stop.wait(0.1):
                    if self._mode == "trickle":
                        connection.sendall(b"a")
            except OSError:
                pass  # the client gave up

    def close(self) -> None:
        self._stop.set()
        self._server.close()
        for thread in self._threads:
            thread.join(5)


@pytest.fixture(autouse=True)
def _no_proxy(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)
    monkeypatch.delenv("OPENLINEAGE_URL", raising=False)
    monkeypatch.delenv("OPENLINEAGE_FILE", raising=False)


@pytest.fixture
def stub(request: pytest.FixtureRequest) -> Iterator[_Stub]:
    server = _Stub(request.param)
    yield server
    server.close()


@pytest.mark.parametrize("stub", ["trickle", "silent"], indirect=True)
def test_a_post_has_a_total_deadline(stub: _Stub) -> None:
    started = time.monotonic()
    with pytest.raises(DeadlineExceededError):
        emit_http(_EVENTS * 2, stub.url, deadline_s=0.5)
    assert time.monotonic() - started < 3
    assert stub.requests == 1  # the later event is not sent


@pytest.mark.parametrize("stub", ["trickle"], indirect=True)
def test_a_missed_deadline_is_a_warning_without_the_url_secret(
    stub: _Stub, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("OPENLINEAGE_URL", f"{stub.url}/base?token={_SECRET}")
    assert emit_if_configured(_EVENTS, deadline_s=0.5) is True
    err = capsys.readouterr().err
    assert "no answer within the 0.5s deadline" in err
    assert _SECRET not in err


@pytest.mark.parametrize("stub", ["ok"], indirect=True)
def test_an_answer_in_time_is_delivered(
    stub: _Stub, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("OPENLINEAGE_URL", stub.url)
    assert emit_if_configured(_EVENTS * 2) is False
    assert stub.requests == 2
    assert capsys.readouterr().err == ""


@pytest.mark.parametrize("stub", ["trickle"], indirect=True)
def test_a_proxy_that_trickles_its_connect_reply_is_cut_off(
    stub: _Stub, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", stub.url)
    started = time.monotonic()
    with pytest.raises(DeadlineExceededError):
        emit_http(_EVENTS, "https://127.0.0.1:1", deadline_s=0.5)
    assert time.monotonic() - started < 3


@pytest.mark.parametrize("stub", ["trickle"], indirect=True)
def test_capture_runs_the_workload_and_waits_less_the_second_time(
    stub: _Stub,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("OPENLINEAGE_URL", stub.url)
    marker = tmp_path / "ran"
    command = [sys.executable, "-c", f"open({str(marker)!r}, 'w').close()"]

    started = time.monotonic()
    result = CaptureOrchestrator(base_dir=tmp_path / "runs").run(command=command)

    assert result.exit_code == 0
    assert marker.exists()
    assert time.monotonic() - started < 30
    err = capsys.readouterr().err
    assert "no answer within the 5s deadline" in err
    assert "no answer within the 1s deadline" in err
    assert stub.requests == 2
