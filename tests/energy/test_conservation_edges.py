"""Conservation never reads ``balanced`` over a figure it could not compare.

Before: a 0 J node total was divided by 1 J (so ``divergence_pct`` was joules
x 100, not a percentage), and a NaN anywhere in the comparison made
``divergence > threshold`` false, which reported ``balanced``.
"""

from __future__ import annotations

import math

import pytest

from novafabric.capsule.ulid_util import new_ulid
from novafabric.energy import (
    ActionRef,
    AttributionMethod,
    CarbonAccountingMode,
    Confidence,
    CounterName,
    EnergyReceipt,
    Hardware,
    MeasurementScope,
    MeasurementSource,
)
from novafabric.energy._conservation import ConservationInputError, compute_conservation


def _measured(joules: float) -> EnergyReceipt:
    return EnergyReceipt(
        action_ref=ActionRef(kind="job_step", id=new_ulid()),
        run_id="run",
        capsule_id="sha256:" + "a" * 64,
        measured_joules=joules,
        measurement_source=MeasurementSource.RAPL_PKG,
        measurement_scope=MeasurementScope.PER_PACKAGE,
        confidence=Confidence.MEASURED,
        attribution_method=AttributionMethod.DIRECT_COUNTER,
        carbon_g_co2e=None,
        grid_intensity_g_per_kwh=None,
        carbon_accounting_mode=CarbonAccountingMode.UNKNOWN,
        hardware=Hardware(node_id="n1", counters_available=[CounterName.RAPL_PKG]),
        generated_at="2026-12-11T00:00:00+00:00",
    )


def _assert_unmeasurable(a) -> None:
    assert a.status == "unmeasurable"
    assert a.divergence_pct is None
    assert a.unattributed_joules is None


@pytest.mark.parametrize("node_total", [0.0, -0.0, -100.0, math.nan, math.inf, -math.inf])
def test_a_node_total_that_is_not_a_positive_measurement_is_unmeasurable(node_total) -> None:
    a = compute_conservation([_measured(0.0)], run_id="run", node_measured_joules=node_total)
    _assert_unmeasurable(a)


def test_zero_node_total_with_attributed_energy_is_not_a_joule_percentage() -> None:
    # Old code: |0 - 5| / 1.0 * 100 == 500 "percent" from a 0 J total.
    a = compute_conservation([_measured(5.0)], run_id="run", node_measured_joules=0.0)
    _assert_unmeasurable(a)
    assert a.attributed_joules_sum == 5.0


@pytest.mark.parametrize("bad", [math.nan, math.inf, -1.0])
def test_a_measured_receipt_with_a_non_measurement_figure_blocks_a_verdict(bad) -> None:
    receipts = [_measured(40.0), _measured(bad)]
    a = compute_conservation(receipts, run_id="run", node_measured_joules=40.0)
    _assert_unmeasurable(a)
    # The bad figure is left out of the sum, which stays finite (JSON-safe).
    assert a.attributed_joules_sum == 40.0
    assert a.receipts_measured == 2


@pytest.mark.parametrize("threshold", [math.nan, math.inf, -1.0])
def test_threshold_must_be_a_finite_non_negative_percentage(threshold) -> None:
    with pytest.raises(ConservationInputError, match="threshold_pct"):
        compute_conservation(
            [_measured(10.0)], run_id="run", node_measured_joules=100.0, threshold_pct=threshold
        )


@pytest.mark.parametrize("baseline", [math.nan, -math.inf, -5.0])
def test_idle_baseline_must_be_finite_non_negative_joules(baseline) -> None:
    with pytest.raises(ConservationInputError, match="idle_baseline_j"):
        compute_conservation(
            [_measured(10.0)], run_id="run", node_measured_joules=100.0, idle_baseline_j=baseline
        )


def test_conservation_input_error_is_a_value_error() -> None:
    assert issubclass(ConservationInputError, ValueError)


def test_a_valid_comparison_is_unchanged() -> None:
    a = compute_conservation(
        [_measured(45.0), _measured(45.0)],
        run_id="run",
        node_measured_joules=100.0,
        idle_baseline_j=10.0,
        threshold_pct=0.0,
    )
    assert a.status == "balanced"
    assert a.divergence_pct == 0.0
    assert a.unattributed_joules == 0.0


def test_a_small_positive_node_total_is_still_compared() -> None:
    a = compute_conservation([_measured(0.5)], run_id="run", node_measured_joules=1e-3)
    assert a.status == "diverged"
    assert a.divergence_pct is not None and math.isfinite(a.divergence_pct)
