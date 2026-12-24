"""Tests for CapsuleEventConsumer.

Tests local-dir source (plain directory and zip capsules).
NATS source tests are skipped unless NOVA_INTEGRATION=1.
"""
from __future__ import annotations

import asyncio
import json
import zipfile
from pathlib import Path

import pytest

# ---------------------------------------------------------------------------
# Helper
# ---------------------------------------------------------------------------


def _run(coro):
    """Run a coroutine in an isolated event loop.  Does not disturb the global event loop."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _collect(async_iter) -> list[dict]:
    events = []
    async for event in async_iter:
        events.append(event)
    return events


# ---------------------------------------------------------------------------
# Local-dir source — plain directory capsules
# ---------------------------------------------------------------------------


def test_consumer_iter_from_empty_directory(tmp_path: Path) -> None:
    """iter_from_directory on an empty dir yields no events."""
    from novafabric.kg.consumer import CapsuleEventConsumer

    consumer = CapsuleEventConsumer()
    events = _run(_collect(consumer.iter_from_directory(tmp_path)))
    assert events == []


def test_consumer_iter_from_directory_model_calls_jsonl(tmp_path: Path) -> None:
    """iter_from_directory yields events from model-calls.jsonl in subdirectory."""
    capsule_dir = tmp_path / "capsule-001"
    capsule_dir.mkdir()
    sample_events = [
        {"event_type": "ModelCallCompleted", "agent_id": "agent-1", "model_id": "gpt-4o", "capsule_id": "cap-1"},
        {"event_type": "ToolCallCompleted", "agent_id": "agent-1", "tool_name": "read_file", "capsule_id": "cap-1"},
    ]
    (capsule_dir / "model-calls.jsonl").write_text(
        "\n".join(json.dumps(e) for e in sample_events)
    )

    from novafabric.kg.consumer import CapsuleEventConsumer

    consumer = CapsuleEventConsumer()
    events = _run(_collect(consumer.iter_from_directory(tmp_path)))
    assert len(events) == 2
    assert events[0]["event_type"] == "ModelCallCompleted"
    assert events[1]["event_type"] == "ToolCallCompleted"


def test_consumer_iter_from_directory_events_jsonl_fallback(tmp_path: Path) -> None:
    """Falls back to events.jsonl when model-calls.jsonl is absent."""
    capsule_dir = tmp_path / "capsule-002"
    capsule_dir.mkdir()
    sample = [{"event_type": "EndpointRouted", "agent_id": "a", "url": "https://api.openai.com/v1/", "capsule_id": "c"}]
    (capsule_dir / "events.jsonl").write_text(json.dumps(sample[0]))

    from novafabric.kg.consumer import CapsuleEventConsumer

    consumer = CapsuleEventConsumer()
    events = _run(_collect(consumer.iter_from_directory(tmp_path)))
    assert len(events) == 1
    assert events[0]["event_type"] == "EndpointRouted"


def test_consumer_skips_bad_json_lines(tmp_path: Path) -> None:
    """Malformed JSON lines are skipped without aborting iteration."""
    capsule_dir = tmp_path / "capsule-003"
    capsule_dir.mkdir()
    content = (
        '{"event_type": "ModelCallCompleted", "agent_id": "a", "model_id": "gpt-4o", "capsule_id": "c"}\n'
        "NOT_VALID_JSON\n"
        '{"event_type": "ToolCallCompleted", "agent_id": "a", "tool_name": "read_file", "capsule_id": "c"}\n'
    )
    (capsule_dir / "model-calls.jsonl").write_text(content)

    from novafabric.kg.consumer import CapsuleEventConsumer

    consumer = CapsuleEventConsumer()
    events = _run(_collect(consumer.iter_from_directory(tmp_path)))
    assert len(events) == 2  # bad line skipped


def test_consumer_iter_from_directory_nonexistent(tmp_path: Path) -> None:
    """Non-existent directory yields no events (warning logged)."""
    from novafabric.kg.consumer import CapsuleEventConsumer

    consumer = CapsuleEventConsumer()
    events = _run(_collect(consumer.iter_from_directory(tmp_path / "does_not_exist")))
    assert events == []


# ---------------------------------------------------------------------------
# Local-dir source — zip capsule archives
# ---------------------------------------------------------------------------


def test_consumer_iter_from_zip_capsule(tmp_path: Path) -> None:
    """iter_from_directory yields events from a .zip capsule archive."""
    zip_path = tmp_path / "capsule-zip.zip"
    sample = [
        {"event_type": "ModelCallCompleted", "agent_id": "zip-agent", "model_id": "gpt-4o", "capsule_id": "zip-1"},
    ]
    with zipfile.ZipFile(zip_path, "w") as zf:
        zf.writestr("model-calls.jsonl", json.dumps(sample[0]))

    from novafabric.kg.consumer import CapsuleEventConsumer

    consumer = CapsuleEventConsumer()
    events = _run(_collect(consumer.iter_from_directory(tmp_path)))
    assert len(events) == 1
    assert events[0]["agent_id"] == "zip-agent"


def test_consumer_bad_zip_is_skipped(tmp_path: Path) -> None:
    """Corrupt zip file is skipped gracefully."""
    bad_zip = tmp_path / "bad.zip"
    bad_zip.write_bytes(b"not a zip file at all")

    from novafabric.kg.consumer import CapsuleEventConsumer

    consumer = CapsuleEventConsumer()
    events = _run(_collect(consumer.iter_from_directory(tmp_path)))
    assert events == []


# ---------------------------------------------------------------------------
# Multiple capsule directories
# ---------------------------------------------------------------------------


def test_consumer_multiple_capsule_dirs(tmp_path: Path) -> None:
    """Events from multiple capsule directories are all yielded."""
    for i in range(3):
        d = tmp_path / f"cap-{i:03d}"
        d.mkdir()
        ev = {"event_type": "ModelCallCompleted", "agent_id": f"agent-{i}",
              "model_id": "gpt-4o", "capsule_id": f"cap-{i}"}
        (d / "model-calls.jsonl").write_text(json.dumps(ev))

    from novafabric.kg.consumer import CapsuleEventConsumer

    consumer = CapsuleEventConsumer()
    events = _run(_collect(consumer.iter_from_directory(tmp_path)))
    assert len(events) == 3
    agent_ids = {e["agent_id"] for e in events}
    assert agent_ids == {"agent-0", "agent-1", "agent-2"}


# ---------------------------------------------------------------------------
# NATS source — unit test (no live NATS)
# ---------------------------------------------------------------------------


def test_consumer_iter_from_nats_no_nats_py_returns_empty(monkeypatch) -> None:
    """iter_from_nats degrades gracefully when nats-py is not installed."""
    import sys
    import unittest.mock as mock

    with mock.patch.dict(sys.modules, {"nats": None}):
        # Force re-import
        if "novafabric.kg.consumer" in sys.modules:
            del sys.modules["novafabric.kg.consumer"]
        from novafabric.kg import consumer as _consumer_mod

        cons = _consumer_mod.CapsuleEventConsumer()
        events = _run(_collect(cons.iter_from_nats("nats://localhost:4222", "nova.test")))
        assert events == []

    # Restore
    if "novafabric.kg.consumer" in sys.modules:
        del sys.modules["novafabric.kg.consumer"]


# ---------------------------------------------------------------------------
# NATS source — an undecodable message must not be redelivered forever
# ---------------------------------------------------------------------------


class _FakeMsg:
    def __init__(self, data: bytes, sub: _FakeSub) -> None:
        self.data = data
        self._sub = sub
        self.acked = 0
        self.naked = 0
        self.termed = 0

    async def ack(self) -> None:
        self.acked += 1

    async def nak(self, delay: float | None = None) -> None:
        # JetStream semantics: a nak'd message is redelivered at once.
        self.naked += 1
        self.nak_delay = delay
        self._sub.pending.append(self)

    async def term(self) -> None:
        self.termed += 1


class _FakeSub:
    """A pull consumer with a fetch budget, so a redelivery loop ends the test."""

    def __init__(self, max_fetches: int = 20) -> None:
        self.pending: list[_FakeMsg] = []
        self.fetches = 0
        self.max_fetches = max_fetches
        self.exhausted = False

    def add(self, data: bytes) -> _FakeMsg:
        msg = _FakeMsg(data, self)
        self.pending.append(msg)
        return msg

    async def fetch(self, batch: int, timeout: float) -> list[_FakeMsg]:
        self.fetches += 1
        if self.fetches > self.max_fetches:
            self.exhausted = True
            raise TimeoutError("fetch budget exhausted")
        if not self.pending:
            raise TimeoutError("no messages")
        out, self.pending = self.pending[:batch], self.pending[batch:]
        return out


def _install_fake_nats(monkeypatch, sub: _FakeSub) -> None:
    import sys
    import types

    class _JS:
        async def pull_subscribe(self, subject: str, durable: str) -> _FakeSub:
            return sub

    class _NC:
        def jetstream(self) -> _JS:
            return _JS()

        async def drain(self) -> None:
            return None

    async def _connect(url: str, **_: object) -> _NC:
        return _NC()

    fake = types.ModuleType("nats")
    fake.connect = _connect  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "nats", fake)


def test_nats_undecodable_json_is_terminated_not_redelivered(monkeypatch) -> None:
    from novafabric.kg.consumer import CapsuleEventConsumer

    sub = _FakeSub()
    first = sub.add(json.dumps({"event_type": "ModelCallCompleted", "agent_id": "a"}).encode())
    poison = sub.add(b"NOT_VALID_JSON")
    last = sub.add(json.dumps({"event_type": "ToolCallCompleted", "agent_id": "a"}).encode())
    _install_fake_nats(monkeypatch, sub)

    events = _run(_collect(CapsuleEventConsumer().iter_from_nats("nats://x:4222", "nova.t")))

    assert [e["event_type"] for e in events] == ["ModelCallCompleted", "ToolCallCompleted"]
    assert poison.termed == 1
    assert poison.naked == 0
    assert first.acked == 1 and last.acked == 1
    assert not sub.exhausted, "the drain loop kept fetching a redelivered message"


def test_nats_non_utf8_payload_is_terminated(monkeypatch) -> None:
    from novafabric.kg.consumer import CapsuleEventConsumer

    sub = _FakeSub()
    poison = sub.add(b"\xff\xfe\x00not-utf8")
    _install_fake_nats(monkeypatch, sub)

    events = _run(_collect(CapsuleEventConsumer().iter_from_nats("nats://x:4222", "nova.t")))

    assert events == []
    assert (poison.termed, poison.naked, poison.acked) == (1, 0, 0)
    assert not sub.exhausted


def test_nats_non_object_json_is_acked_and_empty_subject_ends(monkeypatch) -> None:
    """Valid JSON that is not an object is consumed (acked), not terminated."""
    from novafabric.kg.consumer import CapsuleEventConsumer

    sub = _FakeSub()
    listy = sub.add(b"[1, 2, 3]")
    _install_fake_nats(monkeypatch, sub)

    events = _run(_collect(CapsuleEventConsumer().iter_from_nats("nats://x:4222", "nova.t")))

    assert events == []
    assert (listy.acked, listy.termed, listy.naked) == (1, 0, 0)
    # One fetch returns the message, the next finds the subject empty and ends.
    assert sub.fetches == 2
    assert not sub.exhausted


# ---------------------------------------------------------------------------
# NATS source — ack only after the caller has stored the events
# ---------------------------------------------------------------------------

_CALL = {"event_type": "ModelCallCompleted", "agent_id": "a", "model_id": "m"}


def test_nats_messages_are_acked_after_the_flush(monkeypatch) -> None:
    from novafabric.kg.consumer import CapsuleEventConsumer

    sub = _FakeSub()
    msgs = [sub.add(json.dumps(_CALL).encode()) for _ in range(3)]
    _install_fake_nats(monkeypatch, sub)
    acked_at_flush: list[int] = []

    def flush() -> bool:
        acked_at_flush.append(sum(m.acked for m in msgs))
        return True

    consumer = CapsuleEventConsumer()
    events = _run(_collect(consumer.iter_from_nats(
        "nats://x:4222", "nova.t", batch_size=2, flush=flush
    )))

    assert len(events) == 3
    assert acked_at_flush == [0, 2]
    assert [(m.acked, m.naked) for m in msgs] == [(1, 0)] * 3


def test_nats_failed_flush_naks_with_a_delay_and_stops(monkeypatch) -> None:
    from novafabric.kg.consumer import CapsuleEventConsumer

    sub = _FakeSub()
    msgs = [sub.add(json.dumps(_CALL).encode()) for _ in range(3)]
    _install_fake_nats(monkeypatch, sub)

    def flush() -> bool:
        raise OSError("disk full")

    consumer = CapsuleEventConsumer()
    _run(_collect(consumer.iter_from_nats(
        "nats://x:4222", "nova.t", batch_size=2, flush=flush
    )))

    assert [(m.acked, m.naked) for m in msgs] == [(0, 1), (0, 1), (0, 0)]
    assert msgs[0].nak_delay and msgs[0].nak_delay > 0
    assert sub.fetches == 1


@pytest.mark.parametrize("store_fails", [True, False])
def test_kg_ingest_nats_acks_only_what_was_stored(
    tmp_path: Path, monkeypatch, store_fails: bool
) -> None:
    pytest.importorskip("kuzu")
    from typer.testing import CliRunner

    from novafabric.cli.kg import kg_app
    from novafabric.kg.store import KGStore

    sub = _FakeSub()
    msg = sub.add(json.dumps(_CALL).encode())
    _install_fake_nats(monkeypatch, sub)
    if store_fails:
        def _refuse(self, **kwargs):
            raise RuntimeError("store is read-only")

        monkeypatch.setattr(KGStore, "upsert_calls_edge", _refuse)

    result = CliRunner().invoke(
        kg_app, ["ingest", "--source", "nats", "--path", str(tmp_path / "kg.kuzu")]
    )

    if store_fails:
        assert result.exit_code == 1, result.output
        assert isinstance(result.exception, SystemExit)
        assert (msg.acked, msg.naked) == (0, 1)
    else:
        assert result.exit_code == 0, result.output
        assert (msg.acked, msg.naked) == (1, 0)
        assert KGStore(tmp_path / "kg.kuzu").get_edge_count() == 1
