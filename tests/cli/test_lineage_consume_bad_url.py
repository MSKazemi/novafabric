"""``nova lineage consume`` with a URL that can never work ends at the first attempt.

nats-py uses its reconnect settings (60 retries, 2 s apart) for the first connection too, so
a host name that does not exist kept the command waiting for two minutes. These tests go
through the real client; only the socket layer below it is replaced.
"""

from __future__ import annotations

import asyncio
import socket
from pathlib import Path
from unittest.mock import AsyncMock

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.lineage.consumer import LineageConsumer

pytest.importorskip("nats")
pytest.importorskip("kuzu")

NO_SUCH_NAME = socket.gaierror(socket.EAI_NONAME, "Name or service not known")


class _Network:
    """Refuses every connection with *error*; counts attempts and pauses, waits for none."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, error: Exception) -> None:
        self.attempts = 0
        self.pauses = 0
        real_sleep = asyncio.sleep

        async def open_connection(*_: object, **__: object) -> None:
            self.attempts += 1
            raise error

        async def sleep(_delay: float, *_: object) -> None:
            self.pauses += 1
            await real_sleep(0)

        monkeypatch.setattr(asyncio, "open_connection", open_connection)
        monkeypatch.setattr(asyncio, "sleep", sleep)


@pytest.fixture(autouse=True)
def _in_a_new_directory(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    for name in ("NOVA_NATS_URL", "NOVA_KUZU_PATH"):
        monkeypatch.delenv(name, raising=False)


def _consume(url: str) -> str:
    result = CliRunner().invoke(app, ["lineage", "consume", "--nats-url", url])
    assert isinstance(result.exception, SystemExit), result.exception
    assert result.exit_code == 1, result.output
    assert "Traceback" not in result.output
    return result.output


@pytest.mark.parametrize(
    "error",
    [
        NO_SUCH_NAME,
        UnicodeError("label too long"),
        ImportError("aiohttp is needed for WebSocket"),
    ],
    ids=["no such name", "not a host name", "missing package"],
)
def test_a_url_that_cannot_work_is_refused_at_the_first_attempt(
    error: Exception, monkeypatch: pytest.MonkeyPatch
) -> None:
    network = _Network(monkeypatch, error)
    output = _consume("nats://user:" + "hidden" + "-word@nowhere.invalid:4222")
    assert (network.attempts, network.pauses) == (1, 0)
    failed = [line for line in output.splitlines() if "failed:" in line]
    assert len(failed) == 1 and "--nats-url" in failed[0]
    assert "hidden" not in output


def test_a_name_error_wrapped_by_the_websocket_client_is_recognised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    wrapped = OSError("cannot connect")
    wrapped.__cause__ = NO_SUCH_NAME
    network = _Network(monkeypatch, wrapped)
    _consume("nats://nowhere.invalid")
    assert network.attempts == 1


@pytest.mark.parametrize(
    "error",
    [ConnectionRefusedError(111, "refused"), socket.gaierror(socket.EAI_AGAIN, "try again")],
    ids=["refused", "name server busy"],
)
def test_a_broker_that_may_still_start_is_retried_as_before(
    error: Exception, monkeypatch: pytest.MonkeyPatch
) -> None:
    network = _Network(monkeypatch, error)
    assert "NoServersError" in _consume("nats://broker.example:4222")
    assert network.attempts == 61


def test_a_lost_connection_is_reconnected_with_the_client_defaults(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Once connected, no error ends the consumer, not even a name that is gone."""
    import nats

    class _Stop(Exception):
        pass

    connection = AsyncMock()
    connection.jetstream = lambda: AsyncMock(
        find_stream_name_by_subject=AsyncMock(), pull_subscribe=AsyncMock(side_effect=_Stop)
    )
    connect = AsyncMock(return_value=connection)
    monkeypatch.setattr(nats, "connect", connect)
    consumer = LineageConsumer(nats_url="nats://b:4222", kuzu_path=str(tmp_path / "l.kuzu"))
    with pytest.raises(_Stop):
        asyncio.run(consumer.run_from_nats())
    assert set(connect.await_args.kwargs) == {"error_cb"}
    asyncio.run(connect.await_args.kwargs["error_cb"](NO_SUCH_NAME))
