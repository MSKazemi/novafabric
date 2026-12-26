"""``scripts/bench_redact.py`` still builds its runs and measures their redaction."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "bench_redact.py"


def _bench() -> ModuleType:
    spec = importlib.util.spec_from_file_location("bench_redact", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize(
    ("shape", "findings"), [("objects", 0), ("numbers", 0), ("secrets", 344), ("signed", 0)]
)
def test_each_shape_is_redacted_and_timed(tmp_path: Path, shape: str, findings: int) -> None:
    result = _bench().measure(shape, 10_000, tmp_path)

    assert result["findings"] == findings  # one for each record of 29 bytes
    assert result["mb"] == 0.01
    assert result["cpu_s"] >= 0 and result["wall_s"] >= 0


def test_a_time_limit_is_passed_on_and_reported(tmp_path: Path) -> None:
    result = _bench().measure("secrets", 10_000, tmp_path, time_limit=3600)

    assert (result["limit_s"], result["stopped"], result["findings"]) == (3600, False, 344)
