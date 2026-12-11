"""Insights cost hotspots skip NaN, infinities and integers too large for a float.

A lineage node payload is an edge endpoint, which the edge schema leaves open,
and Python's JSON reader accepts ``NaN`` / ``Infinity``. A ``NaN`` cost broke the
hotspot ordering and made ``nova insights --output json`` print ``NaN``, which
no strict JSON parser accepts; a 400-digit integer raised ``OverflowError``.
"""
from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any

from novafabric.lineage._store import LineageStore
from novafabric.lineage._types import LineageEdge
from novafabric.lineage.analytics.insights import _payload_cost, build_insights_report


def _store_with_costs(tmp_path: Path, costs: dict[str, Any]) -> LineageStore:
    store = LineageStore(db_path=tmp_path / "cost.db")
    for run_id, cost in costs.items():
        store.insert_edge(
            LineageEdge(
                edge_type="consumed",
                source={"kind": "run", "run_id": run_id, "cost_usd": cost},
                target={"kind": "asset", "registry": "local", "asset_ref": f"{run_id}@v1"},
                confidence="observed",
                capsule_run_id=run_id,
            )
        )
    return store


def test_only_non_finite_costs_degrade_to_unavailable(tmp_path: Path) -> None:
    store = _store_with_costs(
        tmp_path, {"run-nan": math.nan, "run-inf": math.inf, "run-ninf": -math.inf}
    )
    report = build_insights_report(store)
    assert report.cost_hotspots is None
    assert "unavailable" in report.cost_note


def test_finite_cost_kept_beside_non_finite_and_json_is_strict(tmp_path: Path) -> None:
    store = _store_with_costs(
        tmp_path, {"run-nan": math.nan, "run-ok": 3.0, "run-inf": math.inf}
    )
    report = build_insights_report(store)
    assert report.cost_hotspots == [{"kind": "run", "ref": "run-ok", "cost_usd": 3.0}]
    # allow_nan=False raises ValueError on NaN/inf: the report is strict JSON.
    json.dumps(report.as_dict(), allow_nan=False)


def test_non_finite_key_falls_through_to_next_cost_key() -> None:
    assert _payload_cost({"cost_usd": math.nan, "total_cost_usd": 2.0}) == 2.0
    assert _payload_cost({"cost_usd": math.inf, "usage_totals": {"cost": 1.5}}) == 1.5


def test_integer_too_large_for_float_is_skipped() -> None:
    assert _payload_cost({"cost_usd": 10**400}) is None
    assert _payload_cost({"cost_usd": 10**400, "cost": 4}) == 4.0


def test_ordinary_costs_unchanged() -> None:
    assert _payload_cost({"cost_usd": 12.5}) == 12.5
    assert _payload_cost({"cost_usd": 0}) == 0.0
    assert _payload_cost({"cost_usd": True}) is None
    assert _payload_cost({}) is None
