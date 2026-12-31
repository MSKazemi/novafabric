"""Webhook deliveries across a shutdown, the backlog bounds, and a slow endpoint."""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Callable
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from novafabric.events.model import EventType, LifecycleEvent, Subject, SubjectKind
from novafabric.server import webhooks as store
from novafabric.server.webhook_dispatch import DispatchConfig, WebhookDispatcher

#: Nothing listens on port 1: every attempt fails at once.
_DEAD = "http://127.0.0.1:1/hook"


def _wait_for(predicate: Callable[[], bool], timeout: float = 30.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def _event(ref: str) -> LifecycleEvent:
    return LifecycleEvent(
        type=EventType.CAPSULE_CREATED,
        subject=Subject(kind=SubjectKind.CAPSULE, ref=ref),
    )


def _setup(tmp_path: Path, **config: object) -> tuple[str, WebhookDispatcher]:
    db = tmp_path / "r.db"
    _, record = store.create_webhook(
        _DEAD, actor="test", db_path=db, audit_log_path=tmp_path / "a.jsonl"
    )
    dispatcher = WebhookDispatcher(
        db_path=db,
        audit_log_path=tmp_path / "a.jsonl",
        config=DispatchConfig(schedule_s=(0.0, 600.0), **config),  # type: ignore[arg-type]
    )
    return record["hook_id"], dispatcher


def _statuses(tmp_path: Path, hook_id: str) -> list[str]:
    rows = store.list_deliveries(hook_id, db_path=tmp_path / "r.db")
    return sorted(row["status"] for row in rows)


def test_a_shutdown_leaves_waiting_deliveries_redeliverable(tmp_path: Path) -> None:
    hook_id, dispatcher = _setup(tmp_path)
    dispatcher.start()
    dispatcher.enqueue_event(_event("run-1"))
    assert _wait_for(lambda: _statuses(tmp_path, hook_id) == ["retrying"])

    dispatcher.stop()

    (row,) = store.list_deliveries(hook_id, db_path=tmp_path / "r.db")
    assert row["status"] == "failed"
    assert "stopped" in row["last_error"]
    dispatcher.redeliver(hook_id, row["delivery_id"])


def test_only_so_many_deliveries_wait_for_a_retry(tmp_path: Path) -> None:
    hook_id, dispatcher = _setup(tmp_path, queue_max=2)
    dispatcher.start()
    try:
        for number in range(4):
            dispatcher.enqueue_event(_event(f"run-{number}"))
            assert _wait_for(
                lambda n=number: len(_statuses(tmp_path, hook_id)) == n + 1
                and "pending" not in _statuses(tmp_path, hook_id)
            )
        assert _statuses(tmp_path, hook_id) == ["failed", "failed", "retrying", "retrying"]
        assert dispatcher.pending_attempts() == 2
    finally:
        dispatcher.stop()


@pytest.mark.parametrize("status", ["pending", "retrying"])
def test_a_row_a_killed_process_left_can_be_redelivered(tmp_path: Path, status: str) -> None:
    hook_id, dispatcher = _setup(tmp_path)

    def left(hours: float) -> str:
        due = datetime.now(timezone.utc) - timedelta(hours=hours)
        return store.insert_delivery(
            hook_id,
            event_id="e",
            event_type="capsule.created",
            payload="{}",
            status=status,
            next_attempt_at=due.isoformat(),
            db_path=tmp_path / "r.db",
        )

    with pytest.raises(store.NotRedeliverableError):
        dispatcher.redeliver(hook_id, left(0.5))  # its chain may still be running
    dispatcher.redeliver(hook_id, left(2))


def test_a_payload_stored_cut_is_not_redelivered(tmp_path: Path) -> None:
    hook_id, dispatcher = _setup(tmp_path)
    whole = '{"payload": "' + "x" * store.PAYLOAD_CAP_BYTES + '"}'
    delivery_id = store.insert_delivery(
        hook_id,
        event_id="e",
        event_type="capsule.created",
        payload=whole,
        status="failed",
        db_path=tmp_path / "r.db",
    )
    # A later attempt's error replaces the truncation mark; the refusal holds without it.
    store.mark_delivery(delivery_id, status="failed", error="HTTP 500", db_path=tmp_path / "r.db")

    with pytest.raises(store.NotRedeliverableError, match="64 KiB"):
        dispatcher.redeliver(hook_id, delivery_id)

    assert store.get_delivery(delivery_id, db_path=tmp_path / "r.db")["status"] == "failed"
    assert dispatcher.pending_attempts() == 0


class _Ok(BaseHTTPRequestHandler):
    def do_POST(self) -> None:  # noqa: N802
        self.rfile.read(int(self.headers["Content-Length"]))
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args: object) -> None:
        return


def test_a_slow_endpoint_does_not_hold_up_another_webhook(tmp_path: Path) -> None:
    db = tmp_path / "r.db"
    healthy_server = ThreadingHTTPServer(("127.0.0.1", 0), _Ok)
    threading.Thread(target=healthy_server.serve_forever, daemon=True).start()
    silent = socket.socket()  # accepts a connection and never answers
    silent.bind(("127.0.0.1", 0))
    silent.listen(8)

    def hook(port: int) -> str:
        _, record = store.create_webhook(
            f"http://127.0.0.1:{port}/hook",
            actor="test",
            db_path=db,
            audit_log_path=tmp_path / "a.jsonl",
        )
        return str(record["hook_id"])

    def statuses(hook_id: str) -> list[str]:
        return [row["status"] for row in store.list_deliveries(hook_id, db_path=db)]

    slow = hook(silent.getsockname()[1])
    healthy = hook(healthy_server.server_address[1])
    dispatcher = WebhookDispatcher(
        db_path=db,
        audit_log_path=tmp_path / "a.jsonl",
        config=DispatchConfig(timeout_s=60.0, max_attempts=1, queue_max=2),
    )
    dispatcher.start()
    try:
        for number in range(5):
            dispatcher.enqueue_event(_event(f"run-{number}"))
            assert _wait_for(lambda n=number: statuses(healthy) == ["delivered"] * (n + 1))
        # One is being sent, two wait, and the two after them were not queued.
        assert _wait_for(lambda: sorted(statuses(slow)) == ["failed"] * 2 + ["pending"] * 3)
    finally:
        silent.close()
        dispatcher.stop()
        healthy_server.shutdown()
        healthy_server.server_close()
