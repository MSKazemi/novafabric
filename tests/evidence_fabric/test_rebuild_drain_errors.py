"""An interrupted offset replay is an error, never a complete rebuild.

``OffsetReplayRebuilder.drain`` caught every exception from ``sub.fetch`` as
"idle, stream drained". A connection closed or a JetStream API error mid-replay
therefore ended the drain early, and ``nova collector rebuild`` wrote the events
read so far, printed clean per-run digests and exited 0. Only a fetch timeout
ends the replay now; any other fetch error raises :class:`RebuildError` (exit 1)
and nothing is written. A fake JetStream context stands in for the server.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from typer.testing import CliRunner

nats = pytest.importorskip("nats")
nats_errors = pytest.importorskip("nats.errors")
js_errors = pytest.importorskip("nats.js.errors")

from novafabric.evidence_fabric.rebuild import (  # noqa: E402
    OffsetReplayRebuilder,
    RebuildError,
)


def _msg(run_id: str, seq: int) -> MagicMock:
    msg = MagicMock()
    msg.data = json.dumps({"run_id": run_id, "seq": seq}).encode()
    msg.ack = AsyncMock(return_value=None)
    return msg


def _patch_broker(
    monkeypatch: pytest.MonkeyPatch, fetch_results: list[Any]
) -> tuple[MagicMock, MagicMock]:
    """Patch ``nats.connect``; each fetch returns (or raises) the next item."""
    results = iter(fetch_results)

    async def fake_fetch(batch: int, timeout: float) -> list[Any]:
        item = next(results)
        if isinstance(item, BaseException):
            raise item
        return list(item)

    sub = MagicMock()
    sub.fetch = fake_fetch
    sub.unsubscribe = AsyncMock(return_value=None)
    js = MagicMock()
    js.pull_subscribe = AsyncMock(return_value=sub)
    nc = MagicMock()
    nc.jetstream = MagicMock(return_value=js)
    nc.close = AsyncMock(return_value=None)
    monkeypatch.setattr(nats, "connect", AsyncMock(return_value=nc))
    return sub, nc


@pytest.mark.parametrize(
    "idle",
    [js_errors.FetchTimeoutError(), nats_errors.TimeoutError(), asyncio.TimeoutError()],
    ids=["fetch-timeout", "nats-timeout", "asyncio-timeout"],
)
def test_a_fetch_timeout_ends_the_replay(
    monkeypatch: pytest.MonkeyPatch, idle: BaseException
) -> None:
    _patch_broker(monkeypatch, [[_msg("run-a", 0), _msg("run-a", 1)], idle])
    payloads = asyncio.run(OffsetReplayRebuilder().drain())
    assert [json.loads(p)["seq"] for p in payloads] == [0, 1]


def test_an_empty_batch_ends_the_replay(monkeypatch: pytest.MonkeyPatch) -> None:
    _patch_broker(monkeypatch, [[_msg("run-a", 0)], []])
    assert len(asyncio.run(OffsetReplayRebuilder().drain())) == 1


@pytest.mark.parametrize(
    "failure",
    [
        nats_errors.ConnectionClosedError(),
        js_errors.APIError(code=503, description="jetstream not enabled"),
        OSError("connection reset by peer"),
    ],
    ids=["connection-closed", "api-error", "os-error"],
)
def test_a_fetch_error_mid_replay_raises_and_closes(
    monkeypatch: pytest.MonkeyPatch, failure: BaseException
) -> None:
    sub, nc = _patch_broker(monkeypatch, [[_msg("run-a", 0), _msg("run-a", 1)], failure])
    with pytest.raises(RebuildError) as info:
        asyncio.run(OffsetReplayRebuilder(stream="S1").drain())
    text = str(info.value)
    assert "'S1'" in text
    assert "after 2 event(s)" in text
    assert type(failure).__name__ in text
    assert info.value.__cause__ is failure
    sub.unsubscribe.assert_awaited_once()
    nc.close.assert_awaited_once()


def test_a_fetch_error_on_the_first_fetch_is_not_an_empty_stream(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_broker(monkeypatch, [nats_errors.ConnectionClosedError()])
    with pytest.raises(RebuildError, match="after 0 event"):
        asyncio.run(OffsetReplayRebuilder().drain())


def test_rebuild_writes_nothing_when_the_replay_is_interrupted(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _patch_broker(monkeypatch, [[_msg("run-a", 0)], nats_errors.ConnectionClosedError()])
    target = tmp_path / "out"
    with pytest.raises(RebuildError):
        asyncio.run(OffsetReplayRebuilder().rebuild(target))
    assert not target.exists() or not any(target.iterdir())


def test_cli_exits_1_on_an_interrupted_replay(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from novafabric.cli.main import app

    _patch_broker(monkeypatch, [[_msg("run-a", 0)], nats_errors.ConnectionClosedError()])
    target = tmp_path / "o"
    result = CliRunner().invoke(app, ["collector", "rebuild", "--target", str(target)])
    assert isinstance(result.exception, SystemExit), result.output
    assert result.exit_code == 1, result.output
    flat = " ".join(result.output.split())
    assert "ConnectionClosedError" in flat
    assert "Replayed" not in flat
    assert not target.exists() or not any(target.iterdir())


def test_cli_still_exits_0_on_a_clean_replay(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from novafabric.cli.main import app

    _patch_broker(monkeypatch, [[_msg("run-a", 0)], js_errors.FetchTimeoutError()])
    target = tmp_path / "o"
    result = CliRunner().invoke(app, ["collector", "rebuild", "--target", str(target)])
    assert result.exit_code == 0, result.output
    assert (target / "run-a.jsonl").read_text().count("\n") == 1
