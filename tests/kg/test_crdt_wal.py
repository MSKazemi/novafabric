"""Tests for WAL-backed CRDTAccumulator.

Tests crash recovery, sentinel writing, WAL replay, and flush behaviour.
No network or database dependencies — all tests run in a tmp_path directory.
"""
from __future__ import annotations

from pathlib import Path

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _make_accumulator(wal_dir: Path, filename: str = "test.wal") -> object:
    from novafabric.kg.crdt import CRDTAccumulator

    return CRDTAccumulator(wal_path=wal_dir / filename)


# ---------------------------------------------------------------------------
# Basic WAL behaviour
# ---------------------------------------------------------------------------


def test_wal_created_on_first_accumulate(tmp_path: Path) -> None:
    """WAL file is created when the first event is accumulated."""
    acc = _make_accumulator(tmp_path)
    acc.accumulate("agent-1", "gpt-4o", "CALLS", "cap-1")  # type: ignore[attr-defined]
    wal_file = tmp_path / "test.wal"
    assert wal_file.exists()
    assert wal_file.stat().st_size > 0


def test_wal_flush_writes_sentinel(tmp_path: Path) -> None:
    """flush() writes FLUSH_CONFIRMED sentinel to the WAL."""
    from novafabric.kg.crdt import CRDTAccumulator

    acc = CRDTAccumulator(wal_path=tmp_path / "test.wal")
    acc.accumulate("a", "b", "CALLS", "cap-1")
    acc.flush()
    wal_bytes = (tmp_path / "test.wal").read_bytes()
    assert b"FLUSH_CONFIRMED" in wal_bytes


def test_wal_flush_resets_counters(tmp_path: Path) -> None:
    """After flush(), len(accumulator) == 0."""
    acc = _make_accumulator(tmp_path)
    acc.accumulate("a", "b", "CALLS", "cap-1")  # type: ignore[attr-defined]
    assert len(acc) == 1  # type: ignore[arg-type]
    acc.flush()  # type: ignore[attr-defined]
    assert len(acc) == 0  # type: ignore[arg-type]


def test_wal_accumulate_without_wal_path_still_works() -> None:
    """CRDTAccumulator without WAL path behaves as before (in-memory only)."""
    from novafabric.kg.crdt import CRDTAccumulator

    acc = CRDTAccumulator()
    acc.accumulate("a", "b", "CALLS", "cap-1", novaseal_valid=True)
    deltas = acc.flush()
    assert len(deltas) == 1
    assert deltas[0]["call_count"] == 1


# ---------------------------------------------------------------------------
# Crash recovery
# ---------------------------------------------------------------------------


def test_wal_recovery_replays_pending_increments(tmp_path: Path) -> None:
    """After a simulated crash (no FLUSH_CONFIRMED), WAL is replayed on init."""
    from novafabric.kg.crdt import CRDTAccumulator

    wal_path = tmp_path / "crash.wal"

    # Phase 1: accumulate 3 events, then "crash" (no flush)
    acc1 = CRDTAccumulator(wal_path=wal_path)
    acc1.accumulate("agent-1", "gpt-4o", "CALLS", "cap-1", novaseal_valid=True)
    acc1.accumulate("agent-1", "gpt-4o", "CALLS", "cap-2", novaseal_valid=False)
    acc1.accumulate("agent-2", "gpt-4o", "CALLS", "cap-3", novaseal_valid=True)
    # Crash — no flush()

    # Phase 2: new accumulator opens same WAL — should replay
    acc2 = CRDTAccumulator(wal_path=wal_path)
    assert len(acc2) == 3  # type: ignore[arg-type]
    deltas = acc2.flush()
    found = {(str(d["src"]), str(d["dst"])): int(d["call_count"]) for d in deltas}
    assert found[("agent-1", "gpt-4o")] == 2
    assert found[("agent-2", "gpt-4o")] == 1


def test_wal_recovery_skips_before_last_sentinel(tmp_path: Path) -> None:
    """Increments before the last FLUSH_CONFIRMED are NOT replayed."""
    from novafabric.kg.crdt import CRDTAccumulator

    wal_path = tmp_path / "sentinel.wal"

    # Phase 1: accumulate + flush (sentinel written)
    acc1 = CRDTAccumulator(wal_path=wal_path)
    acc1.accumulate("a", "b", "CALLS", "cap-1")
    acc1.flush()  # writes sentinel

    # Phase 2: accumulate 2 more events, then crash
    acc2 = CRDTAccumulator(wal_path=wal_path)
    # After recovery acc2 should be empty (pre-sentinel was flushed)
    # But we haven't added new events yet — len should be 0
    assert len(acc2) == 0  # type: ignore[arg-type]

    # Now add new events (these will be in WAL after the sentinel)
    acc2.accumulate("a", "b", "CALLS", "cap-2")
    acc2.accumulate("a", "b", "CALLS", "cap-3")
    # Simulate crash (no flush)

    # Phase 3: recovery — should replay only the 2 new events
    acc3 = CRDTAccumulator(wal_path=wal_path)
    assert len(acc3) == 2  # type: ignore[arg-type]


