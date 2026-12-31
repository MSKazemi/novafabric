"""The MLflow demo capture measurement: its summary rules, and one real smallest run.

No time is asserted.
"""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "bench_mlflow_demo_capture.py"


def _load() -> ModuleType:
    spec = importlib.util.spec_from_file_location("bench_mlflow_demo_capture", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


bench = _load()


def _sample(arm: str, wall: float, error: str | None = None) -> dict[str, Any]:
    return {
        "workload": "demo", "arm": arm, "wall_s": wall, "cpu_s": wall / 2,
        "peak_rss_kib": 1000, "capsule_bytes": 500, "error": error,
    }


def test_a_percentile_is_one_of_the_values() -> None:
    values = [3.0, 1.0, 2.0, 4.0]

    assert bench.percentile(values, 50) == 2.0
    assert bench.percentile(values, 95) == 4.0
    assert bench.percentile([7.0], 2.5) == 7.0


def test_the_interval_is_the_same_for_the_same_seed_and_inside_the_values() -> None:
    values = [float(n) for n in range(1, 21)]

    low, high = bench.interval(values, 50, seed=3)

    assert (low, high) == bench.interval(values, 50, seed=3)
    assert 1.0 <= low <= bench.percentile(values, 50) <= high <= 20.0


def test_every_arm_is_scheduled_the_same_number_of_times_in_a_recorded_order() -> None:
    order = bench.schedule(repetitions=5, seed=1)

    assert order == bench.schedule(repetitions=5, seed=1)
    assert order != bench.schedule(repetitions=5, seed=2)
    assert len(order) == 5 * len(bench.ARMS) * len(bench.WORKLOADS)
    assert all(order.count((w, a)) == 5 for w in bench.WORKLOADS for a in bench.ARMS)


def test_a_failed_run_is_listed_and_is_in_no_number() -> None:
    samples = [
        _sample("sealed", 1.0),
        _sample("sealed", 99.0, error="not sealed"),
        _sample("agent", 0.1),
    ]

    summary = bench.summarize(samples, seed=1)["demo"]

    assert summary["sealed"]["runs"] == 2
    assert summary["sealed"]["failed"] == ["not sealed"]
    assert summary["sealed"]["wall_p95_s"] == 1.0
    assert summary["sealed"]["capsule_p50_bytes"] == 500
    assert "capsule_p50_bytes" not in summary["agent"]
    assert "captured" not in summary


def test_an_arm_in_which_every_run_failed_has_no_times() -> None:
    summary = bench.summarize([_sample("captured", 1.0, error="exit code 1")], seed=1)

    assert summary["demo"]["captured"] == {"runs": 1, "failed": ["exit code 1"]}


@pytest.mark.skipif(sys.platform != "linux", reason="peak RSS is read from wait4")
def test_the_smallest_measurement_runs_all_arms_without_a_failure(tmp_path: Path) -> None:
    out = tmp_path / "bench.json"

    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--repetitions", "1", "--warmup", "0", "--calls", "3",
         "--out", str(out)],
        capture_output=True, text=True, timeout=600,
    )  # fmt: skip

    assert result.returncode == 0, result.stderr
    report = json.loads(out.read_text(encoding="utf-8"))
    assert [s["error"] for s in report["samples"]] == [None] * 6
    assert set(report["summary"]) == {"demo", "many_calls"}
    assert report["summary"]["many_calls"]["sealed"]["capsule_p50_bytes"] > 0
