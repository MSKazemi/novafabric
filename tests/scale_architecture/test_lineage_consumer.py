from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.lineage.consumer import LineageConsumer

_SPOOL_HEADER_SIZE = 16


def _run(coro: Any) -> Any:
    return asyncio.run(coro)


@pytest.fixture()
def consumer() -> LineageConsumer:
    return LineageConsumer(nats_url="nats://test:4222", kuzu_path="/tmp/test.kuzu")


class TestEdgeExtraction:
    def test_run_started_with_parent_produces_spawned_by(
        self, consumer: LineageConsumer
    ) -> None:
        event = {
            "event_id": "e1",
            "event_type": "RunStarted",
            "run_id": "child-run",
            "parent_run_id": "parent-run",
        }
        edges = _run(consumer.run_once([event]))
        assert len(edges) == 1
        e = edges[0]
        assert e["edge_type"] == "SPAWNED_BY"
        assert e["src"] == "parent-run"
        assert e["dst"] == "child-run"
        assert e["source_event_id"] == "e1"

    def test_run_started_without_parent_produces_no_edges(
        self, consumer: LineageConsumer
    ) -> None:
        event = {
            "event_id": "e2",
            "event_type": "RunStarted",
            "run_id": "root-run",
        }
        edges = _run(consumer.run_once([event]))
        assert edges == []

    def test_artifact_produced_produces_produced_edge(
        self, consumer: LineageConsumer
    ) -> None:
        event = {
            "event_id": "e3",
            "event_type": "ArtifactProduced",
            "run_id": "run-99",
            "artifact_id": "artifact-abc",
        }
        edges = _run(consumer.run_once([event]))
        assert len(edges) == 1
        e = edges[0]
        assert e["edge_type"] == "PRODUCED"
        assert e["src"] == "run-99"
        assert e["dst"] == "artifact-abc"

    def test_artifact_consumed_produces_consumed_by_edge(
        self, consumer: LineageConsumer
    ) -> None:
        event = {
            "event_id": "e4",
            "event_type": "ArtifactConsumed",
            "run_id": "run-88",
            "artifact_id": "artifact-xyz",
        }
        edges = _run(consumer.run_once([event]))
        assert len(edges) == 1
        e = edges[0]
        assert e["edge_type"] == "CONSUMED_BY"
        assert e["src"] == "artifact-xyz"
        assert e["dst"] == "run-88"

    def test_unhandled_event_type_produces_no_edges(
        self, consumer: LineageConsumer
    ) -> None:
        event = {
            "event_id": "e5",
            "event_type": "PIIDetected",
            "run_id": "run-77",
        }
        edges = _run(consumer.run_once([event]))
        assert edges == []


