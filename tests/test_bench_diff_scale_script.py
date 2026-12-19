"""``scripts/bench_diff_scale.py`` still builds its capsules and measures them (issue #270)."""

from __future__ import annotations

import importlib.util
import json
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


def _aligner(monkeypatch: pytest.MonkeyPatch, limit: float | None = None) -> ModuleType:
    """The script, with the alignment's work limit set to ``limit`` for this test."""
    from novafabric.diff import _align

    if limit is not None:
        monkeypatch.setattr(_align, "MAX_MATCH_WORK", limit)
    return _bench()


def test_the_aligner_alone_pairs_two_streams_that_differ_by_one_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = _aligner(monkeypatch).measure_aligner(300)

    assert result["tool_pairs"] == 300 and result["model_pairs"] == 300
    assert result["tool_approximate"] is False and result["model_approximate"] is False
    assert result["tool_seconds"] >= 0 and result["model_seconds"] >= 0
    assert result["align_rss_growth_mb"] >= 0
    assert "traced_peak_mb" not in result


def test_the_aligner_alone_says_when_the_limit_made_it_approximate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = _aligner(monkeypatch, limit=1_000).measure_aligner(300)

    assert result["tool_approximate"] is True and result["model_approximate"] is True
    assert result["tool_pairs"] == 300 and result["model_pairs"] == 300


def test_exact_lifts_the_limit_for_the_measurement_and_restores_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from novafabric.diff import _align

    bench = _aligner(monkeypatch, limit=1_000)
    result = bench.measure_aligner(300, exact=True)

    assert result["tool_approximate"] is False and result["model_approximate"] is False
    assert _align.MAX_MATCH_WORK == 1_000


def test_the_exact_pairing_is_the_bounded_pairing_on_one_dropped_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The one-dropped-call case the table measures: both passes find the same pairs."""
    bench = _aligner(monkeypatch)
    exact = bench.measure_aligner(400, exact=True)
    bounded = _aligner(monkeypatch, limit=1_000).measure_aligner(400)

    assert (exact["tool_unpaired_a"], exact["tool_unpaired_b"]) == (
        bounded["tool_unpaired_a"],
        bounded["tool_unpaired_b"],
    ) == (1, 0)
    assert (exact["model_unpaired_a"], exact["model_unpaired_b"]) == (1, 0)


def test_trace_memory_adds_the_alignments_own_peak(monkeypatch: pytest.MonkeyPatch) -> None:
    result = _aligner(monkeypatch).measure_aligner(300, trace_memory=True)

    assert result["traced_peak_mb"] > 0


def test_main_prints_the_aligner_measurement_as_json(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _aligner(monkeypatch).main(["--aligner-only", "--calls", "200"]) == 0
    printed = json.loads(capsys.readouterr().out)

    assert printed["calls_per_stream"] == 200 and printed["mode"] == "bounded"
    assert _aligner(monkeypatch).main(["--aligner-only", "--exact", "--calls", "200"]) == 0
    assert json.loads(capsys.readouterr().out)["mode"] == "exact"
