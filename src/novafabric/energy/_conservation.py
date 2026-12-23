"""Energy conservation / completeness check (ADR-0093 §A4).

Reconciles the sum of *measured* attributed joules against an independently
measured node total (e.g. Slurm ``sacct`` energy, or an integrated RAPL/IPMI
total). Divergence beyond a threshold is flagged ``diverged``; when no
independent total exists the status is the honest ``unmeasurable`` — never a
silently reconciled number.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from novafabric.energy._receipt import (
    Confidence,
    EnergyReceipt,
    without_enclosing_totals,
)
from novafabric.evidence.intoto import dsse_sign, make_intoto_statement

CONSERVATION_PREDICATE_TYPE = "https://novafabric.io/energy-conservation/v0"

ConservationStatus = Literal["balanced", "diverged", "unmeasurable"]

#: confidences that contribute a real measured figure to the attributed sum
_MEASURED_CONFIDENCES = {Confidence.MEASURED, Confidence.APPORTIONED}


class EnergyConservationAssertion(BaseModel):
    """Signed statement that attributed energy reconciles with the node total."""

    model_config = ConfigDict(extra="forbid")

    schema_version: str = "0.1.0"
    run_id: str
    generated_at: str
    node_measured_joules: float | None
    attributed_joules_sum: float
    idle_baseline_j: float
    unattributed_joules: float | None
    divergence_pct: float | None
    threshold_pct: float
    status: ConservationStatus
    receipts_total: int
    receipts_measured: int
    receipts_declared: int
    receipts_unavailable: int


class ConservationInputError(ValueError):
    """A threshold or idle baseline that cannot take part in the comparison."""


def _is_joules(value: float | None) -> bool:
    """True for a figure that is a measurement: finite and not negative."""
    return value is not None and math.isfinite(value) and value >= 0


def compute_conservation(
    receipts: Iterable[EnergyReceipt],
    *,
    run_id: str,
    node_measured_joules: float | None = None,
    idle_baseline_j: float = 0.0,
    threshold_pct: float = 15.0,
    generated_at: str | None = None,
) -> EnergyConservationAssertion:
    """Compare the measured attributed joules with an independent node total.

    The status is ``unmeasurable`` — never ``balanced`` — when there is nothing
    honest to divide by or to sum: no node total, a node total that is not a
    positive finite number (0 J is no measurement of a running node, and a
    percentage of 0 is undefined), or a measured receipt whose joules are not
    finite and non-negative. Such a receipt is left out of
    ``attributed_joules_sum``; ``nova energy verify`` rejects it separately.

    Raises:
        ConservationInputError: when ``threshold_pct`` or ``idle_baseline_j`` is
            not a finite, non-negative number (a NaN threshold made every
            comparison read ``balanced``).
    """
    if not _is_joules(threshold_pct):
        raise ConservationInputError(
            f"threshold_pct must be a finite, non-negative percentage, got {threshold_pct!r}"
        )
    if not _is_joules(idle_baseline_j):
        raise ConservationInputError(
            f"idle_baseline_j must be finite, non-negative joules, got {idle_baseline_j!r}"
        )
    receipts = list(receipts)
    measured = [r for r in receipts if r.confidence in _MEASURED_CONFIDENCES]
    figures = [r.measured_joules for r in measured if r.measured_joules is not None]
    # A job total beside its own actions is not a further share of the energy.
    attributed = sum(
        r.measured_joules
        for r in without_enclosing_totals(measured)
        if r.measured_joules is not None and _is_joules(r.measured_joules)
    )
    any_invalid_figure = any(not _is_joules(j) for j in figures)
    n_measured = len(measured)
    n_declared = sum(1 for r in receipts if r.confidence is Confidence.DECLARED)
    n_unavailable = sum(1 for r in receipts if r.confidence is Confidence.UNKNOWN)

    status: ConservationStatus = "unmeasurable"
    divergence: float | None = None
    unattributed: float | None = None
    if (
        node_measured_joules is not None
        and _is_joules(node_measured_joules)
        and node_measured_joules > 0
        and not any_invalid_figure
    ):
        unattributed = node_measured_joules - (attributed + idle_baseline_j)
        divergence = abs(unattributed) / node_measured_joules * 100.0
        status = "diverged" if divergence > threshold_pct else "balanced"

    return EnergyConservationAssertion(
        run_id=run_id,
        generated_at=generated_at or datetime.now(timezone.utc).isoformat(),
        node_measured_joules=node_measured_joules,
        attributed_joules_sum=attributed,
        idle_baseline_j=idle_baseline_j,
        unattributed_joules=unattributed,
        divergence_pct=divergence,
        threshold_pct=threshold_pct,
        status=status,
        receipts_total=len(receipts),
        receipts_measured=n_measured,
        receipts_declared=n_declared,
        receipts_unavailable=n_unavailable,
    )


def attest_conservation(
    assertion: EnergyConservationAssertion, signer: Any
) -> dict[str, Any]:
    """DSSE-sign a conservation assertion (in-toto, subject = run id digest)."""
    import hashlib

    digest = hashlib.sha256(assertion.run_id.encode()).hexdigest()
    statement = make_intoto_statement(
        predicate_type=CONSERVATION_PREDICATE_TYPE,
        subject_name=f"run-capsule/{assertion.run_id}",
        subject_sha256=digest,
        predicate=assertion.model_dump(),
    )
    envelope: dict[str, Any] = dsse_sign(statement, signer)
    return envelope


__all__ = [
    "CONSERVATION_PREDICATE_TYPE",
    "ConservationInputError",
    "ConservationStatus",
    "EnergyConservationAssertion",
    "attest_conservation",
    "compute_conservation",
]
