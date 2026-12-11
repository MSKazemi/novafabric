"""Capture Slurm ``sacct`` measured energy into receipts (ADR-0093 §A2).

The SLURM runner already shells out to ``sacct``; on job completion it can also
request ``ConsumedEnergyRaw,Elapsed,NNodes`` and record a *measured* per-job
energy receipt — the strongest receipt class (an independent counter total the
conservation check reconciles against). The live ``sacct`` call needs a real
cluster; this module is the **pure, testable step**: given a captured
``sacct -P`` string, it parses the joules + elapsed and appends an
``sacct_energy``/``measured`` receipt to ``energy-receipts.jsonl``.

Keeping the parse/receipt step a pure function (driven by a captured string in
unit tests) means the live poll-loop wiring is the only piece that needs a real
Slurm cluster to validate.
"""

from __future__ import annotations

import json
from pathlib import Path

from novafabric._capsule_fs import open_capsule_member_for_write
from novafabric.capture._line_append import append_line
from novafabric.energy._attribution import RECEIPTS_FILE
from novafabric.energy._receipt import (
    ActionKind,
    ActionRef,
    EnergyReceipt,
    unavailable_receipt,
)
from novafabric.energy._sacct import parse_sacct_energy, sacct_job_receipt

#: the sacct --format the runner should request to get a measured energy total
SACCT_ENERGY_FORMAT = "JobID,State,ConsumedEnergyRaw,Elapsed,NNodes"


def _parse_elapsed_seconds(output: str) -> float | None:
    """Parse the first non-empty ``Elapsed`` value (``[DD-]HH:MM:SS``) → seconds."""
    lines = [ln for ln in output.splitlines() if ln.strip()]
    if len(lines) < 2:
        return None
    header = lines[0].split("|")
    try:
        col = header.index("Elapsed")
    except ValueError:
        return None
    for row in lines[1:]:
        fields = row.split("|")
        if col < len(fields) and fields[col].strip():
            return _elapsed_to_seconds(fields[col].strip())
    return None


def _elapsed_to_seconds(value: str) -> float | None:
    """Convert a Slurm ``Elapsed`` field (``[DD-]HH:MM:SS``) to seconds."""
    days = 0
    if "-" in value:
        day_part, _, value = value.partition("-")
        try:
            days = int(day_part)
        except ValueError:
            return None
    parts = value.split(":")
    try:
        nums = [int(p) for p in parts]
    except ValueError:
        return None
    seconds = 0
    for num in nums:
        seconds = seconds * 60 + num
    return float(days * 86400 + seconds)


def _append_receipt(capsule_dir: Path, receipt: EnergyReceipt) -> None:
    """Add one receipt line to ``energy-receipts.jsonl``.

    The file is never rewritten, so every line it already holds stays, including
    one no reader can parse.
    """
    line = json.dumps(receipt.to_record(), separators=(",", ":")) + "\n"
    with open_capsule_member_for_write(
        capsule_dir / RECEIPTS_FILE, mode="a", operation="writing energy receipts"
    ) as fh:
        append_line(fh, line.encode("utf-8"))


def capture_slurm_energy(
    *,
    capsule_dir: Path,
    job_id: str,
    sacct_output: str,
    run_id: str,
    node_id: str,
    energy_counter_available: bool | None = None,
) -> EnergyReceipt | None:
    """Parse a captured ``sacct`` energy string and append an energy receipt.

    Returns the appended :class:`EnergyReceipt`, or ``None`` when the captured
    output carries no ``ConsumedEnergyRaw`` column at all — in which case
    nothing is written.

    A ``ConsumedEnergyRaw`` of **0 is not a measurement** unless a counter is
    known to exist. SLURM renders an *unpopulated* ``energy`` TRES as the
    literal ``0``, so the missing-column guard above never fires; on a cloud VM
    — where ``AcctGatherEnergyType`` defaults to ``(null)`` and neither IPMI nor
    RAPL is exposed to the guest — every job yields ``0``. Labelling that
    ``confidence: measured`` / ``direct_counter`` asserts the strongest receipt
    class for a number no counter produced (B1). Pass
    *energy_counter_available* ``True`` (from a plugin probe) to accept a
    genuine near-zero reading; otherwise a ``0`` records an honest
    ``unavailable`` receipt instead.
    """
    consumed = parse_sacct_energy(sacct_output)
    if consumed is None:
        return None

    elapsed_s = _parse_elapsed_seconds(sacct_output)
    if consumed == 0.0 and energy_counter_available is not True:
        # counters_available is left EMPTY on purpose: it must report what a
        # probe found, never an echo of the configured plugin name.
        receipt = unavailable_receipt(
            action_ref=ActionRef(kind=ActionKind.JOB_STEP, id=job_id),
            run_id=run_id,
            capsule_id=f"capsule:{capsule_dir.name}",
            node_id=node_id,
            counters_available=(),
            wall_clock_s=elapsed_s,
        )
        _append_receipt(capsule_dir, receipt)
        return receipt

    receipt = sacct_job_receipt(
        job_id=job_id,
        run_id=run_id,
        capsule_id=f"capsule:{capsule_dir.name}",
        node_id=node_id,
        consumed_joules=consumed,
        elapsed_s=elapsed_s,
    )

    _append_receipt(capsule_dir, receipt)
    return receipt


__all__ = ["SACCT_ENERGY_FORMAT", "capture_slurm_energy"]
