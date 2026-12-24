"""Print every measured gate value at the end of the run, passed or failed."""

from __future__ import annotations

from typing import Any

from bench.gate_log import gate_lines


def pytest_terminal_summary(terminalreporter: Any) -> None:
    stats = terminalreporter.stats
    lines = gate_lines([*stats.get("passed", []), *stats.get("failed", [])])
    if lines:
        terminalreporter.section("p95 against its limit")
        for line in lines:
            terminalreporter.write_line(line)