def test_wal_recovery_with_empty_wal(tmp_path: Path) -> None:
    """Empty WAL file is handled gracefully — accumulator starts empty."""
    wal_path = tmp_path / "empty.wal"
    wal_path.write_bytes(b"")  # empty file
    from novafabric.kg.crdt import CRDTAccumulator

    acc = CRDTAccumulator(wal_path=wal_path)
    assert len(acc) == 0  # type: ignore[arg-type]


def test_wal_recovery_with_corrupted_line(tmp_path: Path) -> None:
    """Corrupted JSON lines in WAL are skipped gracefully."""
    wal_path = tmp_path / "corrupt.wal"
    # Write one valid line, one corrupt line, one valid line
    import json as _json

    valid = _json.dumps({"k": ["a", "b", "CALLS"], "cid": "cap-1", "v": 0}).encode()
    corrupt = b"NOT_JSON_AT_ALL\n"
    valid2 = _json.dumps({"k": ["a", "c", "USES_TOOL"], "cid": "cap-2", "v": 1}).encode()
    wal_path.write_bytes(valid + b"\n" + corrupt + valid2 + b"\n")

    from novafabric.kg.crdt import CRDTAccumulator

    acc = CRDTAccumulator(wal_path=wal_path)
    # Two valid entries should be replayed
    assert len(acc) == 2  # type: ignore[arg-type]


def test_wal_multiple_flush_cycles(tmp_path: Path) -> None:
    """Multiple flush cycles do not accumulate stale data from previous cycles."""
    from novafabric.kg.crdt import CRDTAccumulator

    wal_path = tmp_path / "multi.wal"

    acc = CRDTAccumulator(wal_path=wal_path)
    acc.accumulate("a", "b", "CALLS", "cap-1")
    acc.flush()

    acc.accumulate("a", "b", "CALLS", "cap-2")
    deltas = acc.flush()

    # Only the second cycle's event should appear
    assert len(deltas) == 1
    assert deltas[0]["call_count"] == 1


# ---------------------------------------------------------------------------
# Review eval-adapters-query-15: confirm only after the store write
# ---------------------------------------------------------------------------


class _FlakyStore:
    """A store whose USES_TOOL upserts fail; CALLS upserts succeed."""

    def __init__(self, crash: BaseException | None = None) -> None:
        self.calls: list[tuple[str, str, int]] = []
        self._crash = crash

    def upsert_calls_edge(self, agent_id: str, model_id: str, call_count: int, **_: object) -> None:
        if self._crash is not None:
            raise self._crash
        self.calls.append((agent_id, model_id, call_count))

    def upsert_uses_tool_edge(self, **_: object) -> None:
        raise RuntimeError("store unavailable")

    def upsert_attributed_tool_edge(self, **_: object) -> None:
        raise RuntimeError("store unavailable")


def _pipeline(store: object, wal: Path) -> object:
    from novafabric.kg.pipeline import KGIngestionPipeline

    return KGIngestionPipeline(store, wal_path=str(wal))  # type: ignore[arg-type]


def _events(pipeline: object) -> None:
    for _ in range(2):
        pipeline.ingest_event(  # type: ignore[attr-defined]
            {"event_type": "ModelCallCompleted", "agent_id": "a", "model_id": "m", "capsule_id": "c"}
        )
    pipeline.ingest_event(  # type: ignore[attr-defined]
        {"event_type": "ToolCallCompleted", "agent_id": "a", "tool_name": "t", "capsule_id": "c"}
    )


def test_a_delta_the_store_refused_survives_a_restart(tmp_path: Path) -> None:
    from novafabric.kg.crdt import CRDTAccumulator

    wal = tmp_path / "kg.wal"
    store = _FlakyStore()
    pipeline = _pipeline(store, wal)
    _events(pipeline)
    assert pipeline.flush_to_store() == 1  # type: ignore[attr-defined]
    assert store.calls == [("a", "m", 2)]
    recovered = CRDTAccumulator(wal_path=wal).flush()
    assert [(d["edge_type"], d["call_count"]) for d in recovered] == [
        ("USES_TOOL", 1),
        ("ATTRIBUTED_TOOL", 1),
    ]


def test_a_crash_during_the_store_write_leaves_the_wal_unconfirmed(tmp_path: Path) -> None:
    import pytest

    from novafabric.kg.crdt import CRDTAccumulator

    wal = tmp_path / "kg.wal"
    pipeline = _pipeline(_FlakyStore(crash=KeyboardInterrupt()), wal)
    _events(pipeline)
    with pytest.raises(KeyboardInterrupt):
        pipeline.flush_to_store()  # type: ignore[attr-defined]
    recovered = sorted(
        (d["edge_type"], d["call_count"]) for d in CRDTAccumulator(wal_path=wal).flush()
    )
    assert recovered == [("ATTRIBUTED_TOOL", 1), ("CALLS", 2), ("USES_TOOL", 1)]


