"""Incident report builders refuse a naive ``now`` instead of reading it as local time.

``datetime.astimezone`` interprets a naive value in the host's timezone, so a
naive ``now`` silently shifted every DORA/AIM ``overdue`` flag by the host's
UTC offset. :class:`DeadlineClock` already refused one; the report builders now
share its check (:func:`aware_utc`).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from novafabric.compliance.incident.aim_export import (
    build_aim_report,
    build_nis2_report_from_incident,
)
from novafabric.compliance.incident.clock import DeadlineClock, aware_utc
from novafabric.compliance.incident.dora_export import build_dora_report
from novafabric.compliance.incident.models import Incident, IncidentSeverity

_OCCURRED = datetime(2026, 7, 10, 8, 0, tzinfo=timezone.utc)
_NAIVE = datetime(2026, 7, 11, 8, 0)


def _incident() -> Incident:
    return Incident(
        id="inc-naive-1",
        title="ICT outage",
        classification="major_ict_incident",
        severity=IncidentSeverity.HIGH,
        occurred_at=_OCCURRED,
        run_ids=["run-1"],
    )


@pytest.mark.parametrize(
    "build",
    [
        lambda inc, now: build_dora_report(inc, now=now),
        lambda inc, now: build_aim_report(inc, now=now),
        lambda inc, now: build_nis2_report_from_incident(inc, now=now),
        lambda inc, now: DeadlineClock.compute(inc, now),
    ],
    ids=["dora", "aim", "nis2", "clock"],
)
def test_naive_now_is_refused(build) -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        build(_incident(), _NAIVE)


def test_aware_non_utc_now_is_converted() -> None:
    cet = timezone(timedelta(hours=1))
    # 24h after awareness is 2026-07-11T08:00Z; 09:30 CET is 08:30Z, so overdue.
    now = datetime(2026, 7, 11, 9, 30, tzinfo=cet)
    report = build_dora_report(_incident(), now=now)
    initial = next(d for d in report.deadlines if d.stage == "initial_notification")
    assert initial.overdue is True
    assert report.generated_at == datetime(2026, 7, 11, 8, 30, tzinfo=timezone.utc)
    assert report.generated_at.utcoffset() == timedelta(0)


def test_aware_now_just_before_deadline_is_not_overdue() -> None:
    now = datetime(2026, 7, 11, 7, 59, tzinfo=timezone.utc)
    report = build_dora_report(_incident(), now=now)
    initial = next(d for d in report.deadlines if d.stage == "initial_notification")
    assert initial.overdue is False


def test_aim_default_now_still_works_without_argument() -> None:
    report = build_aim_report(_incident())
    stamp = datetime.fromisoformat(report["generated_at"])
    assert stamp.utcoffset() == timedelta(0)


def test_aware_utc_helper() -> None:
    cet = timezone(timedelta(hours=1))
    assert aware_utc(datetime(2026, 1, 1, 1, 0, tzinfo=cet)) == datetime(
        2026, 1, 1, 0, 0, tzinfo=timezone.utc
    )
    assert aware_utc(datetime(2026, 1, 1, 1, 0, tzinfo=cet)).tzinfo is timezone.utc
    with pytest.raises(ValueError):
        aware_utc(datetime(2026, 1, 1))
