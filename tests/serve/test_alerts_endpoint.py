"""ADR-0192 slice 2: the `GET /api/alerts/recent` dashboard read endpoint.

Merges the hash-chained delivery audit log (`alert.delivery` entries carry
endpoint_id/outcome/attempts) with recent `ops.*` events from the durable
`events.jsonl` (emitted-but-maybe-undelivered ⇒ outcome ``emitted``), sorted
newest-first and capped at ``limit``. Bounded read; never 500s on missing
files, and a log that exists but cannot be read is a 503, never "no alerts".
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from novafabric.audit import AuditEventType, AuditLog
from novafabric.events.model import (
    EventSeverity,
    EventType,
    LifecycleEvent,
    Subject,
    SubjectKind,
)
from novafabric.serve import tenancy
from novafabric.serve.app import create_app

TOKEN = "testtoken"
H = {"host": "127.0.0.1:4321"}
AUTH_HEADERS = {**H, "Authorization": f"Bearer {TOKEN}"}

_ALERTS_ENV = [
    "NOVA_ALERTS_WEBHOOK",
    "NOVA_ALERTS_AUDIT_LOG",
    "NOVA_ALERTS_MIN_SEVERITY",
    "NOVA_EVENTS_LOG",
]


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for var in _ALERTS_ENV:
        monkeypatch.delenv(var, raising=False)
    # Point the audit log at a per-test path so the endpoint never reads the
    # developer's real house audit log.
    monkeypatch.setenv("NOVA_ALERTS_AUDIT_LOG", str(tmp_path / "audit.jsonl"))


@pytest.fixture()
def client(tmp_path: Path) -> TestClient:
    base = tmp_path / "capsules"
    base.mkdir()
    app = create_app(
        token=TOKEN, capsule_dir=base, db_path=tmp_path / "r.db", static_dir=None
    )
    return TestClient(app)


def _seed_delivery(
    audit_path: Path,
    *,
    event_id: str,
    endpoint_id: str = "webhook-1",
    event_type: str = "ops.quota.breached",
    outcome: str = "delivered",
    attempts: int = 1,
    severity: str | None = "critical",
    subject: str = "quota:capsules",
) -> None:
    log = AuditLog(audit_path)
    log.append(
        event_type=AuditEventType.ALERT_DELIVERY,
        actor="alert-router",
        resource_id=event_id,
        details={
            "endpoint_id": endpoint_id,
            "event_id": event_id,
            "event_type": event_type,
            "outcome": outcome,
            "attempts": attempts,
            "severity": severity,
            "subject": subject,
        },
    )


def _write_events(events_path: Path, events: list[LifecycleEvent]) -> None:
    events_path.parent.mkdir(parents=True, exist_ok=True)
    with events_path.open("a", encoding="utf-8") as fh:
        for ev in events:
            fh.write(json.dumps(ev.to_record()) + "\n")


def _ops_event(
    *,
    event_id: str,
    occurred_at: str,
    event_type: EventType = EventType.OPS_QUOTA_BREACHED,
    ref: str = "quota:capsules",
) -> LifecycleEvent:
    return LifecycleEvent(
        event_id=event_id,
        type=event_type,
        severity=EventSeverity.CRITICAL,
        subject=Subject(kind=SubjectKind.OPS, ref=ref),
        occurred_at=occurred_at,
        payload={"kind": "capsules"},
        source="nova server",
    )


# --------------------------------------------------------------------------- #


def test_requires_token(client: TestClient) -> None:
    r = client.get("/api/alerts/recent", headers=H)
    assert r.status_code == 401


@pytest.mark.parametrize(
    "headers", [H, {**H, "Authorization": "Bearer not-the-token"}], ids=["none", "wrong"]
)
def test_a_caller_without_a_credential_learns_no_row(
    client: TestClient, tmp_path: Path, headers: dict[str, str]
) -> None:
    _seed_delivery(tmp_path / "audit.jsonl", event_id="EVT-HIDDEN", subject="run:01HIDDENRUN")

    r = client.get("/api/alerts/recent", headers=headers)

    assert r.status_code == 401
    assert "EVT-HIDDEN" not in r.text and "01HIDDENRUN" not in r.text


def test_the_two_logs_of_the_feed_alone_refuse_a_multi_tenant_server(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Neither log names a tenant, so scoping every other store would not let the feed out."""
    only = {name: tenancy.STORE_TENANCY[name] for name in ("audit_log", "events_log")}
    monkeypatch.setattr(tenancy, "STORE_TENANCY", only)
    monkeypatch.setenv(tenancy.ENV_TENANCY_MODE, "multi")

    with pytest.raises(tenancy.MultiTenancyUnavailableError) as refused:
        create_app(token=TOKEN, capsule_dir=tmp_path, db_path=tmp_path / "r.db", static_dir=None)

    assert "audit_log" in str(refused.value) and "events_log" in str(refused.value)


