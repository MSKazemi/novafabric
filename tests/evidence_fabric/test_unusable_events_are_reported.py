"""An event a consumer cannot use can be found again: the log names it, the list shows it."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from typer.testing import CliRunner

from novafabric.cli.collector import collector_app
from novafabric.evidence_fabric import nats_consumer as nc
from novafabric.evidence_fabric.rebuild import RebuildReport, rebuild_from_events


def _consumer() -> nc.NATSJetStreamConsumer:
    return nc.NATSJetStreamConsumer(accumulator=MagicMock(), batch_size=10, fetch_timeout=0.01)


@pytest.mark.parametrize(
    ("event", "error"),
    [
        ({"event_id": "01BAD", "run_id": "r1", "payload": "secret"}, "missing_required_fields"),
        (
            {"event_id": "01BAD", "run_id": "r1", "event_type": "x", "tenant": 7, "s": "secret"},
            "invalid_field:tenant",
        ),
    ],
    ids=["missing", "invalid"],
)
def test_the_log_names_the_event_and_the_list_holds_it(
    event: dict[str, Any], error: str, caplog: pytest.LogCaptureFixture
) -> None:
    consumer = _consumer()
    raw = json.dumps(event).encode()

    with caplog.at_level(logging.WARNING):
        assert asyncio.run(consumer._process_raw([raw])) == [True]

    assert "event_id='01BAD' run_id='r1'" in caplog.text
    assert "secret" not in caplog.text
    [entry] = consumer.dead_letter
    assert (entry["_raw"], entry["_error"]) == (raw.decode(), error)
    consumer.dead_letter.clear()
    assert consumer.dead_letter_count == 1, "a copy, not the list itself"


def test_the_last_delivery_names_the_event(caplog: pytest.LogCaptureFixture) -> None:
    consumer = _consumer()
    msg = MagicMock()
    msg.data = b'{"event_id": "01LAST", "run_id": "r1"}'
    msg.metadata.num_delivered = 10_000
    msg.term = AsyncMock(return_value=None)

    with caplog.at_level(logging.WARNING):
        asyncio.run(consumer._settle_fetched([msg], [False]))

    msg.term.assert_awaited_once()
    assert "event_id='01LAST' run_id='r1'" in caplog.text


def test_a_long_or_hostile_id_cannot_fill_or_forge_a_log_line(
    caplog: pytest.LogCaptureFixture,
) -> None:
    raw = json.dumps({"event_id": "x\nERROR forged " + "y" * 5000}).encode()

    with caplog.at_level(logging.WARNING):
        asyncio.run(_consumer()._process_raw([raw]))

    [message] = [m for m in caplog.messages if "required field" in m]
    assert "\n" not in message
    assert len(message) < 400


def _event(event_id: str, status: str) -> bytes:
    return json.dumps({"event_id": event_id, "run_id": "r1", "status": status}).encode()


def test_rebuild_reports_an_event_id_with_two_payloads(tmp_path: Path) -> None:
    events = [_event("01A", "ok"), _event("01A", "error"), _event("01B", "ok"), _event("01B", "ok")]

    report = rebuild_from_events(events, tmp_path)

    assert report.conflicting_event_ids == ["01A"], "a redelivery is no conflict"
    assert report.events_replayed == 4
    assert len((tmp_path / "r1.jsonl").read_text().splitlines()) == 4
    assert RebuildReport.model_validate_json(report.model_dump_json()) == report


def test_a_conflicting_id_without_a_utf8_form_can_still_be_reported(tmp_path: Path) -> None:
    report = rebuild_from_events([_event("a\ud800", "1"), _event("a\ud800", "2")], tmp_path)

    assert report.conflicting_event_ids == ["'a\\ud800'"]
    report.model_dump_json().encode("utf-8")


def test_an_older_report_still_loads() -> None:
    old = {
        "stream": "s", "subject": "x", "events_replayed": 0,
        "order_preserved": True, "target_dir": "d",
    }

    assert RebuildReport.model_validate(old).conflicting_event_ids == []


def test_the_command_says_so_and_still_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.evidence_fabric.rebuild import OffsetReplayRebuilder

    async def drain(self: Any) -> list[bytes]:
        return [_event("01A", "ok"), _event("01A", "error")]

    monkeypatch.setattr(OffsetReplayRebuilder, "drain", drain)

    result = CliRunner().invoke(collector_app, ["rebuild", "--target", str(tmp_path / "out")])

    assert result.exit_code == 0, result.output
    text = " ".join(result.output.split())
    assert "1 event id(s) name more than one event" in text
    assert "01A" in text
