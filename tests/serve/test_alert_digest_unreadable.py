"""The alert-digest report never reads an unread log as an empty digest.

Same rule as ``GET /api/alerts/recent``: a missing audit or events log is an
empty source (nothing was recorded), while a log that exists but cannot be read
raises :class:`ReportSourceUnreadableError` — a 503 naming the source and a log
reference, never the path — on both the data route and the HTML export.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402

from novafabric.audit import AuditEventType, AuditLog  # noqa: E402
from novafabric.serve import audit as serve_audit  # noqa: E402
from novafabric.serve import reports as _reports  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "testtoken"
AUTH_HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}

_ALERTS_ENV = (
    "NOVA_ALERTS_WEBHOOK",
    "NOVA_ALERTS_AUDIT_LOG",
    "NOVA_ALERTS_MIN_SEVERITY",
    "NOVA_EVENTS_LOG",
)


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for var in _ALERTS_ENV:
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("NOVA_ALERTS_AUDIT_LOG", str(tmp_path / "alerts-audit.jsonl"))
    monkeypatch.setenv(serve_audit.AUDIT_ENV, str(tmp_path / "dashboard-audit.jsonl"))


@pytest.fixture
def client(tmp_path: Path) -> Iterator[TestClient]:
    base = tmp_path / "capsules"
    base.mkdir()
    app = create_app(token=TOKEN, capsule_dir=base, db_path=tmp_path / "r.db", static_dir=None)
    with TestClient(app) as c:
        yield c


def _seed_delivery(audit_path: Path) -> None:
    AuditLog(audit_path).append(
        event_type=AuditEventType.ALERT_DELIVERY,
        actor="alert-router",
        resource_id="EV-1",
        details={
            "endpoint_id": "webhook-1",
            "event_id": "EV-1",
            "event_type": "ops.quota.breached",
            "outcome": "delivered",
            "attempts": 1,
            "severity": "critical",
            "subject": "quota:capsules",
        },
    )


def _unreadable_audit_log(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / "audit-is-a-dir"
    path.mkdir()  # exists, but opening it for reading raises
    monkeypatch.setenv("NOVA_ALERTS_AUDIT_LOG", str(path))
    return path


def test_builder_raises_for_an_unreadable_audit_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _unreadable_audit_log(tmp_path, monkeypatch)
    with pytest.raises(_reports.ReportSourceUnreadableError) as caught:
        _reports.report_alert_digest()
    err = caught.value
    assert err.status_code == 503
    assert err.source == "alert audit log"
    assert str(err.detail).startswith("alert audit log unreadable:")
    assert "error ref" in str(err.detail)
    assert str(path) not in str(err.detail)


def test_builder_raises_for_an_unreadable_events_log_beside_a_readable_audit_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The delivery rows that did read are not returned as the whole digest."""
    _seed_delivery(tmp_path / "alerts-audit.jsonl")
    events = tmp_path / "events-is-a-dir"
    events.mkdir()
    monkeypatch.setenv("NOVA_EVENTS_LOG", str(events))
    with pytest.raises(_reports.ReportSourceUnreadableError) as caught:
        _reports.report_alert_digest()
    assert caught.value.source == "events log"
    assert str(events) not in str(caught.value.detail)


def test_builder_raises_when_the_alert_config_cannot_be_loaded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import novafabric.events.alerts as alerts_mod

    def _boom() -> None:
        raise RuntimeError("config parse failed at /etc/secret/alerts.env")

    monkeypatch.setattr(alerts_mod, "load_alerts_config_from_env", _boom)
    with pytest.raises(_reports.ReportSourceUnreadableError) as caught:
        _reports.report_alert_digest()
    assert caught.value.source == "alert configuration"
    assert "/etc/secret" not in str(caught.value.detail)


def test_skipped_lines_are_named_in_the_digest_notes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    audit = tmp_path / "alerts-audit.jsonl"
    _seed_delivery(audit)
    with audit.open("a", encoding="utf-8") as fh:
        fh.write("{corrupt audit line\n")
    events = tmp_path / "events.jsonl"
    events.write_text("not json either\n", encoding="utf-8")
    monkeypatch.setenv("NOVA_EVENTS_LOG", str(events))

    cuts: list[str] = []
    _, rows = _reports.report_alert_digest(cuts=cuts)

    assert len(rows) == 1
    assert cuts == [
        "2 lines of the alert audit log or the events log could not be read, "
        "so alerts of this period may be missing."
    ]


def test_missing_logs_are_still_an_empty_digest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVA_ALERTS_AUDIT_LOG", str(tmp_path / "nope" / "audit.jsonl"))
    monkeypatch.setenv("NOVA_EVENTS_LOG", str(tmp_path / "nope" / "events.jsonl"))
    assert _reports.report_alert_digest() == (_reports.ALERT_DIGEST_COLS, [])


def test_data_route_answers_503_not_an_empty_digest(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _unreadable_audit_log(tmp_path, monkeypatch)
    for fmt in ("json", "csv"):
        r = client.get("/api/reports/alert-digest", params={"format": fmt}, headers=AUTH_HEADERS)
        assert r.status_code == 503, (fmt, r.text)
        assert r.json()["detail"].startswith("alert audit log unreadable:")
        assert str(path) not in r.text


def test_html_export_answers_503_not_an_empty_artifact(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _unreadable_audit_log(tmp_path, monkeypatch)
    r = client.get(
        "/api/reports/alert-digest/export", params={"format": "html"}, headers=AUTH_HEADERS
    )
    assert r.status_code == 503, r.text
    assert "content-disposition" not in r.headers
    assert r.json()["detail"].startswith("alert audit log unreadable:")