def test_empty_returns_empty_shape(client: TestClient) -> None:
    r = client.get("/api/alerts/recent", headers=AUTH_HEADERS)
    assert r.status_code == 200
    data = r.json()
    assert data == {
        "alerts": [], "total": 0, "alerting_configured": False, "truncated": False,
        "unreadable_lines": 0,
    }


def test_delivery_audit_entry_surfaces(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    audit_path = tmp_path / "audit.jsonl"
    _seed_delivery(audit_path, event_id="EVT1", endpoint_id="webhook-2", attempts=3)
    monkeypatch.setenv("NOVA_ALERTS_WEBHOOK", "http://a.internal/h")
    r = client.get("/api/alerts/recent", headers=AUTH_HEADERS)
    data = r.json()
    assert data["alerting_configured"] is True
    assert data["total"] == 1
    alert = data["alerts"][0]
    assert alert["event_type"] == "ops.quota.breached"
    assert alert["outcome"] == "delivered"
    assert alert["endpoint_id"] == "webhook-2"
    assert alert["attempts"] == 3
    assert alert["severity"] == "critical"
    assert alert["subject"] == "quota:capsules"
    assert alert["id"]
    assert alert["timestamp"]


def test_error_outcome_maps_to_failed(
    client: TestClient, tmp_path: Path
) -> None:
    audit_path = tmp_path / "audit.jsonl"
    _seed_delivery(audit_path, event_id="EVT-ERR", outcome="error", attempts=2)
    r = client.get("/api/alerts/recent", headers=AUTH_HEADERS)
    alert = r.json()["alerts"][0]
    assert alert["outcome"] == "failed"
    assert alert["attempts"] == 2


def test_emitted_events_surface(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events_path = tmp_path / "events.jsonl"
    _write_events(
        events_path,
        [_ops_event(event_id="E-EMIT", occurred_at="2026-07-17T10:00:00.000000Z")],
    )
    monkeypatch.setenv("NOVA_EVENTS_LOG", str(events_path))
    r = client.get("/api/alerts/recent", headers=AUTH_HEADERS)
    data = r.json()
    assert data["total"] == 1
    alert = data["alerts"][0]
    assert alert["id"] == "E-EMIT"
    assert alert["outcome"] == "emitted"
    assert alert["endpoint_id"] is None
    assert alert["attempts"] == 0
    assert alert["event_type"] == "ops.quota.breached"
    assert alert["severity"] == "critical"


def test_non_ops_events_in_log_are_ignored(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events_path = tmp_path / "events.jsonl"
    _write_events(
        events_path,
        [
            LifecycleEvent(
                event_id="CAP1",
                type=EventType.CAPSULE_CREATED,
                subject=Subject(kind=SubjectKind.CAPSULE, ref="run-1"),
                occurred_at="2026-07-17T09:00:00.000000Z",
            )
        ],
    )
    monkeypatch.setenv("NOVA_EVENTS_LOG", str(events_path))
    r = client.get("/api/alerts/recent", headers=AUTH_HEADERS)
    assert r.json() == {
        "alerts": [], "total": 0, "alerting_configured": False, "truncated": False,
        "unreadable_lines": 0,
    }


def test_delivered_event_not_double_counted(
    client: TestClient, tmp_path: Path
) -> None:
    """An event that was both emitted and delivered appears once — as the
    delivery row, not a second 'emitted' row."""
    audit_path = tmp_path / "audit.jsonl"
    events_path = tmp_path / "events.jsonl"
    _seed_delivery(audit_path, event_id="SHARED", outcome="delivered")
    _write_events(
        events_path,
        [_ops_event(event_id="SHARED", occurred_at="2026-07-17T08:00:00.000000Z")],
    )
    import os

    os.environ["NOVA_EVENTS_LOG"] = str(events_path)
    try:
        r = client.get("/api/alerts/recent", headers=AUTH_HEADERS)
    finally:
        os.environ.pop("NOVA_EVENTS_LOG", None)
    data = r.json()
    assert data["total"] == 1
    assert data["alerts"][0]["outcome"] == "delivered"


def test_merged_sorted_desc_and_limit(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events_path = tmp_path / "events.jsonl"
    _write_events(
        events_path,
        [
            _ops_event(event_id="OLD", occurred_at="2026-07-17T08:00:00.000000Z"),
            _ops_event(event_id="MID", occurred_at="2026-07-17T10:00:00.000000Z"),
            _ops_event(event_id="NEW", occurred_at="2026-07-17T12:00:00.000000Z"),
        ],
    )
    monkeypatch.setenv("NOVA_EVENTS_LOG", str(events_path))
    r = client.get(
        "/api/alerts/recent", params={"limit": 2}, headers=AUTH_HEADERS
    )
    data = r.json()
    assert data["total"] == 3  # full merged count
    assert [a["id"] for a in data["alerts"]] == ["NEW", "MID"]  # desc, capped at 2


def test_limit_bounds_are_enforced(client: TestClient) -> None:
    assert client.get(
        "/api/alerts/recent", params={"limit": 0}, headers=AUTH_HEADERS
    ).status_code == 422
    assert client.get(
        "/api/alerts/recent", params={"limit": 201}, headers=AUTH_HEADERS
    ).status_code == 422


def test_malformed_lines_skipped_not_fatal(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A corrupt line in either log skips that line, not the whole result
    (ADR-0199 bounded tail reads parse line-by-line)."""
    audit_path = tmp_path / "audit.jsonl"
    _seed_delivery(audit_path, event_id="GOOD")
    with audit_path.open("a", encoding="utf-8") as fh:
        fh.write("{corrupt audit line\n")
    events_path = tmp_path / "events.jsonl"
    _write_events(
        events_path,
        [_ops_event(event_id="E-OK", occurred_at="2026-07-17T11:00:00.000000Z")],
    )
    with events_path.open("a", encoding="utf-8") as fh:
        fh.write("not json either\n")
    monkeypatch.setenv("NOVA_EVENTS_LOG", str(events_path))
    r = client.get("/api/alerts/recent", headers=AUTH_HEADERS)
    data = r.json()
    assert data["total"] == 2
    assert {a["id"] for a in data["alerts"]} == {"E-OK"} | {
        a["id"] for a in data["alerts"] if a["outcome"] == "delivered"
    }


def test_skipped_lines_of_both_logs_are_counted(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A skipped line may have been an alert, so the answer says how many it skipped."""
    audit_path = tmp_path / "audit.jsonl"
    _seed_delivery(audit_path, event_id="GOOD")
    with audit_path.open("a", encoding="utf-8") as fh:
        fh.write("{corrupt audit line\n")
    events_path = tmp_path / "events.jsonl"
    _write_events(
        events_path,
        [_ops_event(event_id="E-OK", occurred_at="2026-07-17T11:00:00.000000Z")],
    )
    with events_path.open("a", encoding="utf-8") as fh:
        fh.write("not json either\n[1, 2]\n")
    monkeypatch.setenv("NOVA_EVENTS_LOG", str(events_path))

    data = client.get("/api/alerts/recent", headers=AUTH_HEADERS).json()

    assert data["total"] == 2
    assert data["unreadable_lines"] == 3
    # `truncated` keeps its meaning: the byte window did not run out.
    assert data["truncated"] is False


def test_many_unreadable_lines_are_one_warning_for_each_log(
    client: TestClient,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """A damaged log can hold any number of bad lines: one read says so once."""
    audit_path = tmp_path / "audit.jsonl"
    audit_path.write_bytes(b"{bad\n" * 500)
    events_path = tmp_path / "events.jsonl"
    events_path.write_bytes(b"[1]\n" * 300)
    monkeypatch.setenv("NOVA_EVENTS_LOG", str(events_path))

    with caplog.at_level(logging.WARNING, logger="novafabric.serve.routers.alerts"):
        data = client.get("/api/alerts/recent", headers=AUTH_HEADERS).json()

    assert data["unreadable_lines"] == 800
    warnings = [
        r.getMessage() for r in caplog.records if r.name == "novafabric.serve.routers.alerts"
    ]
    # The logs are read from the end, so the first line met is the last one.
    assert warnings == [
        "alerts: unreadable line at byte 2495 of the audit log; 500 such line(s) in this read",
        "alerts: unreadable line at byte 1196 of the events log; 300 such line(s) in this read",
    ]


def test_large_events_log_stays_bounded_and_returns_newest(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """With many more events than 2×limit, the newest ones still surface."""
    events_path = tmp_path / "events.jsonl"
    _write_events(
        events_path,
        [
            _ops_event(
                event_id=f"E{i:04d}",
                occurred_at=f"2026-07-17T10:{i // 60:02d}:{i % 60:02d}.000000Z",
            )
            for i in range(500)
        ],
    )
    monkeypatch.setenv("NOVA_EVENTS_LOG", str(events_path))
    r = client.get(
        "/api/alerts/recent", params={"limit": 5}, headers=AUTH_HEADERS
    )
    data = r.json()
    assert [a["id"] for a in data["alerts"]] == [
        "E0499", "E0498", "E0497", "E0496", "E0495"
    ]
    assert data["total"] == 10  # bounded scan window (2×limit), not the full file


def test_missing_files_never_500(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("NOVA_ALERTS_AUDIT_LOG", str(tmp_path / "nope" / "audit.jsonl"))
    monkeypatch.setenv("NOVA_EVENTS_LOG", str(tmp_path / "nope" / "events.jsonl"))
    r = client.get("/api/alerts/recent", headers=AUTH_HEADERS)
    assert r.status_code == 200
    assert r.json()["total"] == 0


def _assert_unread_is_503(r: Any, *, where: str, path: Path) -> None:
    """An unread log is a 503 naming the operation, never an empty 200 or the path."""
    assert r.status_code == 503
    detail = r.json()["detail"]
    assert detail.startswith(f"{where} failed")
    assert "error ref" in detail
    assert str(path) not in r.text
    assert "alerts" not in r.json()


def test_unreadable_audit_log_is_503_not_an_empty_feed(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A log that exists but cannot be read is not "no alerts" (A23)."""
    audit_path = tmp_path / "audit-is-a-dir"
    audit_path.mkdir()  # exists, but opening it for reading raises
    monkeypatch.setenv("NOVA_ALERTS_AUDIT_LOG", str(audit_path))
    r = client.get("/api/alerts/recent", headers=AUTH_HEADERS)
    _assert_unread_is_503(r, where="reading the alert audit log", path=audit_path)


def test_unreadable_events_log_is_503_even_when_the_audit_log_read(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Half a feed is not presented as the whole one: the delivery rows that did
    read are not returned on their own."""
    _seed_delivery(tmp_path / "audit.jsonl", event_id="READ-OK")
    events_path = tmp_path / "events-is-a-dir"
    events_path.mkdir()
    monkeypatch.setenv("NOVA_EVENTS_LOG", str(events_path))
    r = client.get("/api/alerts/recent", headers=AUTH_HEADERS)
    _assert_unread_is_503(r, where="reading the events log", path=events_path)


def test_a_missing_events_log_beside_a_readable_audit_log_still_lists_deliveries(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Missing is not unreadable: an events log that was never written is empty."""
    _seed_delivery(tmp_path / "audit.jsonl", event_id="READ-OK")
    monkeypatch.setenv("NOVA_EVENTS_LOG", str(tmp_path / "never-written.jsonl"))
    r = client.get("/api/alerts/recent", headers=AUTH_HEADERS)
    assert r.status_code == 200
    assert [a["outcome"] for a in r.json()["alerts"]] == ["delivered"]
    assert r.json()["total"] == 1


# --------------------------------------------------------------------------- #
# Byte cap: a poll never reads the whole audit log, and says when it stopped
# --------------------------------------------------------------------------- #

_FILLER = b'{"filler": "' + b"x" * 200 + b'"}\n'  # not an AuditEntry: skipped


def _append_filler(path: Path, n_bytes: int) -> None:
    with path.open("ab") as fh:
        for _ in range(n_bytes // len(_FILLER) + 1):
            fh.write(_FILLER)


def _append_audit_filler(path: Path, n_bytes: int) -> None:
    """Valid chained entries that are not deliveries, so later appends still chain."""
    log = AuditLog(path)
    start = path.stat().st_size if path.exists() else 0
    while (path.stat().st_size if path.exists() else 0) - start <= n_bytes:
        log.append(
            event_type=AuditEventType.HOLD_CREATE,
            actor="filler",
            resource_id="reg",
            details={"pad": "y" * 200},
        )


def test_delivery_older_than_the_byte_window_is_reported_truncated(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A delivery buried under more than the window of other entries is not read,
    and the response says so instead of claiming the feed is complete."""
    from novafabric.serve.routers import alerts as alerts_module

    monkeypatch.setattr(alerts_module, "MAX_ALERT_SCAN_BYTES", 4096)
    audit_path = tmp_path / "audit.jsonl"
    _seed_delivery(audit_path, event_id="OLD")
    _append_filler(audit_path, 3 * 4096)
    r = client.get("/api/alerts/recent", headers=AUTH_HEADERS)
    assert r.status_code == 200
    data = r.json()
    assert data["alerts"] == []
    assert data["truncated"] is True


def test_delivery_inside_the_byte_window_is_listed_and_not_truncated_when_cap_met(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Older bytes exist, but the row cap was met inside the window: nothing missing."""
    from novafabric.serve.routers import alerts as alerts_module

    monkeypatch.setattr(alerts_module, "MAX_ALERT_SCAN_BYTES", 4096)
    audit_path = tmp_path / "audit.jsonl"
    _append_audit_filler(audit_path, 3 * 4096)  # old bytes beyond the window
    _seed_delivery(audit_path, event_id="NEW-1")
    _seed_delivery(audit_path, event_id="NEW-2")
    # limit=1 → scan cap 2: both deliveries sit inside the window, so the scan
    # stops on the row cap before the window runs out.
    r = client.get("/api/alerts/recent", params={"limit": 1}, headers=AUTH_HEADERS)
    data = r.json()
    assert data["total"] == 2
    assert len(data["alerts"]) == 1
    assert data["truncated"] is False


def test_small_log_that_fits_the_window_is_not_truncated(
    client: TestClient, tmp_path: Path
) -> None:
    _seed_delivery(tmp_path / "audit.jsonl", event_id="ONLY")
    data = client.get("/api/alerts/recent", headers=AUTH_HEADERS).json()
    assert data["total"] == 1
    assert data["truncated"] is False


def test_events_log_window_also_reports_truncation(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.serve.routers import alerts as alerts_module

    monkeypatch.setattr(alerts_module, "MAX_ALERT_SCAN_BYTES", 4096)
    events_path = tmp_path / "events.jsonl"
    _write_events(
        events_path, [_ops_event(event_id="E-OLD", occurred_at="2026-07-17T10:00:00.000000Z")]
    )
    _append_filler(events_path, 3 * 4096)
    monkeypatch.setenv("NOVA_EVENTS_LOG", str(events_path))
    data = client.get("/api/alerts/recent", headers=AUTH_HEADERS).json()
    assert data["alerts"] == []
    assert data["truncated"] is True


def test_the_default_byte_cap_is_eight_mebibytes() -> None:
    from novafabric.serve.routers.alerts import MAX_ALERT_SCAN_BYTES

    assert MAX_ALERT_SCAN_BYTES == 8 * 1024 * 1024


# --------------------------------------------------------------------------- #
# Issue #276: the triage refs the alert source recorded (triage panel)
# --------------------------------------------------------------------------- #


def test_delivery_row_carries_the_recorded_run_link(client: TestClient, tmp_path: Path) -> None:
    audit_path = tmp_path / "audit.jsonl"
    log = AuditLog(audit_path)
    log.append(
        event_type=AuditEventType.ALERT_DELIVERY,
        actor="alert-router",
        resource_id="EVT-SEAL",
        details={
            "endpoint_id": "webhook-1",
            "event_id": "EVT-SEAL",
            "event_type": "ops.seal.verify_failed",
            "outcome": "delivered",
            "attempts": 1,
            "severity": "critical",
            "subject": "capsule:abc",
            "capsule_dir": "/data/capsules/abc",
            "claimed_run_id": "run-1",
            "first_divergence": {
                "path": "model-calls.jsonl",
                "reason": "modified",
                "stream": "model_calls",
                "divergent_files": 1,
                "extra": "dropped",
            },
        },
    )
    r = client.get("/api/alerts/recent", headers=AUTH_HEADERS)
    alert = r.json()["alerts"][0]
    # Carried under a name that says what it is: a claim the failed seal no
    # longer vouches for, next to the capsule that actually failed.
    assert alert["claimed_run_id"] == "run-1"
    assert alert["capsule_dir"] == "/data/capsules/abc"
    assert "run_id" not in alert
    assert alert["first_divergence"] == {
        "path": "model-calls.jsonl",
        "reason": "modified",
        "stream": "model_calls",
        "divergent_files": 1,
    }


def test_row_without_a_recorded_run_says_none_never_a_guess(
    client: TestClient, tmp_path: Path
) -> None:
    # The subject names a capsule, but the source recorded no run id: the row
    # must not derive one from the subject.
    _seed_delivery(
        tmp_path / "audit.jsonl",
        event_id="EVT-OLD",
        event_type="ops.seal.verify_failed",
        subject="capsule:run-1",
    )
    r = client.get("/api/alerts/recent", headers=AUTH_HEADERS)
    alert = r.json()["alerts"][0]
    assert alert["claimed_run_id"] is None
    assert alert["capsule_dir"] is None
    assert alert["first_divergence"] is None


def test_emitted_row_carries_the_run_link_from_the_event_payload(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    events_path = tmp_path / "events.jsonl"
    event = LifecycleEvent(
        event_id="E-SEAL",
        type=EventType.OPS_SEAL_VERIFY_FAILED,
        severity=EventSeverity.CRITICAL,
        subject=Subject(kind=SubjectKind.OPS, ref="capsule:abc"),
        occurred_at="2026-07-17T10:00:00.000000Z",
        payload={"capsule_id": "abc", "claimed_run_id": "run-9"},
        source="nova verify",
    )
    _write_events(events_path, [event])
    monkeypatch.setenv("NOVA_EVENTS_LOG", str(events_path))
    r = client.get("/api/alerts/recent", headers=AUTH_HEADERS)
    alert = r.json()["alerts"][0]
    assert alert["claimed_run_id"] == "run-9"
    assert alert["first_divergence"] is None


@pytest.mark.parametrize(
    "bad", ["two words", "x" * 201, "", 7, None, "run\n1", ".", "..", "...", "a/b", "../x"]
)
def test_a_run_id_that_is_not_a_plain_ref_is_dropped(
    client: TestClient, tmp_path: Path, bad: object
) -> None:
    log = AuditLog(tmp_path / "audit.jsonl")
    log.append(
        event_type=AuditEventType.ALERT_DELIVERY,
        actor="alert-router",
        resource_id="EVT-BAD",
        details={
            "event_id": "EVT-BAD",
            "event_type": "ops.seal.verify_failed",
            "outcome": "delivered",
            "subject": "capsule:abc",
            "claimed_run_id": bad,
            "first_divergence": {"path": 3},
        },
    )
    r = client.get("/api/alerts/recent", headers=AUTH_HEADERS)
    alert = r.json()["alerts"][0]
    assert alert["claimed_run_id"] is None
    assert alert["first_divergence"] is None


def test_first_divergence_stream_is_bounded(client: TestClient, tmp_path: Path) -> None:
    log = AuditLog(tmp_path / "audit.jsonl")
    log.append(
        event_type=AuditEventType.ALERT_DELIVERY,
        actor="alert-router",
        resource_id="EVT-LONG",
        details={
            "event_id": "EVT-LONG",
            "event_type": "ops.seal.verify_failed",
            "outcome": "delivered",
            "subject": "capsule:abc",
            "first_divergence": {"path": "x.jsonl", "reason": "modified", "stream": "s" * 5000},
        },
    )
    r = client.get("/api/alerts/recent", headers=AUTH_HEADERS)
    assert len(r.json()["alerts"][0]["first_divergence"]["stream"]) <= 64


# --------------------------------------------------------------------------- #
# Issue #276: which run of this store the failed directory is
# --------------------------------------------------------------------------- #


def _capsule(store: Path, name: str, run_id: str) -> Path:
    path = store / name
    path.mkdir(parents=True)
    (path / "capsule.yaml").write_text(f"run_id: {run_id}\nstatus: success\n", encoding="utf-8")
    return path


def _seal_alert(tmp_path: Path, **details: object) -> None:
    AuditLog(tmp_path / "audit.jsonl").append(
        event_type=AuditEventType.ALERT_DELIVERY,
        actor="alert-router",
        resource_id="EVT-F",
        details={
            "event_id": "EVT-F",
            "event_type": "ops.seal.verify_failed",
            "outcome": "delivered",
            "subject": "capsule:abc",
            **details,
        },
    )


def _failed_run(client: TestClient) -> Any:
    r = client.get("/api/alerts/recent", headers=AUTH_HEADERS)
    assert r.status_code == 200
    return r.json()["alerts"][0]["failed_run"]


def test_failed_directory_in_the_store_names_the_run_view_that_opens_it(
    client: TestClient, tmp_path: Path
) -> None:
    # The changed manifest names another run that exists too: the link must open
    # the directory that failed, never the run its manifest claims.
    store = (tmp_path / "capsules").resolve()
    _capsule(store, "run-innocent", "run-innocent")
    failed = _capsule(store, "run-failed", "run-innocent")
    _seal_alert(tmp_path, capsule_dir=str(failed), claimed_run_id="run-innocent")

    assert _failed_run(client) == {"state": "held", "run_id": "run-failed"}
    detail = client.get("/api/runs/run-failed", headers=AUTH_HEADERS)
    assert detail.status_code == 200
    assert Path(detail.json()["capsule_path"]).name == "run-failed"


@pytest.mark.parametrize(
    ("where", "state"),
    [
        ("elsewhere/run-1", "outside_store"),  # the store holds another "run-1"
        ("capsules/run-1/nested", "outside_store"),
        ("capsules/gone", "missing"),
        ("capsules/no-manifest", "missing"),
        ("capsules/linked", "not_linkable"),
        ("capsules/two words", "not_linkable"),
        ("capsules/..", "not_linkable"),
    ],
)
def test_failed_directory_that_cannot_be_opened_says_why(
    client: TestClient, tmp_path: Path, where: str, state: str
) -> None:
    root = tmp_path.resolve()
    elsewhere = _capsule(root / "elsewhere", "run-1", "run-1")
    _capsule(root / "capsules", "run-1", "run-1")
    _capsule(root / "capsules", "two words", "run-2")
    (root / "capsules" / "no-manifest").mkdir()
    (root / "capsules" / "linked").symlink_to(elsewhere)
    _seal_alert(tmp_path, capsule_dir=f"{root}/{where}", claimed_run_id="run-1")
    assert _failed_run(client) == {"state": state, "run_id": None}


def test_unreadable_store_is_unknown_not_missing(
    client: TestClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    failed = _capsule((tmp_path / "capsules").resolve(), "run-1", "run-1")
    _seal_alert(tmp_path, capsule_dir=str(failed))
    real = Path.lstat

    def refuse(self: Path) -> Any:
        if self == failed:
            raise PermissionError(13, "Permission denied")
        return real(self)

    monkeypatch.setattr(Path, "lstat", refuse)
    assert _failed_run(client) == {"state": "unreadable", "run_id": None}


def test_alert_without_a_failed_directory_names_no_failed_run(
    client: TestClient, tmp_path: Path
) -> None:
    _capsule(tmp_path / "capsules", "run-1", "run-1")
    _seal_alert(tmp_path, claimed_run_id="run-1")
    assert _failed_run(client) is None
