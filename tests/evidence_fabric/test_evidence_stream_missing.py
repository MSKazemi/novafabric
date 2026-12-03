"""An evidence consumer whose JetStream stream does not exist says so (#273).

``NATSJetStreamConsumer.start`` used to swallow every error of its first
subscribe, and ``nova collector rebuild`` surfaced the raw nats-py 404. Both now
fail with one clear error naming the stream, ``NOVA_NATS_STREAM`` and the
migration for a deployment that created the stream under the old consumer default
(``NOVA_NATS_STREAM=nova-evidence``), and never fall back to another stream.
A fake JetStream context stands in for the server.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from typer.testing import CliRunner

from novafabric.evidence_fabric._nats_names import (
    DEFAULT_EVIDENCE_STREAM,
    EvidenceStreamNotFoundError,
    stream_not_found_message,
)

nats_errors = pytest.importorskip("nats.js.errors")


def _stream_not_found() -> Exception:
    return nats_errors.NotFoundError(code=404, err_code=10059, description="stream not found")


def _fake_nats(js: MagicMock) -> tuple[MagicMock, MagicMock]:
    nc = MagicMock()
    nc.jetstream = MagicMock(return_value=js)
    nc.close = AsyncMock(return_value=None)
    nc.drain = AsyncMock(return_value=None)
    fake = MagicMock()
    fake.connect = AsyncMock(return_value=nc)
    return fake, nc


def test_the_message_names_stream_variable_default_and_migration() -> None:
    msg = stream_not_found_message("MY_STREAM", "stream not found")
    assert "'MY_STREAM' does not exist" in msg
    assert "(server: stream not found)" in msg
    assert "NOVA_NATS_STREAM" in msg
    assert f"default {DEFAULT_EVIDENCE_STREAM}" in msg
    assert "NOVA_NATS_STREAM=nova-evidence" in msg
    assert "never fall back" in msg
    assert "(server:" not in stream_not_found_message("MY_STREAM")


def _consumer(monkeypatch: pytest.MonkeyPatch, stream: str | None) -> Any:
    from novafabric.evidence_fabric import nats_consumer as nc_mod

    if stream is None:
        monkeypatch.delenv("NOVA_NATS_STREAM", raising=False)
    else:
        monkeypatch.setenv("NOVA_NATS_STREAM", stream)
    return nc_mod, nc_mod.NATSJetStreamConsumer(accumulator=MagicMock())


@pytest.mark.parametrize("stream", [None, "nova-evidence"])
def test_consumer_start_fails_on_a_missing_stream(
    monkeypatch: pytest.MonkeyPatch, stream: str | None
) -> None:
    nc_mod, consumer = _consumer(monkeypatch, stream)
    js = MagicMock()
    js.subscribe = AsyncMock(side_effect=_stream_not_found())
    js.pull_subscribe = AsyncMock()
    fake, nc = _fake_nats(js)

    with patch.object(nc_mod, "nats", fake), pytest.raises(EvidenceStreamNotFoundError) as info:
        asyncio.run(consumer.start())

    expected = stream or DEFAULT_EVIDENCE_STREAM
    assert info.value.stream == expected
    assert f"{expected!r} does not exist" in str(info.value)
    assert "NOVA_NATS_STREAM=nova-evidence" in str(info.value)
    # No fallback: nothing else is subscribed, nothing runs, the connection is closed.
    js.pull_subscribe.assert_not_awaited()
    nc.close.assert_awaited_once()
    assert consumer._running is False
    assert consumer._nc is None


def test_consumer_start_fails_when_only_the_pull_subscribe_sees_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    nc_mod, consumer = _consumer(monkeypatch, "EVIDENCE_X")
    js = MagicMock()
    js.subscribe = AsyncMock(side_effect=RuntimeError("consumer already exists"))
    js.pull_subscribe = AsyncMock(side_effect=_stream_not_found())
    fake, nc = _fake_nats(js)

    with patch.object(nc_mod, "nats", fake), pytest.raises(EvidenceStreamNotFoundError):
        asyncio.run(consumer.start())

    js.pull_subscribe.assert_awaited_once()
    assert js.pull_subscribe.await_args.kwargs["stream"] == "EVIDENCE_X"
    nc.close.assert_awaited_once()
    assert consumer._running is False


def test_consumer_start_still_tolerates_other_subscribe_errors(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    nc_mod, consumer = _consumer(monkeypatch, None)
    sub = MagicMock()
    sub.fetch = AsyncMock(return_value=[])
    js = MagicMock()
    js.subscribe = AsyncMock(side_effect=RuntimeError("consumer already exists"))
    js.pull_subscribe = AsyncMock(return_value=sub)
    fake, _nc = _fake_nats(js)

    async def scenario() -> None:
        await consumer.start()
        assert consumer._running is True
        await consumer.stop()

    with patch.object(nc_mod, "nats", fake):
        asyncio.run(scenario())
    js.pull_subscribe.assert_awaited_once()


def _patch_rebuild_nats(monkeypatch: pytest.MonkeyPatch, js: MagicMock) -> MagicMock:
    import nats

    fake, nc = _fake_nats(js)
    monkeypatch.setattr(nats, "connect", fake.connect)
    return nc


def test_rebuild_fails_on_a_missing_stream(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from novafabric.evidence_fabric.rebuild import OffsetReplayRebuilder, RebuildError

    js = MagicMock()
    js.pull_subscribe = AsyncMock(side_effect=_stream_not_found())
    nc = _patch_rebuild_nats(monkeypatch, js)

    with pytest.raises(RebuildError) as info:
        asyncio.run(OffsetReplayRebuilder(stream="GONE").rebuild(tmp_path / "out"))

    assert "'GONE' does not exist" in str(info.value)
    assert "NOVA_NATS_STREAM=nova-evidence" in str(info.value)
    assert js.pull_subscribe.await_count == 1  # no second stream tried
    nc.close.assert_awaited_once()
    assert not (tmp_path / "out").exists() or not any((tmp_path / "out").iterdir())


def test_collector_rebuild_cli_prints_the_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from novafabric.cli.main import app

    monkeypatch.delenv("NOVA_NATS_STREAM", raising=False)
    js = MagicMock()
    js.pull_subscribe = AsyncMock(side_effect=_stream_not_found())
    _patch_rebuild_nats(monkeypatch, js)

    result = CliRunner().invoke(app, ["collector", "rebuild", "--target", str(tmp_path / "o")])
    assert isinstance(result.exception, SystemExit), result.output
    assert result.exit_code == 1, result.output
    flat = " ".join(result.output.split())
    assert f"'{DEFAULT_EVIDENCE_STREAM}' does not exist" in flat
    assert "NOVA_NATS_STREAM=nova-evidence" in flat
