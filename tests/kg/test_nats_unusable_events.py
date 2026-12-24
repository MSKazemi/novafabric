"""``nova kg ingest --source nats`` says what it did not use, and no event stops the drain."""

from __future__ import annotations

import json
import logging
import sys
import types
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest

pytest.importorskip("kuzu")
from typer.testing import CliRunner  # noqa: E402

from novafabric.cli.kg import kg_app  # noqa: E402
from novafabric.kg.pipeline import KGIngestionPipeline  # noqa: E402


def _call(agent_id: Any = "agent", model_id: Any = "m") -> dict[str, Any]:
    return {
        "event_type": "ModelCallCompleted",
        "agent_id": agent_id,
        "payload": {"model_id": model_id},
    }


def _msg(data: bytes) -> MagicMock:
    msg = MagicMock()
    msg.data = data
    for name in ("ack", "nak", "term"):
        setattr(msg, name, AsyncMock(return_value=None))
    return msg


def _ingest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, payloads: list[bytes]
) -> tuple[Any, list[MagicMock]]:
    msgs = [_msg(p) for p in payloads]
    pending = [msgs]

    async def fetch(batch: int, timeout: float) -> list[MagicMock]:
        if not pending:
            raise TimeoutError
        return pending.pop()

    sub = MagicMock()
    sub.fetch = fetch
    js = MagicMock()
    js.pull_subscribe = AsyncMock(return_value=sub)
    nc = MagicMock()
    nc.jetstream.return_value = js
    nc.drain = AsyncMock(return_value=None)
    fake = types.ModuleType("nats")
    fake.connect = AsyncMock(return_value=nc)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "nats", fake)
    result = CliRunner().invoke(
        kg_app,
        ["ingest", "--source", "nats", "--nats-url", "nats://x:4222",
         "--nats-subject", "nova.t", "--path", str(tmp_path / "kg.kuzu")],
    )
    return result, msgs


def _one_line(output: str) -> str:
    return " ".join(output.split())


def test_events_that_add_no_edge_are_counted_apart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events = [_call(), {**_call(), "payload": "x"}, {"event_type": "RunStarted", "agent_id": "a"}]

    result, msgs = _ingest(tmp_path, monkeypatch, [json.dumps(e).encode() for e in events])

    assert result.exit_code == 0, result.output
    text = _one_line(result.output)
    assert "Ingested 1 NATS events" in text
    assert "Skipped 2 event(s)" in text
    for msg in msgs:
        msg.ack.assert_awaited_once()


def test_a_message_without_an_event_object_is_reported(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, msgs = _ingest(
        tmp_path, monkeypatch, [b"[1, 2]", b"{no", json.dumps(_call()).encode()]
    )

    assert result.exit_code == 0, result.output
    text = _one_line(result.output)
    assert "Ingested 1 NATS events" in text
    assert "2 message(s) held no JSON event object" in text
    msgs[1].term.assert_awaited_once()
    for msg in (msgs[0], msgs[2]):
        msg.ack.assert_awaited_once()


def test_an_id_the_store_cannot_hold_does_not_block_the_batch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A lone surrogate failed its write on every retry, and the batch was never acked."""
    result, msgs = _ingest(
        tmp_path, monkeypatch, [json.dumps(_call("a\ud800")).encode(), json.dumps(_call()).encode()]
    )

    assert result.exit_code == 0, result.output
    assert "Skipped 1 event(s)" in _one_line(result.output)
    for msg in msgs:
        msg.ack.assert_awaited_once()
        msg.nak.assert_not_awaited()


@pytest.mark.parametrize(
    "event",
    [
        _call("a\ud800"),
        _call(model_id="m\ud800"),
        {**_call(), "capsule_id": "c\ud800"},
        {"event_type": "ToolCallCompleted", "agent_id": "a", "tool_name": "t\ud800"},
        {"event_type": "EndpointRouted", "agent_id": "a", "url": "u\ud800"},
    ],
    ids=["agent", "model", "capsule", "tool", "endpoint"],
)
def test_text_without_a_utf8_form_is_skipped_with_a_warning(
    event: dict[str, Any], caplog: pytest.LogCaptureFixture
) -> None:
    pipeline = KGIngestionPipeline(MagicMock())

    with caplog.at_level(logging.WARNING):
        assert pipeline.ingest_event(event) is False

    assert pipeline.pending_count == 0
    assert "not text that can be stored" in caplog.text


def test_a_null_agent_is_not_an_agent_named_none() -> None:
    pipeline = KGIngestionPipeline(MagicMock())

    assert pipeline.ingest_event(_call(None)) is False
    assert pipeline.pending_count == 0
