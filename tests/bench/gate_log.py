"""The measured p95 values of a latency gate, as lines for the end of a pytest run.

A passing test shows nothing without ``-s``, so a gate that drifts towards its limit
was invisible until it failed. A gate test records ``(name, p95_ms, limit_ms)`` with
``record_property(GATE_PROPERTY, ...)``; ``conftest.py`` prints them all.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

GATE_PROPERTY = "p95_gate"


def gate_lines(reports: Iterable[Any]) -> list[str]:
    """One line per recorded gate value, in the order the tests ran."""
    lines = []
    for report in reports:
        if getattr(report, "when", None) != "call":
            continue
        for key, value in report.user_properties:
            if key != GATE_PROPERTY:
                continue
            name, p95, limit = value
            lines.append(
                f"{name:<32} p95 {p95:7.1f} ms   limit {limit:4.0f} ms   "
                f"{p95 / limit:4.0%} of the limit"
            )
    return lines
