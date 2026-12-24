"""The latency gates print each measured p95 with its limit, also when they pass."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from bench import test_dashboard_scale_gate as gate
from bench.conftest import pytest_terminal_summary
from bench.gate_log import GATE_PROPERTY


class _Reporter:
    def __init__(self, **stats: list[Any]) -> None:
        self.stats = stats
        self.lines: list[str] = []

    def section(self, title: str) -> None:
        self.lines.append(title)

    def write_line(self, line: str) -> None:
        self.lines.append(line)


def _report(*properties: tuple[str, object], when: str = "call") -> SimpleNamespace:
    return SimpleNamespace(when=when, user_properties=list(properties))


def test_passed_and_failed_values_are_printed_with_their_limits() -> None:
    reporter = _Reporter(
        passed=[_report((GATE_PROPERTY, ("audit_tail", 6.04, 100.0)))],
        failed=[_report((GATE_PROPERTY, ("analytics_summary", 342.5, 250.0)))],
    )
    pytest_terminal_summary(reporter)
    title, passed, failed = reporter.lines
    assert "p95" in title
    assert passed.split() == "audit_tail p95 6.0 ms limit 100 ms 6% of the limit".split()
    assert failed.split() == (
        "analytics_summary p95 342.5 ms limit 250 ms 137% of the limit".split()
    )


def test_a_run_without_a_gate_prints_nothing() -> None:
    # The teardown report repeats the properties of the call.
    repeated = _report((GATE_PROPERTY, ("audit_tail", 6.0, 100.0)), when="teardown")
    reporter = _Reporter(passed=[_report(("other", 1)), repeated], error=[object()])
    pytest_terminal_summary(reporter)
    assert reporter.lines == []


def test_the_dashboard_gate_records_a_value_before_it_fails() -> None:
    recorded: list[tuple[str, object]] = []
    limit = gate.THRESHOLDS["analytics_summary"]
    check = gate.gate_checker(lambda key, value: recorded.append((key, value)))
    check("analytics_summary", limit / 2)
    with pytest.raises(AssertionError, match="analytics_summary: p95"):
        check("analytics_summary", limit * 2)
    ms = limit * 1000
    assert recorded == [
        (GATE_PROPERTY, ("analytics_summary", ms / 2, ms)),
        (GATE_PROPERTY, ("analytics_summary", ms * 2, ms)),
    ]
