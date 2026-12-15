"""Re-performance attestation (ADR-0087(c), gap-008).

A DSSE-signed statement of the mode, verdict V and result digest D of a replay
of run X at time T (the digest covers the replay's own result facets and, for a ``mocked``
replay, the fidelity comparison it made; no other mode compares outputs) — the FAccT
"re-performance of a computation" evidence, and the substrate for the gap-010 incident track.

The mode and verdict are recorded separately so verifiers can weight them
differently. A verdict says outputs matched only when a comparison was made: a replay
that compared nothing is ``not-compared`` (``exact``, the verdict this module once gave
an eligibility check, is no longer produced; records that carry it stay readable).
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from novafabric._capsule_fs import read_capsule_file
from novafabric.evidence.intoto import (
    CapsuleManifestMissingError,
    dsse_sign,
    make_intoto_statement,
)
from novafabric.replay._result import ReplayResult

REPERFORMANCE_PREDICATE_TYPE = "https://novafabric.io/reperformance/v0"

#: ``exact`` and ``semantic-match`` say an output comparison with the recorded run was made and
#: agreed; ``mismatch`` says it was made and disagreed (or the replay itself failed);
#: ``not-compared`` says the replay ran its checks but compared no output with the recording.
#: A verifier that does not know the last value must read it as "no comparison", not as a match.
MatchVerdict = Literal["exact", "semantic-match", "mismatch", "not-compared"]

#: Modes whose success reports the recording's own eligibility or contents, executing
#: and comparing nothing; and ``intervention``, which changes the replayed inputs by design.
_NOT_COMPARED_NOTE = (
    "replay mode '{mode}' compared no output with the recorded run; this attestation records "
    "that the replay completed, not that its result matched"
)


class NotAttestableError(ValueError):
    """The replay result cannot honestly back a signed verdict; nothing is signed."""


class ReperformanceAttestation(BaseModel):
    """Signed claim of a completed replay and its outcome (ADR-0087(c))."""

    schema_version: str = "0.1.0"
    run_id: str
    capsule_hash: str
    replayed_at: str
    replay_mode: str
    outcome_digest: str
    match: MatchVerdict
    replayer: dict[str, str] = Field(
        default_factory=lambda: {"name": "novafabric", "version": "unknown"}
    )
    notes: str | None = None
    #: The comparison a ``semantic-match`` rests on (a ``mocked`` replay's fidelity checks),
    #: so a verifier can read the evidence next to the verdict. Optional: records signed
    #: before it existed carry none, and a consumer must then not read a match from them.
    fidelity: dict[str, Any] | None = None


def outcome_digest_of(result: ReplayResult) -> str:
    """Stable digest over the replay's outcome facets (slice-1 definition).

    Deliberately excludes wall-clock fields (start/end/duration) so the same
    outcome always digests identically.
    """
    facets: dict[str, Any] = {
        "replay_of_run_id": result.replay_of_run_id,
        "mode": result.mode,
        "status": result.status,
        "exit_code": result.exit_code,
        "model_calls_mocked": result.model_calls_mocked,
        "tool_calls_mocked": result.tool_calls_mocked,
    }
    comparison = _fidelity_facet(result)
    if comparison is not None:
        facets["fidelity"] = comparison
    canonical = json.dumps(facets, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def _fidelity_facet(result: ReplayResult) -> dict[str, Any] | None:
    """The comparison a verdict rests on, so the digest binds it (``None`` when none ran).

    Only a result that carries a ``fidelity`` block adds this facet, so the digest of every
    other result is what it always was.
    """
    fidelity = result.fidelity
    if not isinstance(fidelity, dict):
        return None
    checks = fidelity.get("checks")
    return {
        "verdict": fidelity.get("verdict"),
        "checks": sorted(
            (
                [c.get("name"), c.get("equal"), c.get("recorded"), c.get("replayed")]
                for c in (checks if isinstance(checks, list) else [])
                if isinstance(c, dict)
            ),
            key=lambda row: str(row[0]),
        ),
    }


def verdict_for(result: ReplayResult) -> MatchVerdict:
    """The verdict a replay's own evidence supports, recorded alongside the mode.

    A verdict that says outputs matched needs a comparison of outputs. Only a
    ``mocked`` replay makes one (its ``fidelity`` block, ADR-0321, compares the
    replayed process with the recorded run), so:

    - a replay that did not succeed is ``mismatch`` (unchanged);
    - ``mocked`` with a ``faithful`` fidelity verdict is ``semantic-match``, and with a
      ``diverged`` one ``mismatch``;
    - every other success (``exact`` and ``forensic`` and ``semantic`` check the recording
      and execute nothing; ``intervention`` changes the inputs; ``mocked`` with no
      completed comparison) is ``not-compared``.
    """
    if result.status != "success":
        return "mismatch"
    if result.mode == "mocked":
        fidelity = result.fidelity if isinstance(result.fidelity, dict) else {}
        verdict = fidelity.get("verdict")
        if verdict == "faithful":
            return "semantic-match"
        if verdict == "diverged":
            return "mismatch"
    return "not-compared"


def build_reperformance_attestation(
    capsule_dir: Path,
    result: ReplayResult,
    replayer_version: str = "unknown",
    notes: str | None = None,
) -> ReperformanceAttestation:
    """Build the attestation from a completed :class:`ReplayResult`.

    Raises:
        NotAttestableError: for an ``exact``-mode result whose ``exact_eligible`` is
            not ``True``; and for a replay refused because the capsule's seal does not
            verify (ADR-0332). Exact mode re-executes nothing; it only checks the run's
            preconditions, so an ineligible (or unassessed) result must not become a
            signed ``match: exact`` (ADR-0269 option B: refuse to attest what was
            not performed).
        CapsuleManifestMissingError: ``capsule.yaml`` is absent or empty.
    """
    if (result.capsule_seal or {}).get("state") == "invalid":
        raise NotAttestableError(
            f"replay of {result.replay_of_run_id} was refused: the capsule's seal does "
            f"not verify (reason: {(result.capsule_seal or {}).get('reason')})"
        )
    if result.mode == "exact" and result.exact_eligible is not True:
        reasons = "; ".join(result.exact_reasons or []) or "eligibility was not established"
        raise NotAttestableError(
            f"exact-mode replay of {result.replay_of_run_id} is not eligible for an "
            f"exact verdict: {reasons}"
        )
    try:
        manifest = read_capsule_file(capsule_dir, "capsule.yaml", operation="reperformance")
    except FileNotFoundError:
        manifest = b""
    if not manifest:
        raise CapsuleManifestMissingError
    capsule_hash = hashlib.sha256(manifest).hexdigest()
    match = verdict_for(result)
    if notes is None and match == "not-compared":
        notes = _NOT_COMPARED_NOTE.format(mode=result.mode)
    return ReperformanceAttestation(
        run_id=result.replay_of_run_id,
        capsule_hash=capsule_hash,
        replayed_at=datetime.now(timezone.utc).isoformat(),
        replay_mode=result.mode,
        outcome_digest=outcome_digest_of(result),
        match=match,
        replayer={"name": "novafabric", "version": replayer_version},
        notes=notes,
        fidelity=_fidelity_facet(result),
    )


def sign_reperformance(
    attestation: ReperformanceAttestation, signer: Any
) -> dict[str, Any]:
    """Wrap the attestation in an in-toto statement and DSSE-sign it."""
    statement = make_intoto_statement(
        predicate_type=REPERFORMANCE_PREDICATE_TYPE,
        subject_name=f"run-capsule/{attestation.run_id}",
        subject_sha256=attestation.capsule_hash,
        predicate=attestation.model_dump(),
    )
    envelope: dict[str, Any] = dsse_sign(statement, signer)
    return envelope
