"""Root-cause ranking must not crash on a mix of naive and aware timestamps.

Edge ``created_at`` is a free string in the lineage-edge schema, so an imported
capsule can carry ``2026-01-01T00:00:00`` (no offset) beside our own ``…Z``.
``max()`` / subtraction over a naive and an aware datetime raised ``TypeError``
out of :func:`rank_root_causes` (and so out of ``nova lineage root-cause``).
A timestamp without an offset is now read as UTC.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from novafabric.lineage._store import LineageStore
from novafabric.lineage._types import LineageEdge, node_id_for
from novafabric.lineage.analytics.root_cause import _parse_ts, rank_root_causes


def _consumed(run_id: str, asset_ref: str, created_at: str, **extra: str) -> LineageEdge:
    return LineageEdge(
        edge_type="consumed",
        source={"kind": "run", "run_id": run_id},
        target={"kind": "asset", "registry": "local", "asset_ref": asset_ref, **extra},
        confidence="observed",
        capsule_run_id=run_id,
        created_at=created_at,
    )


def _recency(report_suspects: list, node_id: str) -> str:
    (suspect,) = [s for s in report_suspects if s.node_id == node_id]
    (signal,) = [sig for sig in suspect.signals if sig.startswith("recency:")]
    return signal


def test_mixed_naive_and_aware_edge_times_rank_without_error(tmp_path: Path) -> None:
    store = LineageStore(db_path=tmp_path / "mixed.db")
    store.insert_edge(_consumed("run-x", "old@v1", "2026-01-01T00:00:00"))  # naive
    store.insert_edge(_consumed("run-x", "new@v1", "2026-01-02T00:00:00Z"))  # aware

    report = rank_root_causes(store, "run-x")

    old_id = node_id_for("asset", "local:old@v1")
    new_id = node_id_for("asset", "local:new@v1")
    # The naive stamp is read as UTC: exactly one half-life (24 h) older.
    assert _recency(report.suspects, new_id).startswith("recency: 1.00")
    assert _recency(report.suspects, old_id).startswith("recency: 0.50")


def test_naive_payload_timestamp_beside_aware_edge_time(tmp_path: Path) -> None:
    store = LineageStore(db_path=tmp_path / "payload.db")
    store.insert_edge(
        _consumed(
            "run-y", "p@v1", "2026-03-01T00:00:00Z", started_at="2026-02-28T00:00:00"
        )
    )
    store.insert_edge(_consumed("run-y", "q@v1", "2026-03-01T00:00:00Z"))

    report = rank_root_causes(store, "run-y")

    p_id = node_id_for("asset", "local:p@v1")
    q_id = node_id_for("asset", "local:q@v1")
    assert _recency(report.suspects, q_id).startswith("recency: 1.00")
    assert _recency(report.suspects, p_id).startswith("recency: 0.50")


def test_parse_ts_makes_every_value_aware() -> None:
    assert _parse_ts("2026-01-01T00:00:00") == datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert _parse_ts("2026-01-01T00:00:00Z") == datetime(2026, 1, 1, tzinfo=timezone.utc)
    offset = _parse_ts("2026-01-01T02:00:00+02:00")
    assert offset is not None
    assert offset == datetime(2026, 1, 1, tzinfo=timezone.utc)
    assert offset.utcoffset() is not None


def test_parse_ts_still_rejects_garbage() -> None:
    assert _parse_ts("not-a-time") is None
    assert _parse_ts("") is None
    assert _parse_ts(None) is None
