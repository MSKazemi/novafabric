"""A broker failure during ``nova kg ingest --source nats`` is not an empty stream."""

from __future__ import annotations

import asyncio
import sys
import types
from pathlib import Path

import pytest

from novafabric.kg.consumer import CapsuleEventConsumer, NatsIngestError


def _fake_nats(monkeypatch, *, connect_error=None, fetch_error=None) -> None:
    class _Sub:
        async def fetch(self, batch, timeout):
            raise fetch_error

    class _JS:
        async def pull_subscribe(self, subject, durable):
            return _Sub()

    class _NC:
        def jetstream(self):
            return _JS()

        async def drain(self):
            return None

    async def _connect(url, **_: object):
        if connect_error is not None:
            raise connect_error
        return _NC()

    fake = types.ModuleType("nats")
    fake.connect = _connect  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "nats", fake)


def _drain() -> list[dict]:
    async def _collect() -> list[dict]:
        consumer = CapsuleEventConsumer()
        return [e async for e in consumer.iter_from_nats("nats://x:4222", "nova.t")]

    return asyncio.run(_collect())


def test_empty_subject_ends_the_drain(monkeypatch) -> None:
    _fake_nats(monkeypatch, fetch_error=TimeoutError())
    assert _drain() == []


@pytest.mark.parametrize(
    "failure",
    [{"connect_error": OSError("refused")}, {"fetch_error": RuntimeError("connection closed")}],
)
def test_broker_failure_is_raised(monkeypatch, failure) -> None:
    _fake_nats(monkeypatch, **failure)
    with pytest.raises(NatsIngestError):
        _drain()


@pytest.mark.parametrize(
    "failure",
    [{"connect_error": OSError("refused")}, {"fetch_error": RuntimeError("connection closed")}],
)
def test_cli_exits_non_zero_on_broker_failure(tmp_path: Path, monkeypatch, failure) -> None:
    pytest.importorskip("kuzu")
    from typer.testing import CliRunner

    from novafabric.cli.kg import kg_app

    _fake_nats(monkeypatch, **failure)
    result = CliRunner().invoke(
        kg_app, ["ingest", "--source", "nats", "--path", str(tmp_path / "kg.kuzu")]
    )
    assert result.exit_code == 1, result.output
    assert "NATS ingest failed" in result.output
