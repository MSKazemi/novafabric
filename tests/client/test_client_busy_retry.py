"""A ``POST`` the server turned away before running it is sent again.

``nova server`` marks such a ``503`` with ``X-Nova-Admission: busy``. Without the
mark the client cannot know whether the request had an effect, and leaves a
``POST`` alone.
"""

from __future__ import annotations

import io
import os
import socket
import threading
import time
import zipfile
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
import yaml

from novafabric.client import (
    NovaFabricClient,
    NovaFabricTransportError,
    RetryConfig,
    ServerBusyError,
    ServerError,
)

from .conftest import ScriptedTransport

SCORE = {"score_id": "s-1", "name": "accuracy", "value": 1.0}
CAPSULE = {
    "run_id": "01JBUSYRETRY0000000000000A",
    "status": "success",
    "created_at": "2026-01-01T00:00:00Z",
}


def _busy(retry_after: str | None = "5", *, status: int = 503, mark: str | None = "busy") -> Any:
    headers = {}
    if retry_after is not None:
        headers["Retry-After"] = retry_after
    if mark is not None:
        headers["X-Nova-Admission"] = mark
    envelope = {"error": {"code": "server_busy", "message": "busy", "details": {}}}
    return httpx.Response(status, json=envelope, headers=headers)


def _stored() -> httpx.Response:
    return httpx.Response(201, json=CAPSULE)


def _client(transport: httpx.BaseTransport, **retry: Any) -> NovaFabricClient:
    retry.setdefault("jitter", "none")
    return NovaFabricClient(
        "http://x.example/v0", transport=transport, retries=RetryConfig(**retry)
    )


def _upload(client: NovaFabricClient) -> Any:
    return client.upload_capsule(b"zip-bytes" * 1000)


def _score(client: NovaFabricClient) -> Any:
    return client.submit_score("run", dict(SCORE))


class TestPostRefusedBeforeItRan:
    def test_an_upload_is_sent_again_in_full(self, no_sleep: list[float]) -> None:
        transport = ScriptedTransport(_busy(), _stored())

        result = _upload(_client(transport))

        assert result.data.run_id == CAPSULE["run_id"]
        assert no_sleep == [5.0]
        first, second = (request.content for request in transport.requests)
        assert b"zip-bytes" * 1000 in first
        assert b"zip-bytes" * 1000 in second
        assert len(first) == len(second)

    def test_a_score_is_sent_again_unchanged(self, no_sleep: list[float]) -> None:
        transport = ScriptedTransport(_busy(), httpx.Response(200))

        assert _score(_client(transport)).meta.status == 200

        first, second = (request.content for request in transport.requests)
        assert first == second != b""

    @pytest.mark.parametrize("send", [_upload, _score], ids=["upload", "score"])
    def test_three_tries_then_a_named_error(
        self, no_sleep: list[float], send: Callable[[NovaFabricClient], Any]
    ) -> None:
        transport = ScriptedTransport(_busy("7"))

        with pytest.raises(ServerBusyError) as raised:
            send(_client(transport, max_attempts=10))

        assert len(transport.requests) == 3
        assert no_sleep == [7.0, 7.0]
        error = raised.value
        assert isinstance(error, ServerError)
        assert (error.status, error.code) == (503, "server_busy")
        assert (error.attempts, error.retry_after) == (3, 7.0)

    def test_fewer_attempts_are_honoured(self, no_sleep: list[float]) -> None:
        transport = ScriptedTransport(_busy())

        with pytest.raises(ServerBusyError) as raised:
            _upload(_client(transport, max_attempts=1))

        assert (len(transport.requests), no_sleep, raised.value.attempts) == (1, [], 1)

    def test_dropping_503_from_the_policy_disables_it(self, no_sleep: list[float]) -> None:
        transport = ScriptedTransport(_busy())

        with pytest.raises(ServerBusyError):
            _upload(_client(transport, retry_statuses=(429,)))

        assert len(transport.requests) == 1


class TestPostLeftAlone:
    @pytest.mark.parametrize(
        "response",
        [
            _busy(mark=None),
            _busy(mark="overloaded"),
            _busy(status=429),
            _busy(status=502),
            _busy(status=500),
        ],
        ids=["no-mark", "other-mark", "429", "502", "500"],
    )
    def test_anything_but_a_marked_503_is_not_retried(
        self, no_sleep: list[float], response: httpx.Response
    ) -> None:
        transport = ScriptedTransport(response)

        with pytest.raises(Exception) as raised:
            _upload(_client(transport))

        assert not isinstance(raised.value, ServerBusyError)
        assert (len(transport.requests), no_sleep) == (1, [])

    def test_a_connect_failure_is_not_retried(self, no_sleep: list[float]) -> None:
        transport = ScriptedTransport(httpx.ConnectError("refused"))

        with pytest.raises(NovaFabricTransportError):
            _upload(_client(transport))

        assert len(transport.requests) == 1


