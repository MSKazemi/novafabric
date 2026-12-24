"""A NATS URL may carry a user and password; no log or console line repeats them."""

from __future__ import annotations

import asyncio
import logging
import sys
import types
from pathlib import Path

import pytest

from novafabric._dsn import redact_url_credentials

SECRET = "s3cr3t-pa55"
URL = f"nats://nova:{SECRET}@broker.example:4222"


@pytest.mark.parametrize(
    ("url", "shown"),
    [
        ("nats://127.0.0.1:4222", "nats://127.0.0.1:4222"),
        (URL, "nats://***@broker.example:4222"),
        (f"nova:{SECRET}@broker:4222", "***@broker:4222"),
        (f"tls://{SECRET}@broker:4222", "tls://***@broker:4222"),
        (f"nats://nova:ab@{SECRET}@broker:4222", "nats://***@broker:4222"),
        (f"nats://a:4222,nats://u:{SECRET}@b:4222", "nats://***@b:4222"),
        # What precedes "://" is a scheme only if it is one: here it holds a password.
        (f"nova:{SECRET}@a:4222,nats://u:p@b:4222", "***@b:4222"),
        (f"{SECRET}@a:4222,tls://u@b:4222", "***@b:4222"),
        (f"nova:{SECRET}://x@b:4222", "***@b:4222"),
        (f"no route to nats://u:{SECRET}@b:4222", "no route to nats://***@b:4222"),
    ],
)
def test_redaction(url: str, shown: str) -> None:
    assert redact_url_credentials(url) == shown


def test_the_lineage_consumer_log_holds_no_password(
    caplog: pytest.LogCaptureFixture, tmp_path: Path
) -> None:
    from novafabric.lineage.consumer import LineageConsumer

    with caplog.at_level(logging.DEBUG):
        LineageConsumer(nats_url=URL, kuzu_path=str(tmp_path / "k"))

    assert "broker.example:4222" in caplog.text
    assert SECRET not in caplog.text


class _StopAfterConnectLog(Exception):
    """Raised by the fake ``nats.connect``: the log line under test is already written."""


def test_the_lineage_consumer_connect_log_holds_no_password(
    caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from novafabric.lineage.consumer import LineageConsumer

    connected_to: list[str] = []

    async def _connect(url: str, **kwargs: object) -> None:
        connected_to.append(url)
        raise _StopAfterConnectLog

    fake_nats = types.ModuleType("nats")
    fake_nats.connect = _connect  # type: ignore[attr-defined]
    fake_errors = types.ModuleType("nats.errors")
    fake_errors.TimeoutError = TimeoutError  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "nats", fake_nats)
    monkeypatch.setitem(sys.modules, "nats.errors", fake_errors)
    monkeypatch.setitem(sys.modules, "kuzu", types.ModuleType("kuzu"))

    consumer = LineageConsumer(nats_url=URL, kuzu_path=str(tmp_path / "k"))
    caplog.clear()
    with caplog.at_level(logging.DEBUG), pytest.raises(_StopAfterConnectLog):
        asyncio.run(consumer.run_from_nats())

    assert connected_to == [URL]  # the real URL still reaches the client
    assert "Connecting to NATS at" in caplog.text
    assert "broker.example:4222" in caplog.text
    assert SECRET not in caplog.text


def test_the_lineage_consume_command_prints_no_password(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from typer.testing import CliRunner

    from novafabric.cli.main import app
    from novafabric.lineage.consumer import LineageConsumer

    async def _no_broker(self: LineageConsumer, **kwargs: object) -> None:
        return None

    monkeypatch.setattr(LineageConsumer, "run_from_nats", _no_broker)
    result = CliRunner().invoke(
        app, ["lineage", "consume", "--nats-url", URL, "--kuzu-path", str(tmp_path / "k")]
    )

    assert result.exit_code == 0, result.output
    assert "broker.example" in result.output
    assert SECRET not in result.output


def test_the_missing_stream_message_does_not_promise_the_forwarder_creates_it() -> None:
    """It does so only with --create-stream."""
    from novafabric.evidence_fabric._nats_names import stream_not_found_message

    message = stream_not_found_message("S")
    assert "--create-stream" in message
    assert "it creates the stream)" not in message
