"""`follows` order and `graph_digest` do not depend on the host timezone (ADR-0124).

A zone-less ``started_at`` is read as UTC. Read in the host's local zone, a
capsule mixing zoned and zone-less timestamps put its siblings in a different
order on a machine in another zone, so the same capsule gave a different digest.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from agent_graph.conftest import CapsuleFactory, span, tool_call
from novafabric.agent_graph import AgentExecutionGraph, build_agent_graph

pytestmark = pytest.mark.skipif(
    not hasattr(time, "tzset"), reason="time.tzset is POSIX-only"
)

SP = "9b2d04dac8e91f3a"
ZONED = "01HXAY7M7QM4YZ2K7N9DPBYK2W"
ZONELESS = "01HXAY7M8RT2YZ2K7N9DPBYK2W"

SetTz = Callable[[str], None]


@pytest.fixture()
def set_tz() -> Iterator[Callable[[str], None]]:
    """Switch the process timezone; restore TZ and re-run tzset afterwards."""
    had_tz = "TZ" in os.environ
    old_tz = os.environ.get("TZ")

    def _set(zone: str) -> None:
        os.environ["TZ"] = zone
        time.tzset()

    try:
        yield _set
    finally:
        if had_tz and old_tz is not None:
            os.environ["TZ"] = old_tz
        else:
            os.environ.pop("TZ", None)
        time.tzset()


def _follows(graph: AgentExecutionGraph) -> list[tuple[str, str]]:
    return sorted((e.from_, e.to) for e in graph.edges if e.type == "follows")


def _mixed_capsule(make_capsule: CapsuleFactory) -> Path:
    # 10:00Z vs a zone-less 10:30. Read as local time, 10:30 is after 10:00Z in
    # UTC but 01:30Z in Asia/Tokyo (+09:00), i.e. before it.
    return make_capsule(
        spans=[span(SP, None)],
        tool_calls=[
            tool_call(ZONED, SP, None, started_at="2026-05-07T10:00:00Z"),
            tool_call(ZONELESS, SP, None, started_at="2026-05-07T10:30:00"),
        ],
    )


def test_mixed_capsule_digest_is_the_same_in_utc_and_tokyo(
    make_capsule: CapsuleFactory, set_tz: SetTz
) -> None:
    capsule = _mixed_capsule(make_capsule)
    set_tz("UTC")
    in_utc = build_agent_graph(capsule)
    set_tz("Asia/Tokyo")
    in_tokyo = build_agent_graph(capsule)

    assert in_utc.graph_digest == in_tokyo.graph_digest
    assert _follows(in_utc) == _follows(in_tokyo)


def test_zone_less_timestamp_is_ordered_as_utc(
    make_capsule: CapsuleFactory, set_tz: SetTz
) -> None:
    set_tz("Asia/Tokyo")
    graph = build_agent_graph(_mixed_capsule(make_capsule))
    # 10:30 read as UTC is after 10:00Z, whatever the host zone.
    assert (ZONED, ZONELESS) in _follows(graph)
    assert (ZONELESS, ZONED) not in _follows(graph)


def test_all_zoned_order_unchanged(
    make_capsule: CapsuleFactory, set_tz: SetTz
) -> None:
    capsule = make_capsule(
        spans=[span(SP, None)],
        tool_calls=[
            tool_call(ZONELESS, SP, None, started_at="2026-05-07T10:30:00+09:00"),
            tool_call(ZONED, SP, None, started_at="2026-05-07T10:00:00Z"),
        ],
    )
    set_tz("Asia/Tokyo")
    # 10:30+09:00 is 01:30Z, before 10:00Z: an explicit offset is honoured.
    assert (ZONELESS, ZONED) in _follows(build_agent_graph(capsule))