class TestTheWait:
    @pytest.mark.parametrize(
        ("header", "expected"),
        [
            (None, [0.5, 1.0]),
            ("soon", [0.5, 1.0]),
            ("3600", [30.0, 30.0]),
            ("-4", [0.0, 0.0]),
        ],
        ids=["absent", "unreadable", "huge", "negative"],
    )
    def test_retry_after_is_capped_and_a_bad_one_falls_back(
        self, no_sleep: list[float], header: str | None, expected: list[float]
    ) -> None:
        with pytest.raises(ServerBusyError):
            _upload(_client(ScriptedTransport(_busy(header))))

        assert no_sleep == expected

    def test_jitter_only_lengthens_the_wait_the_server_asked_for(
        self, no_sleep: list[float]
    ) -> None:
        for _ in range(20):
            with pytest.raises(ServerBusyError):
                _upload(_client(ScriptedTransport(_busy("5")), jitter="full"))

        firsts, seconds = no_sleep[::2], no_sleep[1::2]
        assert all(5.0 <= delay <= 5.5 for delay in firsts)
        assert all(5.0 <= delay <= 6.0 for delay in seconds)
        assert len(set(no_sleep)) > 1

    def test_get_is_as_before(self, no_sleep: list[float]) -> None:
        transport = ScriptedTransport(_busy("3"))

        with pytest.raises(ServerError):
            _client(transport, max_attempts=5, jitter="full").list_capsules()

        assert len(transport.requests) == 5
        assert no_sleep == [3.0] * 4


# ---------- against a real server, body still on its way ----------

TOKEN = "local-token-" + "a" * 32


@contextmanager
def _serving(app: Any) -> Iterator[int]:
    uvicorn = pytest.importorskip("uvicorn")
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="critical"))
    thread = threading.Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 30
        while not server.started:
            assert thread.is_alive() and time.monotonic() < deadline, "server did not start"
            time.sleep(0.01)
        yield listener.getsockname()[1]
    finally:
        server.should_exit = True
        thread.join(20)
        listener.close()


def _half_sent_upload(port: int) -> socket.socket:
    """An upload the server has 4 KiB of and is waiting for the rest of."""
    head = (
        "POST /v0/capsules HTTP/1.1\r\nHost: 127.0.0.1\r\n"
        f"Authorization: Bearer {TOKEN}\r\n"
        "Content-Type: multipart/form-data; boundary=BB\r\nContent-Length: 100000\r\n\r\n"
    )
    conn = socket.create_connection(("127.0.0.1", port), timeout=20)
    conn.sendall(head.encode() + b"--BB\r\n" + b"z" * 4096)
    time.sleep(0.5)
    return conn


def _capsule_zip(padding: int) -> bytes:
    manifest = {**CAPSULE, "schema_version": "0.4.0"}
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_STORED) as archive:
        archive.writestr("capsule.yaml", yaml.safe_dump(manifest))
        archive.writestr("pad.bin", os.urandom(padding))
    return buffer.getvalue()


@pytest.mark.parametrize("frees_up", [True, False], ids=["room-again", "stays-busy"])
def test_a_large_upload_against_a_busy_server(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, frees_up: bool
) -> None:
    pytest.importorskip("fastapi")
    from novafabric.server import deps
    from novafabric.server.app import create_app
    from novafabric.server.config import ServerConfig

    config = ServerConfig.model_validate(
        {
            "db_path": str(tmp_path / "server.db"),
            "ingest": {"max_inflight_upload_bytes": 1024},
        }
    )
    config.local_token = TOKEN
    app = create_app(config)
    (tmp_path / "runs").mkdir()
    app.dependency_overrides[deps.get_capsule_dir] = lambda: tmp_path / "runs"
    payload = _capsule_zip(8 * 1024 * 1024)

    with _serving(app) as port:
        holder = _half_sent_upload(port)
        waits: list[float] = []

        def wait(delay: float) -> None:
            waits.append(delay)
            if frees_up:
                holder.close()
                time.sleep(0.5)

        monkeypatch.setattr("novafabric.client._client._sleep", wait)
        try:
            with NovaFabricClient(f"http://127.0.0.1:{port}/v0", token=TOKEN) as client:
                if frees_up:
                    summary = client.upload_capsule(payload).data
                    assert summary.run_id == CAPSULE["run_id"]
                    assert len(waits) == 1
                else:
                    with pytest.raises(ServerBusyError) as raised:
                        client.upload_capsule(payload)
                    assert (raised.value.attempts, len(waits)) == (3, 2)
        finally:
            holder.close()
    assert (tmp_path / "runs" / CAPSULE["run_id"]).is_dir() is frees_up
