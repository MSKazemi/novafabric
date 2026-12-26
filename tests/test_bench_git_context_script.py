"""The git start-time measurement runs and reports every case. No time is asserted."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "bench_git_context.py"


@pytest.mark.skipif(shutil.which("git") is None, reason="needs git")
def test_the_smallest_measurement_reports_every_case() -> None:
    result = subprocess.run(
        [sys.executable, str(SCRIPT), "--files", "3", "--calls", "2", "--hanging-calls", "1",
         "--starts", "1"],
        capture_output=True, text=True, timeout=300,
    )  # fmt: skip
    assert result.returncode == 0, result.stderr
    report = json.loads(result.stdout)
    assert set(report["cases"]) == {"off/3", "clean/3", "start/3", "touched/3", "hanging_git"}
    assert report["cases"]["start/3"]["pairs"] == 1
    # A git that never answers was really waited for, up to the limit.
    assert report["cases"]["hanging_git"]["median_ms"] >= report["time_limit_s"] * 1000 - 50
