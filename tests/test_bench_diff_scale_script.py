"""``scripts/bench_diff_scale.py`` still builds its capsules and measures them (issue #270)."""

from __future__ import annotations

import importlib.util
from pathlib import Path
from types import ModuleType

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "bench_diff_scale.py"


def _bench() -> ModuleType:
    spec = importlib.util.spec_from_file_location("bench_diff_scale", SCRIPT)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.mark.parametrize("shape", ["sparse", "loop", "churn", "churn-drop"])
def test_each_shape_pairs_every_call_and_measures_both_requests(tmp_path: Path, shape: str) -> None:
    result = _bench().measure(tmp_path, 120, shape)

    assert result["model_call_pairs"] == 120
    assert result["tool_call_pairs"] == 120
    assert result["api_diff_bytes"] > 0 and result["api_run_bytes"] > 0


def test_no_calls_is_refused() -> None:
    with pytest.raises(SystemExit):
        _bench().main(["--calls", "0"])


def test_the_bench_measures_past_the_api_record_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It measures what a comparison costs, so the server's limits must not refuse it."""
    monkeypatch.setenv("NOVA_SERVE_MAX_DIFF_CALLS", "10")
    monkeypatch.setenv("NOVA_SERVE_MAX_DIFF_BYTES", "10")
    assert _bench().measure(tmp_path, 120, "sparse")["api_diff_bytes"] > 0
