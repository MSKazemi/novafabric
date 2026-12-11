"""ADR-0155 D1 (first slice) — forensic timeline as a deterministic view over sealed evidence.

`nova forensics timeline` merges an incident's evidence (runs, sessions, lineage neighbours) into
one **deterministically ordered** event list, tie-broken on ``(ts, source_capsule, seq)`` so
re-running over the same sealed inputs is **byte-identical**. Missing evidence is recorded as
``gaps`` rather than raising (fail-open). This first slice is the pure deterministic merge core;
the incident/session/lineage collector that feeds it is a documented follow-on.
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from novafabric.forensics.timeline import (
    ForensicsTimeline,
    TimelineEvent,
    merge_timeline,
    parse_instant,
)

_RECORDS = [
    {"ts": "2026-07-16T10:00:02Z", "source_capsule": "run-b", "seq": 0, "kind": "run"},
    {"ts": "2026-07-16T10:00:01Z", "source_capsule": "run-a", "seq": 1, "kind": "session"},
    {"ts": "2026-07-16T10:00:01Z", "source_capsule": "run-a", "seq": 0, "kind": "run"},
    {"ts": "2026-07-16T10:00:01Z", "source_capsule": "run-b", "seq": 0, "kind": "lineage-edge"},
]


def test_events_sorted_by_ts_then_capsule_then_seq():
    tl = merge_timeline("INC-1", _RECORDS)
    order = [(e.ts, e.source_capsule, e.seq) for e in tl.events]
    assert order == sorted(order)  # deterministic total order on the triple
    # first is the earliest ts; the ts-tie is broken by capsule then seq
    assert order[0] == ("2026-07-16T10:00:01Z", "run-a", 0)
    assert order[1] == ("2026-07-16T10:00:01Z", "run-a", 1)
    assert order[2] == ("2026-07-16T10:00:01Z", "run-b", 0)


def test_reordering_input_is_byte_identical():
    tl1 = merge_timeline("INC-1", _RECORDS)
    tl2 = merge_timeline("INC-1", list(reversed(_RECORDS)))
    assert tl1.model_dump_json() == tl2.model_dump_json()


def test_gaps_are_recorded_not_raised_and_deduped_sorted():
    tl = merge_timeline("INC-1", _RECORDS, gaps=["run-z", "run-y", "run-z"])
    assert tl.gaps == ["run-y", "run-z"]  # deduped + deterministically sorted


def test_empty_incident_yields_empty_timeline():
    tl = merge_timeline("INC-1", [])
    assert isinstance(tl, ForensicsTimeline)
    assert tl.events == []
    assert tl.gaps == []


def test_accepts_timeline_event_objects_too():
    ev = TimelineEvent(ts="2026-07-16T09:00:00Z", source_capsule="run-a", seq=0, kind="run")
    tl = merge_timeline("INC-1", [ev])
    assert tl.events[0].source_capsule == "run-a"


def test_incident_id_is_carried():
    assert merge_timeline("INC-42", _RECORDS).incident_id == "INC-42"


def test_detail_is_optional_reference_only():
    # detail is a reference/summary; a record without it is fine (never fabricated)
    tl = merge_timeline(
        "INC-1",
        [{"ts": "2026-07-16T10:00:00Z", "source_capsule": "c", "seq": 0, "kind": "run"}],
    )
    assert tl.events[0].detail is None


def _ev(ts: str, capsule: str = "c", seq: int = 0) -> dict:
    return {"ts": ts, "source_capsule": capsule, "seq": seq, "kind": "run"}


def test_fractional_seconds_sort_after_the_whole_second():
    # As strings ".5Z" < "Z", so the later event sorted first; the instant order is the truth.
    tl = merge_timeline(
        "INC-1", [_ev("2026-07-16T10:00:00.5Z", "a"), _ev("2026-07-16T10:00:00Z", "b")]
    )
    assert [e.ts for e in tl.events] == ["2026-07-16T10:00:00Z", "2026-07-16T10:00:00.5Z"]


def test_mixed_offsets_sort_by_utc_instant():
    # 11:30+02:00 is 09:30Z (earliest); 10:00Z next; 06:00-05:00 is 11:00Z (latest). As strings
    # the -05:00 event would come first and the +02:00 one last.
    records = [
        _ev("2026-07-16T10:00:00Z", "utc"),
        _ev("2026-07-16T11:30:00+02:00", "cest"),
        _ev("2026-07-16T06:00:00-05:00", "est"),
    ]
    tl = merge_timeline("INC-1", records)
    assert [e.source_capsule for e in tl.events] == ["cest", "utc", "est"]
    # The ts is kept verbatim, never rewritten to UTC.
    assert tl.events[0].ts == "2026-07-16T11:30:00+02:00"


def test_z_and_plus_zero_are_the_same_instant_and_order_is_still_total():
    a = _ev("2026-07-16T10:00:00+00:00", "x")
    b = _ev("2026-07-16T10:00:00Z", "a")
    later = _ev("2026-07-16T10:00:01+00:00", "a")
    tl1 = merge_timeline("INC-1", [later, b, a])
    tl2 = merge_timeline("INC-1", [a, later, b])
    # Equal instants stay together, ahead of the later one, whatever their spelling.
    assert [e.ts for e in tl1.events][-1] == "2026-07-16T10:00:01+00:00"
    assert {e.ts for e in tl1.events[:2]} == {"2026-07-16T10:00:00+00:00", "2026-07-16T10:00:00Z"}
    # The verbatim ts breaks the tie deterministically, so re-runs are byte-identical.
    assert tl1.model_dump_json() == tl2.model_dump_json()


@pytest.mark.parametrize(
    "bad_ts",
    [
        "2026-07-16T10:00:00",  # naive: names no instant
        "2026-07-16",  # date only: naive
        "t",  # garbage
        "",  # empty
        "16/07/2026 10:00",  # not ISO-8601
    ],
)
def test_naive_or_garbage_ts_is_refused(bad_ts):
    with pytest.raises(ValidationError, match="ts"):
        TimelineEvent(ts=bad_ts, source_capsule="c", seq=0, kind="run")
    with pytest.raises(ValueError):
        merge_timeline("INC-1", [_ev(bad_ts)])


def test_parse_instant_normalises_to_utc():
    instant = parse_instant("2026-07-16T12:00:00+02:00")
    assert instant == datetime(2026, 7, 16, 10, 0, tzinfo=timezone.utc)
    assert instant.utcoffset() == timedelta(0)
