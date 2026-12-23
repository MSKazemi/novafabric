"""``scripts/bench_capture_overhead_providers.py`` pairs a captured run with a control."""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "bench_capture_overhead_providers.py"


def _bench() -> ModuleType:
    spec = importlib.util.spec_from_file_location("bench_capture_overhead_providers", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("system", "sdk"), [("openai-compatible", "openai"), ("gemini", "google.genai")]
)
def test_one_pair_measures_both_arms(system: str, sdk: str) -> None:
    pytest.importorskip(sdk)

    result = _bench().measure(system, pairs=1, warmup=0, rounds=1)

    assert result["calls_per_run"] == 3
    for times in result["samples_s"].values():
        assert [len(times[arm]) for arm in ("control", "capture")] == [1, 1]
    # One pair, so the median difference is that pair's difference.
    process = result["process_ms"]
    assert process["added_median"] == process["added_min"] == process["added_max"]
    assert process["control_median"] > 0 and process["capture_median"] > 0


def test_a_capture_arm_that_captured_nothing_is_not_measured(tmp_path: Path) -> None:
    pytest.importorskip("openai")
    # Stands in for ``nova``: runs the workload and writes no capsule.
    not_nova = tmp_path / "not_nova.py"
    not_nova.write_text(
        "import subprocess, sys\nraise SystemExit(subprocess.call(sys.argv[-2:]))\n",
        encoding="utf-8",
    )

    with pytest.raises(RuntimeError, match="0 capsules"):
        _bench().measure(
            "openai-compatible", pairs=1, warmup=0, rounds=1,
            nova=[sys.executable, str(not_nova)],
        )


def test_the_summary_is_of_paired_differences() -> None:
    summary = _bench()._summary([1.0, 2.0, 3.0], [1.5, 2.1, 3.9])

    assert summary["added_median"] == 500.0
    assert (summary["added_min"], summary["added_p95"], summary["added_max"]) == (
        100.0, 900.0, 900.0
    )


@pytest.mark.parametrize(
    "argv", [["--pairs", "0"], ["--rounds", "0"], ["--warmup", "-1"], ["--system", "bedrock"]]
)
def test_unusable_arguments_are_refused_before_anything_runs(argv: list[str]) -> None:
    with pytest.raises(SystemExit) as refused:
        _bench().main(argv)

    assert refused.value.code == 2
