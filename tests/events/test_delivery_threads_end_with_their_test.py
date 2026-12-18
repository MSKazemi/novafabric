"""A background alert delivery ends before the test that started it is torn down (ADR-0192).

``emit_ops_alert(background=True)`` returns while a daemon thread still delivers. Left
running, that thread reads the environment and imports modules while later tests change
both. The two tests below run in file order: the second looks for what the first left.
"""

from __future__ import annotations

import threading
import time

import pytest

from novafabric.events import alerts as alerts_mod

pytestmark = pytest.mark.xdist_group("alert-delivery-threads")

_NAME = "nova-alert-delivery"


def _delivering() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == _NAME and t.is_alive()]


def test_a_test_may_return_while_its_delivery_is_still_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NOVA_ALERTS_WEBHOOK", "http://127.0.0.1:9/unused")
    monkeypatch.setenv("NOVA_ALERTS_MIN_SEVERITY", "info")
    monkeypatch.setattr(alerts_mod.AlertRouter, "route", lambda _self, _event: time.sleep(1.0))
    alerts_mod.emit_ops_alert(
        event_type="ops.quota.breached",
        severity="critical",
        subject_ref="quota:capsules",
        background=True,
    )
    assert _delivering(), "the delivery thread is named as the fixture expects"


def test_the_next_test_starts_with_no_delivery_running() -> None:
    assert _delivering() == []
