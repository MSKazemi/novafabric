"""The verdict of ``nova energy verify``, as the command and the console read it."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Final, Literal

from pydantic import BaseModel, ConfigDict

from novafabric.energy._attribution import load_receipts_strict
from novafabric.energy._conservation import ConservationStatus, compute_conservation
from novafabric.energy._seal import receipt_integrity_errors

EXIT_OK: Final = 0
EXIT_INTEGRITY: Final = 3
EXIT_DIVERGED: Final = 4


class ReceiptFailure(BaseModel):
    model_config = ConfigDict(extra="forbid")

    receipt_id: str
    errors: list[str]


class EnergyVerification(BaseModel):
    """``no_receipts`` is not a pass: there was nothing to check."""

    model_config = ConfigDict(extra="forbid")

    verdict: Literal["passed", "failed", "diverged", "no_receipts"]
    exit_code: int
    reason: Literal["seal_not_verified", "receipt_unreadable", "receipt_integrity"] | None = None
    #: The line that is not a receipt, when one is why nothing was checked.
    unreadable_line: int | None = None
    receipts_total: int = 0
    receipts_checked: int = 0
    receipts_failed: int = 0
    conservation: ConservationStatus | None = None
    failures: list[ReceiptFailure] = []


def unreadable_receipts(line: int | None) -> EnergyVerification:
    """The verdict on a receipts file that cannot be read whole."""
    return EnergyVerification(
        verdict="failed",
        exit_code=EXIT_INTEGRITY,
        reason="receipt_unreadable",
        unreadable_line=line,
    )


def verify_receipts(
    capsule_dir: Path, *, seal_sound: bool, check: Callable[[], None] = lambda: None
) -> EnergyVerification:
    """Check every receipt of *capsule_dir*.

    *seal_sound* is False when the capsule's seal does not verify or could not be
    checked: the receipts are then not checked. *check* is called for each receipt.

    Raises:
        ReceiptLineError: a line is not a receipt (:func:`unreadable_receipts`).
        CapsuleEntryError: the file is a link, not a regular file, or not text.
    """
    receipts = load_receipts_strict(capsule_dir, check=check)
    total = len(receipts)
    if not seal_sound:
        return EnergyVerification(
            verdict="failed",
            exit_code=EXIT_INTEGRITY,
            reason="seal_not_verified",
            receipts_total=total,
        )
    if not receipts:
        return EnergyVerification(verdict="no_receipts", exit_code=EXIT_OK)

    failures: list[ReceiptFailure] = []
    for receipt in receipts:
        check()
        if errors := receipt_integrity_errors(receipt):
            failures.append(
                ReceiptFailure(
                    receipt_id=receipt.receipt_id,
                    errors=errors,
                )
            )
    if failures:
        return EnergyVerification(
            verdict="failed",
            exit_code=EXIT_INTEGRITY,
            reason="receipt_integrity",
            receipts_total=total,
            receipts_checked=total,
            receipts_failed=len(failures),
            failures=failures,
        )
    status = compute_conservation(receipts, run_id=receipts[0].run_id).status
    diverged = status == "diverged"
    return EnergyVerification(
        verdict="diverged" if diverged else "passed",
        exit_code=EXIT_DIVERGED if diverged else EXIT_OK,
        receipts_total=total,
        receipts_checked=total,
        conservation=status,
    )
