"""A failed `ops.*` alert is sent again; only a delivery starts the dedup window.

The window used to start before delivery, so an alert that reached nobody held
back every repeat for the whole window. No network here: the send is replaced.
"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any

import pytest

import novafabric.events.alerts as alerts_mod
from novafabric.events.alerts import (
    FAILED_RETRY_HOLD_S,
    OPS_EVENT_TYPES,
    AlertEndpoint,
    AlertRouter,
    AlertsConfig,
)
from novafabric.events.model import (
    EventSeverity,
    EventType,
    LifecycleEvent,
    Subject,
    SubjectKind,
)
from novafabric.events.sinks import DeliveryResult

_OK = DeliveryResult(ok=True, attempts=1)
_FAILED = DeliveryResult(ok=False, attempts=1, error="HTTP 500")


class _Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


class _Sends:
    """Stands in for ``AlertRouter._deliver``: fails the endpoints named in ``down``."""

    def __init__(self, *down: str) -> None:
        self.down = set(down)
        self.calls: list[str] = []

    def __call__(self, endpoint: AlertEndpoint, record: dict[str, Any]) -> DeliveryResult:
        self.calls.append(endpoint.endpoint_id)
        return _FAILED if endpoint.endpoint_id in self.down else _OK


def _router(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    send: Any,
    *,
    endpoint_ids: tuple[str, ...] = ("webhook-1",),
    window_s: float = 300.0,
) -> tuple[AlertRouter, _Clock]:
    clock = _Clock()
    router = AlertRouter(
        AlertsConfig(
            endpoints=tuple(
                AlertEndpoint(
                    endpoint_id=endpoint_id,
                    url="http://127.0.0.1:9/h",
                    min_severity=EventSeverity.INFO,
                    event_types=OPS_EVENT_TYPES,
                )
                for endpoint_id in endpoint_ids
            ),
            dedup_window_s=window_s,
            audit_log_path=tmp_path / "audit.jsonl",
        ),
        clock=clock,
    )
    monkeypatch.setattr(router, "_deliver", send)
    return router, clock


def _event(event_type: EventType = EventType.OPS_BACKUP_FAILED) -> LifecycleEvent:
    return LifecycleEvent(
        type=event_type,
        severity=EventSeverity.CRITICAL,
        subject=Subject(kind=SubjectKind.OPS, ref="backup:x"),
    )


@pytest.mark.parametrize("type_value", sorted(OPS_EVENT_TYPES))
def test_every_ops_type_is_sent_again_after_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, type_value: str
) -> None:
    send = _Sends("webhook-1")
    router, clock = _router(tmp_path, monkeypatch, send)

    router.route(_event(EventType(type_value)))
    clock.now += FAILED_RETRY_HOLD_S
    router.route(_event(EventType(type_value)))

    assert send.calls == ["webhook-1", "webhook-1"]


def test_a_failed_delivery_is_not_retried_inside_the_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    send = _Sends("webhook-1")
    router, clock = _router(tmp_path, monkeypatch, send)

    for _ in range(50):
        router.route(_event())
    clock.now += FAILED_RETRY_HOLD_S - 1
    router.route(_event())

    assert send.calls == ["webhook-1"]


def test_the_retry_that_succeeds_starts_the_full_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    send = _Sends("webhook-1")
    router, clock = _router(tmp_path, monkeypatch, send)

    router.route(_event())
    send.down.clear()
    clock.now += FAILED_RETRY_HOLD_S
    router.route(_event())
    clock.now += 299
    router.route(_event())
    assert len(send.calls) == 2

    clock.now += 1
    router.route(_event())
    assert len(send.calls) == 3


def test_only_the_endpoint_that_failed_is_sent_to_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    send = _Sends("webhook-1")
    router, clock = _router(
        tmp_path, monkeypatch, send, endpoint_ids=("webhook-1", "webhook-2")
    )

    router.route(_event())
    clock.now += FAILED_RETRY_HOLD_S
    router.route(_event())

    assert send.calls == ["webhook-1", "webhook-2", "webhook-1"]


def test_a_window_shorter_than_the_hold_also_bounds_the_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    send = _Sends("webhook-1")
    router, clock = _router(tmp_path, monkeypatch, send, window_s=5.0)

    router.route(_event())
    clock.now += 5
    router.route(_event())

    assert len(send.calls) == 2


def test_emitters_of_the_same_alert_send_nothing_while_it_is_being_delivered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started, release = threading.Event(), threading.Event()
    calls: list[str] = []

    def _slow(endpoint: AlertEndpoint, record: dict[str, Any]) -> DeliveryResult:
        calls.append(endpoint.endpoint_id)
        started.set()
        release.wait(10)
        return _FAILED

    router, _clock = _router(tmp_path, monkeypatch, _slow)
    first = threading.Thread(target=router.route, args=(_event(),))
    first.start()
    try:
        assert started.wait(10)
        router.route(_event())  # returns without sending
        assert calls == ["webhook-1"]
    finally:
        release.set()
        first.join(10)


def test_an_alert_whose_record_cannot_be_prepared_is_retried(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    send = _Sends()
    router, clock = _router(tmp_path, monkeypatch, send)
    real = alerts_mod.sanitize_record

    def _boom(record: dict[str, Any]) -> dict[str, Any]:
        raise RuntimeError("cannot prepare")

    monkeypatch.setattr(alerts_mod, "sanitize_record", _boom)
    router.route(_event())  # must not raise
    assert send.calls == []

    monkeypatch.setattr(alerts_mod, "sanitize_record", real)
    clock.now += FAILED_RETRY_HOLD_S
    router.route(_event())
    assert send.calls == ["webhook-1"]


def test_a_partly_delivered_alert_keeps_the_full_window(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def _partial(endpoint: AlertEndpoint, record: dict[str, Any]) -> DeliveryResult:
        calls.append(endpoint.endpoint_id)
        return DeliveryResult(ok=False, attempts=1, error="1 refused", partial=True)

    router, clock = _router(tmp_path, monkeypatch, _partial)

    router.route(_event())
    clock.now += FAILED_RETRY_HOLD_S
    router.route(_event())

    assert calls == ["webhook-1"]