class TestDuplicateWindowConfig:
    def test_default_duplicate_window_is_120s(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("NOVA_NATS_DUPLICATE_WINDOW_S", raising=False)
        c = LineageConsumer(nats_url="nats://test:4222")
        assert c.duplicate_window_s == 120.0

    def test_duplicate_window_from_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setenv("NOVA_NATS_DUPLICATE_WINDOW_S", "300")
        c = LineageConsumer(nats_url="nats://test:4222")
        assert c.duplicate_window_s == 300.0

    def test_duplicate_window_constructor_override(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setenv("NOVA_NATS_DUPLICATE_WINDOW_S", "300")
        c = LineageConsumer(nats_url="nats://test:4222", duplicate_window_s=60.0)
        assert c.duplicate_window_s == 60.0


class TestDeduplication:
    def test_duplicate_event_id_ignored(self, consumer: LineageConsumer) -> None:
        event = {
            "event_id": "dup-id",
            "event_type": "ArtifactProduced",
            "run_id": "run-1",
            "artifact_id": "art-1",
        }
        # Send same event twice
        edges = _run(consumer.run_once([event, event]))
        # Should only produce one edge (second is deduplicated)
        assert len(edges) == 1

    def test_events_without_id_are_not_deduplicated(
        self, consumer: LineageConsumer
    ) -> None:
        event = {
            # No event_id
            "event_type": "ArtifactProduced",
            "run_id": "run-2",
            "artifact_id": "art-2",
        }
        edges = _run(consumer.run_once([event, event]))
        # Both processed since no deduplication key
        assert len(edges) == 2

    def test_redelivery_across_separate_batches_is_deduplicated(
        self, consumer: LineageConsumer
    ) -> None:
        """SCALE-ADR-001: at-least-once NATS delivery can redeliver a message
        in a *later* fetch() batch, not just within one — dedup must persist
        across separate run_once() calls on the same consumer instance."""
        event = {
            "event_id": "redelivered-id",
            "event_type": "ArtifactProduced",
            "run_id": "run-3",
            "artifact_id": "art-3",
        }
        first_batch = _run(consumer.run_once([event]))
        second_batch = _run(consumer.run_once([event]))  # simulates redelivery
        assert len(first_batch) == 1
        assert len(second_batch) == 0

    def test_dedup_cache_is_bounded(self) -> None:
        """The dedup cache must evict oldest entries rather than grow
        unboundedly over a long-running consumer's lifetime."""
        small_consumer = LineageConsumer(
            nats_url="nats://test:4222",
            kuzu_path="/tmp/test.kuzu",
            dedup_cache_size=3,
        )
        for i in range(5):
            event = {
                "event_id": f"id-{i}",
                "event_type": "ArtifactProduced",
                "run_id": f"run-{i}",
                "artifact_id": f"art-{i}",
            }
            _run(small_consumer.run_once([event]))

        assert len(small_consumer._seen_event_ids) == 3
        # Oldest entries (id-0, id-1) were evicted; newest (id-4) survives.
        assert "id-0" not in small_consumer._seen_event_ids
        assert "id-4" in small_consumer._seen_event_ids

        # A re-delivery of the evicted id-0 is (correctly) no longer caught —
        # documents the bounded-cache tradeoff rather than hiding it.
        replay_edges = _run(
            small_consumer.run_once(
                [
                    {
                        "event_id": "id-0",
                        "event_type": "ArtifactProduced",
                        "run_id": "run-0",
                        "artifact_id": "art-0",
                    }
                ]
            )
        )
        assert len(replay_edges) == 1


def _read_spool_envelopes(spool_dir: Path) -> list[dict[str, Any]]:
    envelopes: list[dict[str, Any]] = []
    for seg in sorted(spool_dir.glob("*.jsonl")):
        body = seg.read_bytes()[_SPOOL_HEADER_SIZE:]
        for line in body.splitlines():
            if line.strip():
                envelopes.append(json.loads(line))
    return envelopes


class TestRealProducerEndToEnd:
    """ADR-0220: the real production producer (CaptureOrchestrator ->
    SpoolSink) must emit events LineageConsumer can actually extract edges
    from — not just hand-built dict fixtures. Before ADR-0220, the
    orchestrator emitted 'run.start'/'capsule.finalize' while this consumer
    only recognized 'RunStarted'/'ArtifactProduced'/'ArtifactConsumed' — a
    real producer/consumer mismatch that silently produced zero edges.
    """

    def test_orchestrator_run_boundary_events_produce_spawned_by_edge(
        self, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
    ) -> None:
        spool_dir = tmp_path / "spool"

        # Parent capsule: no NOVAFABRIC_PARENT_RUN_ID set.
        monkeypatch.delenv("NOVAFABRIC_PARENT_RUN_ID", raising=False)
        monkeypatch.delenv("NOVAFABRIC_GLOBAL_RUN_ID", raising=False)
        script = tmp_path / "agent.py"
        script.write_text("pass\n")
        parent_orch = CaptureOrchestrator(
            base_dir=tmp_path / "runs", emit_spool=True, spool_dir=spool_dir
        )
        parent_result = parent_orch.run(command=[sys.executable, str(script)])

        # Child capsule: NOVAFABRIC_PARENT_RUN_ID points back at the parent.
        monkeypatch.setenv("NOVAFABRIC_PARENT_RUN_ID", parent_result.run_id)
        child_orch = CaptureOrchestrator(
            base_dir=tmp_path / "runs", emit_spool=True, spool_dir=spool_dir
        )
        child_result = child_orch.run(command=[sys.executable, str(script)])

        envelopes = _read_spool_envelopes(spool_dir)
        assert {"RunStarted", "RunCompleted"} <= {e["event_type"] for e in envelopes}

        consumer = LineageConsumer(nats_url="nats://test:4222", kuzu_path="/tmp/test.kuzu")
        edges = asyncio.run(consumer.run_once(envelopes))

        spawned_by = [e for e in edges if e["edge_type"] == "SPAWNED_BY"]
        assert len(spawned_by) == 1
        assert spawned_by[0]["src"] == parent_result.run_id
        assert spawned_by[0]["dst"] == child_result.run_id


class TestMalformedEvents:
    """review replay-lineage-registry-12: one event without a run_id raised KeyError
    out of the batch (killing the NATS loop, redelivered forever), and an event id was
    marked seen before processing, so a retry was dropped as a duplicate."""

    def test_a_malformed_event_is_skipped_and_the_rest_of_the_batch_is_kept(
        self, consumer: LineageConsumer, caplog: pytest.LogCaptureFixture
    ) -> None:
        events = [
            {"event_id": "bad", "event_type": "ArtifactProduced", "artifact_id": "a"},  # no run_id
            {"event_id": "good", "event_type": "ArtifactProduced", "run_id": "r", "artifact_id": "a"},
        ]
        edges = _run(consumer.run_once(events))
        assert [(e["src"], e["dst"]) for e in edges] == [("r", "a")]
        assert consumer.malformed_events == 1
        assert "bad" in caplog.text

    def test_a_non_object_event_is_skipped(self, consumer: LineageConsumer) -> None:
        assert _run(consumer.run_once([[1, 2], "x", None])) == []  # type: ignore[list-item]
        assert consumer.malformed_events == 3

    def test_an_id_is_remembered_only_after_it_was_processed(
        self, consumer: LineageConsumer
    ) -> None:
        bad = {"event_id": "e1", "event_type": "ArtifactProduced", "artifact_id": "a"}
        assert _run(consumer.run_once([bad])) == []
        # The producer re-sends the same event id, now well-formed: not a duplicate.
        fixed = {**bad, "run_id": "r"}
        assert [(e["src"], e["dst"]) for e in _run(consumer.run_once([fixed]))] == [("r", "a")]
        # A genuine redelivery of the processed event is still dropped.
        assert _run(consumer.run_once([fixed])) == []

    def test_a_handler_failure_is_not_remembered_as_seen(
        self, consumer: LineageConsumer, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls = {"n": 0}
        original = consumer._process_event

        async def flaky(event: dict[str, Any]) -> list[dict[str, Any]]:
            calls["n"] += 1
            if calls["n"] == 1:
                raise RuntimeError("transient")
            return await original(event)

        monkeypatch.setattr(consumer, "_process_event", flaky)
        event = {"event_id": "e2", "event_type": "ArtifactProduced", "run_id": "r", "artifact_id": "a"}
        assert _run(consumer.run_once([event])) == []
        assert len(_run(consumer.run_once([event]))) == 1


class TestFieldTypes:
    """An unhashable event_id raised TypeError out of run_once (from the NATS loop: no
    ack, redelivered into the same crash), and a non-string run/artifact id reached the
    string-typed COPY, where it failed the flush and dropped every buffered edge."""

    _GOOD = {"event_id": "ok", "event_type": "ArtifactProduced", "run_id": "r", "artifact_id": "a"}

    @pytest.mark.parametrize("event_id", [["x"], {"id": "x"}, 7, 1.5, True])
    def test_a_non_string_event_id_is_skipped_and_the_batch_kept(
        self, consumer: LineageConsumer, event_id: Any
    ) -> None:
        bad = {**self._GOOD, "event_id": event_id}
        edges = _run(consumer.run_once([bad, self._GOOD]))
        assert [(e["src"], e["dst"], e["source_event_id"]) for e in edges] == [("r", "a", "ok")]
        assert consumer.malformed_events == 1

    def test_a_skipped_event_id_is_not_remembered(self, consumer: LineageConsumer) -> None:
        _run(consumer.run_once([{**self._GOOD, "event_id": ["ok"]}]))
        assert len(_run(consumer.run_once([self._GOOD]))) == 1

    @pytest.mark.parametrize(
        "event",
        [
            {"event_type": "ArtifactProduced", "run_id": 123, "artifact_id": "a"},
            {"event_type": "ArtifactProduced", "run_id": "r", "artifact_id": ["a"]},
            {"event_type": "ArtifactConsumed", "run_id": "r", "artifact_id": None},
            {"event_type": "RunStarted", "run_id": {"x": 1}, "parent_run_id": "p"},
            {"event_type": "RunStarted", "run_id": "c", "parent_run_id": 9},
        ],
    )
    def test_a_non_string_endpoint_is_skipped_not_buffered(
        self, consumer: LineageConsumer, event: dict[str, Any]
    ) -> None:
        edges = _run(consumer.run_once([{**event, "event_id": "bad"}, self._GOOD]))
        assert [(e["src"], e["dst"]) for e in edges] == [("r", "a")]
        assert all(isinstance(e["src"], str) and isinstance(e["dst"], str) for e in edges)
        assert consumer.malformed_events == 1

    def test_a_missing_artifact_id_still_records_an_empty_endpoint(
        self, consumer: LineageConsumer
    ) -> None:
        """Unchanged edge case: an absent artifact_id defaults to "" (a string)."""
        event = {"event_id": "e", "event_type": "ArtifactProduced", "run_id": "r"}
        assert [(e["src"], e["dst"]) for e in _run(consumer.run_once([event]))] == [("r", "")]
        assert consumer.malformed_events == 0
