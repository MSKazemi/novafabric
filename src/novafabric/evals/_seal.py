"""The seal of a capsule an eval suite reads: one that does not verify is never a pass.

``nova eval run`` and ``POST /api/eval/run`` share this rule. A suite computes its
metrics from the capsule's files; a present seal that does not verify says those
files are not the ones that were signed. An unsealed capsule is evaluated as before.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel

from novafabric.evals.result import EvalResult
from novafabric.trust.novaseal.capsule_verify import capsule_seal_verdict


class SealFinding(BaseModel):
    check: str = "capsule_seal"
    #: A ``SEAL_REASONS`` code of the seal verdict.
    reason: str
    message: str


def broken_seal_finding(capsule_dir: Path) -> SealFinding | None:
    """The finding for a seal that does not verify, else ``None``. Never raises."""
    verdict = capsule_seal_verdict(capsule_dir)
    if verdict.coverage != "invalid":
        return None
    return SealFinding(
        reason=verdict.reason,
        message=(
            f"The capsule's seal does not verify (reason: {verdict.reason}), so this run "
            "is not a pass. Run `nova verify` on the capsule to see the failed checks."
        ),
    )


def not_passed(result: EvalResult, finding: SealFinding) -> EvalResult:
    """*result* as a FAIL that says why in ``notes``; the metrics are left as computed."""
    notes = f"{result.notes}\n{finding.message}" if result.notes else finding.message
    return result.model_copy(update={"passed": False, "notes": notes})
