"""Synthetic triage agent: two recorded tool calls and a printed decision.

No model, network or real data. ``AGENT_MODE=regressed`` lowers the threshold the
policy tool returns, so the two runs differ in a known way.
"""

from __future__ import annotations

import os

from novafabric.capture import record


@record.tool(mutation_class="read-only", version="1")
def read_metric(service: str) -> int:
    """Return the invented error count of a service."""
    return 7


@record.tool(mutation_class="read-only", version="1")
def read_threshold(mode: str) -> int:
    """Return the invented paging threshold."""
    return 5 if mode == "regressed" else 10


def main() -> None:
    errors = read_metric("synthetic-service")
    threshold = read_threshold(os.environ.get("AGENT_MODE", "baseline"))
    print("page-oncall" if errors > threshold else "no-action")


if __name__ == "__main__":
    main()
