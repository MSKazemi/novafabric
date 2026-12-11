"""A ``ConsumedEnergyRaw`` cell that is not a reading is never a measurement.

``float()`` accepts ``nan``, ``inf`` and negative numbers, and Slurm's
``NO_VAL64`` sentinel parses as ~1.8e19 J. Each used to become a
``confidence: measured`` / ``direct_counter`` receipt that then failed
``nova energy verify``'s finite, non-negative rule. They are skipped like any
non-numeric cell now.
"""

from __future__ import annotations

import pytest

from novafabric.energy._attribution import load_receipts
from novafabric.energy._sacct import parse_sacct_energy
from novafabric.runners._slurm_energy import capture_slurm_energy

_NO_VAL64 = "18446744073709551614"
_INFINITE64 = "18446744073709551615"


def _sacct(*cells: str) -> str:
    rows = "".join(f"{cell}|00:00:30|1\n" for cell in cells)
    return "ConsumedEnergyRaw|Elapsed|NNodes\n" + rows


@pytest.mark.parametrize(
    "cell", ["nan", "NaN", "inf", "-inf", "Infinity", "-1", "-0.5", _NO_VAL64, _INFINITE64]
)
def test_a_non_reading_cell_alone_parses_as_none(cell: str) -> None:
    assert parse_sacct_energy(_sacct(cell)) is None


@pytest.mark.parametrize("cell", ["nan", "inf", "-1", _NO_VAL64])
def test_a_non_reading_cell_is_skipped_for_the_next_reading(cell: str) -> None:
    assert parse_sacct_energy(_sacct(cell, "900000")) == 900_000.0


def test_a_genuine_reading_still_parses() -> None:
    assert parse_sacct_energy(_sacct("1500000")) == 1_500_000.0
    # Zero is a parsable value here; the capture step decides whether it is a
    # measurement (it records an `unavailable` receipt without a counter probe).
    assert parse_sacct_energy(_sacct("0")) == 0.0


def test_largest_value_below_the_sentinel_still_parses() -> None:
    # 2**53 is exactly representable and far below NO_VAL64.
    assert parse_sacct_energy(_sacct(str(2**53))) == float(2**53)


@pytest.mark.parametrize("cell", ["nan", "inf", "-5", _NO_VAL64])
def test_capture_writes_no_measured_receipt_for_a_non_reading(tmp_path, cell: str) -> None:
    receipt = capture_slurm_energy(
        capsule_dir=tmp_path,
        job_id="4242",
        sacct_output=_sacct(cell),
        run_id="run-abc",
        node_id="n1",
        energy_counter_available=True,
    )

    assert receipt is None
    assert load_receipts(tmp_path) == []
    assert not (tmp_path / "energy-receipts.jsonl").exists()


def test_capture_still_records_a_real_reading_after_a_non_reading(tmp_path) -> None:
    receipt = capture_slurm_energy(
        capsule_dir=tmp_path,
        job_id="4242",
        sacct_output=_sacct("nan", "123456"),
        run_id="run-abc",
        node_id="n1",
        energy_counter_available=True,
    )

    assert receipt is not None
    assert receipt.measured_joules == 123456.0
    assert receipt.consistency_errors() == []
