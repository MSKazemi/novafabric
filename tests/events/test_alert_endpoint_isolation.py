"""One alert endpoint never costs another its alert or its audit entry (ADR-0192 D2/D6).

``AlertRouter._route`` delivered to the matching endpoints in a plain loop, so an
endpoint that raised while rendering or sending (an email header holding a line
break, a record that cannot be encoded) aborted the loop: every later endpoint lost
the alert and none of them got the audit entry the docs promise for each attempt.
A dedup bound below 1 emptied the dedup map and then popped from it, so every alert
raised ``KeyError`` and was dropped the same way.
"""

from __future__ import annotations

from collections.abc import Iterator
from email.message import EmailMessage
from pathlib import Path
from typing import Any

import pytest

from novafabric.audit import AuditLog
from novafabric.events import alerts as alerts_mod
from novafabric.events.adapters import Adapter, build_email_message
from novafabric.events.alerts import (
    DEFAULT_DEDUP_WINDOW_S,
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


@pytest.fixture(autouse=True)
def _fresh_router_cache() -> Iterator[None]:
    alerts_mod._reset_router_cache()
    yield
    alerts_mod._reset_router_cache()


def _event(ref: str = "drift:output:accuracy") -> LifecycleEvent:
    return LifecycleEvent(
        type=EventType.OPS_DRIFT_DETECTED,
        severity=EventSeverity.WARNING,
        subject=Subject(kind=SubjectKind.OPS, ref=ref),
        payload={"kind": "output", "label": "accuracy"},
        source="nova drift",
    )


def _endpoint(
    url: str, endpoint_id: str, adapter: Adapter = Adapter.WEBHOOK
) -> AlertEndpoint:
    return AlertEndpoint(
        endpoint_id=endpoint_id,
        url=url,
        min_severity=EventSeverity.INFO,
        event_types=OPS_EVENT_TYPES,
        adapter=adapter,
        smtp_host="mail.internal",
        mail_from="nova@ops.internal",
        mail_to="oncall@ops.internal",
    )


def _config(
    *endpoints: AlertEndpoint, audit_path: Path, dedup_max_entries: int = 10_000
) -> AlertsConfig:
    return AlertsConfig(
        endpoints=tuple(endpoints),
        dedup_window_s=DEFAULT_DEDUP_WINDOW_S,
        dedup_max_entries=dedup_max_entries,
        max_retries=0,
        timeout_s=2.0,
        audit_log_path=audit_path,
    )


class TestOneEndpointNeverCostsAnother:
    def test_a_raising_endpoint_still_lets_the_next_one_deliver(
        self, tmp_path: Path, webhook_server: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def _boom(record: dict[str, Any]) -> dict[str, Any]:
            raise RuntimeError("render failed")

        monkeypatch.setattr(alerts_mod, "render_slack", _boom)
        audit_path = tmp_path / "audit.jsonl"
        router = AlertRouter(
            _config(
                _endpoint("http://127.0.0.1:9/slack", "slack-1", Adapter.SLACK),
                _endpoint(webhook_server.url, "webhook-2"),
                audit_path=audit_path,
            )
        )

        router.route(_event())  # must not raise

        assert len(webhook_server.received) == 1
        entries = AuditLog(audit_path).query()
        by_endpoint = {e.details["endpoint_id"]: e.details for e in entries}
        assert set(by_endpoint) == {"slack-1", "webhook-2"}
        assert by_endpoint["slack-1"]["outcome"] == "error"
        assert by_endpoint["slack-1"]["attempts"] == 0
        assert by_endpoint["slack-1"]["error"] == "not sent: RuntimeError"
        assert by_endpoint["webhook-2"]["outcome"] == "delivered"

    def test_the_not_sent_error_never_carries_the_exception_text(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        # The exception text of a render failure may quote the record or a URL;
        # only its type reaches the audit entry.
        def _boom(record: dict[str, Any]) -> dict[str, Any]:
            raise ValueError("https://hooks.example/services/SECRET")

        monkeypatch.setattr(alerts_mod, "render_slack", _boom)
        audit_path = tmp_path / "audit.jsonl"
        router = AlertRouter(
            _config(
                _endpoint("http://127.0.0.1:9/slack", "slack-1", Adapter.SLACK),
                audit_path=audit_path,
            )
        )

        router.route(_event())

        (entry,) = AuditLog(audit_path).query()
        assert entry.details["error"] == "not sent: ValueError"
        assert "SECRET" not in audit_path.read_text(encoding="utf-8")

    def test_an_email_endpoint_with_a_line_break_in_the_subject_still_sends(
        self, tmp_path: Path, webhook_server: Any, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sent: list[EmailMessage] = []

        def _send(msg: EmailMessage, *, host: str, port: int, timeout: float) -> DeliveryResult:
            sent.append(msg)
            return DeliveryResult(ok=True, attempts=1)

        monkeypatch.setattr(alerts_mod, "send_email", _send)
        audit_path = tmp_path / "audit.jsonl"
        router = AlertRouter(
            _config(
                _endpoint("smtp", "email-1", Adapter.EMAIL),
                _endpoint(webhook_server.url, "webhook-2"),
                audit_path=audit_path,
            )
        )

        router.route(_event(ref="drift:output:acc\nuracy"))

        assert len(sent) == 1
        assert "\n" not in str(sent[0]["Subject"])
        assert len(webhook_server.received) == 1
        outcomes = {
            e.details["endpoint_id"]: e.details["outcome"]
            for e in AuditLog(audit_path).query()
        }
        assert outcomes == {"email-1": "delivered", "webhook-2": "delivered"}


class TestEmailHeadersStayOnOneLine:
    @pytest.mark.parametrize("brk", ["\n", "\r\n", "\r", "\v", "\x85", " "])
    def test_a_line_break_in_the_subject_ref_becomes_a_space(self, brk: str) -> None:
        record = _event(ref=f"backup:/srv/a{brk}b").to_record()

        msg = build_email_message(record, mail_from="a@b.c", mail_to="d@e.f")

        subject = str(msg["Subject"])
        assert subject.endswith("backup:/srv/a b")
        assert not any(c in subject for c in "\n\r\v\x85 ")

    def test_a_plain_subject_is_unchanged(self) -> None:
        record = _event(ref="drift:output:accuracy").to_record()

        msg = build_email_message(record, mail_from="a@b.c", mail_to="d@e.f")

        assert str(msg["Subject"]) == (
            "[NovaFabric warning] ops.drift.detected — drift:output:accuracy"
        )

    def test_the_body_keeps_the_original_subject_ref(self) -> None:
        record = _event(ref="drift:output:acc\nuracy").to_record()

        msg = build_email_message(record, mail_from="a@b.c", mail_to="d@e.f")

        assert "Subject:   drift:output:acc\nuracy" in msg.get_content()


class TestDedupBoundBelowOne:
    @pytest.mark.parametrize("bound", [0, -1, -10_000])
    def test_a_bound_below_one_still_delivers_and_dedups(
        self, tmp_path: Path, webhook_server: Any, bound: int
    ) -> None:
        audit_path = tmp_path / "audit.jsonl"
        router = AlertRouter(
            _config(
                _endpoint(webhook_server.url, "webhook-1"),
                audit_path=audit_path,
                dedup_max_entries=bound,
            )
        )

        router.route(_event())
        router.route(_event())  # same (type, subject) inside the window

        assert len(webhook_server.received) == 1
        assert router.dedup_entries == 1
        assert len(AuditLog(audit_path).query()) == 1

    def test_a_bound_of_one_evicts_the_older_subject(
        self, tmp_path: Path, webhook_server: Any
    ) -> None:
        router = AlertRouter(
            _config(
                _endpoint(webhook_server.url, "webhook-1"),
                audit_path=tmp_path / "audit.jsonl",
                dedup_max_entries=1,
            )
        )

        router.route(_event(ref="drift:a"))
        router.route(_event(ref="drift:b"))
        router.route(_event(ref="drift:a"))  # evicted by drift:b, so delivered again

        assert len(webhook_server.received) == 3
        assert router.dedup_entries == 1