def test_a_requeued_delta_keeps_its_counts_across_two_restarts(tmp_path: Path) -> None:
    from novafabric.kg.crdt import CRDTAccumulator

    wal = tmp_path / "kg.wal"
    acc = CRDTAccumulator(wal_path=wal)
    for verified in (True, True, False):
        acc.accumulate("a", "t", "USES_TOOL", "cap-1", novaseal_valid=verified)
    acc.confirm(requeue=acc.pending())
    again = CRDTAccumulator(wal_path=wal)
    again.confirm(requeue=again.pending())
    (delta,) = CRDTAccumulator(wal_path=wal).flush()
    assert (delta["call_count"], delta["verified_count"]) == (3, 2)


# ---------------------------------------------------------------------------
# One malformed entry costs that entry, never the whole replay
# ---------------------------------------------------------------------------

_GOOD_1 = b'{"k":["a","b","CALLS"],"cid":"cap-1","v":0}\n'
_GOOD_2 = b'{"k":["a","c","USES_TOOL"],"cid":"cap-2","v":1}\n'


def _replayed(wal: Path, middle: bytes) -> list[tuple[str, int]]:
    from novafabric.kg.crdt import CRDTAccumulator

    wal.write_bytes(_GOOD_1 + middle + _GOOD_2)
    acc = CRDTAccumulator(wal_path=wal)
    return sorted((str(d["edge_type"]), int(d["call_count"])) for d in acc.pending())


def test_a_json_line_that_is_not_an_object_skips_only_that_line(tmp_path: Path) -> None:
    # Before: entry["k"] raised TypeError and the replay cleared everything.
    assert _replayed(tmp_path / "w.wal", b"123\n") == [("CALLS", 1), ("USES_TOOL", 1)]


def test_an_entry_without_k_skips_only_that_line(tmp_path: Path) -> None:
    middle = b'{"cid":"cap-9","v":1}\n'
    assert _replayed(tmp_path / "w.wal", middle) == [("CALLS", 1), ("USES_TOOL", 1)]


def test_a_non_integer_count_skips_only_that_line(tmp_path: Path) -> None:
    middle = b'{"k":["a","d","CALLS"],"cid":"cap-9","n":"lots","nv":0}\n'
    assert _replayed(tmp_path / "w.wal", middle) == [("CALLS", 1), ("USES_TOOL", 1)]


def test_a_negative_count_never_shrinks_the_grow_only_counter(tmp_path: Path) -> None:
    middle = b'{"k":["a","b","CALLS"],"cid":"cap-9","n":-5,"nv":0}\n'
    assert _replayed(tmp_path / "w.wal", middle) == [("CALLS", 1), ("USES_TOOL", 1)]


def test_bytes_that_are_not_utf8_skip_only_that_line(tmp_path: Path) -> None:
    # UnicodeDecodeError is a ValueError but not a JSONDecodeError.
    assert _replayed(tmp_path / "w.wal", b"\xff\xfe\xfd\n") == [
        ("CALLS", 1),
        ("USES_TOOL", 1),
    ]


def test_a_k_that_is_a_string_is_not_split_into_characters(tmp_path: Path) -> None:
    middle = b'{"k":"xyz","cid":"cap-9","v":0}\n'
    assert _replayed(tmp_path / "w.wal", middle) == [("CALLS", 1), ("USES_TOOL", 1)]


def test_a_valid_counted_line_still_replays_beside_a_bad_one(tmp_path: Path) -> None:
    middle = b'null\n{"k":["a","b","CALLS"],"cid":"cap-3","n":4,"nv":2}\n'
    assert _replayed(tmp_path / "w.wal", middle) == [("CALLS", 5), ("USES_TOOL", 1)]


def test_recovered_increments_survive_the_next_confirm(tmp_path: Path) -> None:
    from novafabric.kg.crdt import CRDTAccumulator

    wal = tmp_path / "w.wal"
    wal.write_bytes(_GOOD_1 + b"[]\n" + _GOOD_2)
    acc = CRDTAccumulator(wal_path=wal)
    acc.confirm(requeue=acc.pending())  # the store refused everything
    again = CRDTAccumulator(wal_path=wal)
    assert len(again) == 2  # type: ignore[arg-type]


def test_an_unreadable_wal_still_starts_empty(tmp_path: Path) -> None:
    from novafabric.kg.crdt import CRDTAccumulator

    wal = tmp_path / "w.wal"
    wal.mkdir()  # exists, but open() raises IsADirectoryError (an OSError)
    acc = CRDTAccumulator(wal_path=wal)
    assert len(acc) == 0  # type: ignore[arg-type]
