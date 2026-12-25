"""Deliveries must not be lost quietly, nor sent to a disabled webhook."""

from __future__ import annotations

import sqlite3
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from novafabric.audit import AuditLog
from novafabric.events.model import EventType, LifecycleEvent, Subject, SubjectKind
from novafabric.server import webhooks as store
from novafabric.server.webhook_dispatch import DispatchConfig, WebhookDispatcher


class _Receiver(ThreadingHTTPServer):
    code = 200

    def __init__(self) -> None:
        self.paths: list[str] = []
        super().__init__(("127.0.0.1", 0), _Handler)

    def url(self, path: str) -> str:
        return f"http://127.0.0.1:{self.server_port}/{path}"


class _Handler(BaseHTTPRequestHandler):
    server: _Receiver

    def do_POST(self) -> None:  # noqa: N802 — http.server API
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.server.paths.append(self.path)
        self.send_response(self.server.code)
        self.end_headers()

    def log_message(self, *args: Any) -> None:
        pass


@pytest.fixture
def receiver() -> Iterator[_Receiver]:
    server = _Receiver()
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server
    server.shutdown()
    server.server_close()


def _wait_for(predicate: Callable[[], bool], timeout: float = 8.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.02)
    return False


def _event() -> LifecycleEvent:
    return LifecycleEvent(
        type=EventType.CAPSULE_CREATED,
        subject=Subject(kind=SubjectKind.CAPSULE, ref="run-abc"),
    )


def _hook(tmp_path: Path, url: str) -> str:
    _, record = store.create_webhook(
        url, actor="test", db_path=tmp_path / "r.db", audit_log_path=tmp_path / "a.jsonl"
    )
    return str(record["hook_id"])


def _dispatcher(tmp_path: Path, schedule: tuple[float, ...]) -> WebhookDispatcher:
    dispatcher = WebhookDispatcher(
        db_path=tmp_path / "r.db",
        audit_log_path=tmp_path / "a.jsonl",
        config=DispatchConfig(schedule_s=schedule, max_attempts=len(schedule), timeout_s=2.0),
    )
    dispatcher.start()
    return dispatcher


def _row(tmp_path: Path, hook_id: str) -> dict[str, Any]:
    rows = store.list_deliveries(hook_id, db_path=tmp_path / "r.db")
    return rows[0] if rows else {"status": None}


def _fail_first(monkeypatch: pytest.MonkeyPatch, name: str, times: int) -> None:
    real = getattr(store, name)
    left = [times]

    def flaky(*args: Any, **kwargs: Any) -> Any:
        if left[0]:
            left[0] -= 1
            raise sqlite3.OperationalError("database is locked")
        return real(*args, **kwargs)

    monkeypatch.setattr(store, name, flaky)


def test_disabling_a_webhook_stops_its_retries(
    tmp_path: Path, receiver: _Receiver
) -> None:
    receiver.code = 500
    hook_id = _hook(tmp_path, receiver.url("hook"))
    dispatcher = _dispatcher(tmp_path, (0.0, 0.5, 0.5))
    try:
        dispatcher.enqueue_event(_event())
        assert _wait_for(lambda: _row(tmp_path, hook_id)["status"] == "retrying")
        store.update_webhook(
            hook_id,
            actor="test",
            disabled=True,
            db_path=tmp_path / "r.db",
            audit_log_path=tmp_path / "a.jsonl",
        )
        assert _wait_for(lambda: _row(tmp_path, hook_id)["status"] == "failed")
    finally:
        dispatcher.stop()
    assert len(receiver.paths) == 1
    assert _row(tmp_path, hook_id)["attempts"] == 1
    assert "disabled" in _row(tmp_path, hook_id)["last_error"]


@pytest.mark.parametrize("failures", [1, 3])
def test_a_log_write_error_does_not_cancel_the_retry(
    tmp_path: Path, receiver: _Receiver, monkeypatch: pytest.MonkeyPatch, failures: int
) -> None:
    """1: the write itself is retried. 3: it gives up, the POST is still retried."""
    receiver.code = 500
    hook_id = _hook(tmp_path, receiver.url("hook"))
    _fail_first(monkeypatch, "record_attempt", failures)
    dispatcher = _dispatcher(tmp_path, (0.0, 0.0, 0.0))
    try:
        dispatcher.enqueue_event(_event())
        assert _wait_for(lambda: _row(tmp_path, hook_id)["status"] == "failed")
    finally:
        dispatcher.stop()
    assert len(receiver.paths) == 3


@pytest.mark.parametrize("failures", [1, 3])
def test_one_webhook_that_cannot_be_logged_does_not_cost_the_others(
    tmp_path: Path, receiver: _Receiver, monkeypatch: pytest.MonkeyPatch, failures: int
) -> None:
    """1: the insert is retried and both are sent. 3: one is lost, and audited."""
    first = _hook(tmp_path, receiver.url("a"))
    _hook(tmp_path, receiver.url("b"))
    _fail_first(monkeypatch, "insert_delivery", failures)
    dispatcher = _dispatcher(tmp_path, (0.0,))
    event = _event()
    expected = ["/a", "/b"] if failures == 1 else ["/b"]
    try:
        dispatcher.enqueue_event(event)
        assert _wait_for(lambda: len(receiver.paths) == len(expected))
    finally:
        dispatcher.stop()
    assert sorted(receiver.paths) == expected
    lost = [
        e.details
        for e in AuditLog(tmp_path / "a.jsonl").query(resource_id=event.event_id)
        if e.details.get("attempt") == 0
    ]
    assert [d["hook_id"] for d in lost] == ([] if failures == 1 else [first])


@pytest.mark.parametrize("disabled", [False, True])
@pytest.mark.parametrize("stored", ["{not json", '{"capsule.created": 1}', '"text"', "[" * 100_000])
def test_a_webhook_with_a_damaged_filter_does_not_cost_the_others(
    tmp_path: Path, receiver: _Receiver, stored: str, disabled: bool
) -> None:
    """The damaged one is audited as lost, unless it is off and gets no event anyway."""
    damaged = _hook(tmp_path, receiver.url("a"))
    _hook(tmp_path, receiver.url("b"))
    connection = sqlite3.connect(tmp_path / "r.db")
    connection.execute(
        "UPDATE webhooks SET event_types = ?, disabled = ? WHERE hook_id = ?",
        (stored, int(disabled), damaged),
    )
    connection.commit()
    connection.close()
    dispatcher = _dispatcher(tmp_path, (0.0,))
    event = _event()
    try:
        dispatcher.enqueue_event(event)
        assert _wait_for(lambda: receiver.paths == ["/b"])
    finally:
        dispatcher.stop()
    assert receiver.paths == ["/b"]
    lost = [
        e.details
        for e in AuditLog(tmp_path / "a.jsonl").query(resource_id=event.event_id)
        if e.details.get("attempt") == 0
    ]
    assert [d["hook_id"] for d in lost] == ([] if disabled else [damaged])
