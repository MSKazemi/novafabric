"""Re-performance attestation (ADR-0087(c), gap-008).

A DSSE-signed statement of the mode, verdict V and result digest D of a replay
of run X at time T (the digest covers the replay's own result facets and, for a ``mocked``
replay, the fidelity comparison it made; no other mode compares outputs) — the FAccT
"re-performance of a computation" evidence, and the substrate for the gap-010 incident track.

The mode and verdict are recorded separately so verifiers can weight them
differently. A verdict says outputs matched only when a comparison was made: a replay
that compared nothing is ``not-compared``. ``exact`` is not produced here; records that
carry it stay readable and verifiable, and ``sign_reperformance`` signs a ``match`` of
``exact`` or ``semantic-match`` only for a record that carries its comparison
(:func:`novafabric.evidence.comparison_support.comparison_backs_match`).
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, Field

from novafabric._capsule_fs import read_capsule_file
from novafabric.evidence.comparison_support import (
    MAX_CHECKS,
    MAX_VALUE_CHARS,
    binding_problems,
    comparison_backs_match,
    derive_binding,
)
from novafabric.evidence.intoto import (
    CapsuleManifestMissingError,
    dsse_sign,
    make_intoto_statement,
)
from novafabric.replay._contract import COVERAGE_NONE, COVERAGE_PARTIAL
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
    "{ended}, not that its result matched"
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


def _bounded(value: Any) -> Any:
    """*value*, or its digest and size when its JSON text is longer than the record keeps."""
    text = json.dumps(value, sort_keys=True, default=str)
    if len(text) <= MAX_VALUE_CHARS:
        return value
    return {"sha256": hashlib.sha256(text.encode()).hexdigest(), "chars": len(text)}


def _fidelity_too_large(result: ReplayResult) -> bool:
    fidelity = result.fidelity
    checks = fidelity.get("checks") if isinstance(fidelity, dict) else None
    return isinstance(checks, list) and len(checks) > MAX_CHECKS


def _fidelity_facet(result: ReplayResult) -> dict[str, Any] | None:
    """The comparison a verdict rests on, so the digest binds it (``None`` when none ran).

    Only a result that carries a ``fidelity`` block adds this facet, so the digest of every
    other result is what it always was. The facet is bounded: a value longer than
    ``MAX_VALUE_CHARS`` is kept as its digest, and a block with more than ``MAX_CHECKS``
    checks is not recorded (the verdict is then ``not-compared``).
    """
    fidelity = result.fidelity
    if not isinstance(fidelity, dict):
        return None
    checks = fidelity.get("checks")
    rows = [c for c in (checks if isinstance(checks, list) else []) if isinstance(c, dict)]
    if len(rows) > MAX_CHECKS:
        return None
    return {
        "verdict": fidelity.get("verdict"),
        "checks": sorted(
            (
                [c.get("name"), c.get("equal"), _bounded(c.get("recorded")),
                 _bounded(c.get("replayed"))]
                for c in rows
            ),
            key=lambda row: str(row[0]),
        ),
    }


def _bound_fidelity(
    result: ReplayResult, binding: dict[str, Any] | None
) -> dict[str, Any] | None:
    """The fidelity facet with its binding to the two capsules (``None`` without a facet)."""
    facet = _fidelity_facet(result)
    if facet is None or binding is None:
        return facet
    return {**facet, "binding": binding}


def _coverage_incomplete(result: ReplayResult) -> bool:
    """Did the replay say that it may have missed a live call? A result written before that
    decided the fidelity verdict can still say ``faithful``."""
    coverage = (result.replay_contract or {}).get("network_observation_coverage")
    return coverage in (COVERAGE_PARTIAL, COVERAGE_NONE)


def verdict_for(result: ReplayResult, *, binding: dict[str, Any] | None = None) -> MatchVerdict:
    """The verdict a replay's own evidence supports, recorded alongside the mode.

    A verdict that says outputs matched needs a comparison of outputs. Only a
    ``mocked`` replay makes one (its ``fidelity`` block, ADR-0321, compares the
    replayed process with the recorded run), so:

    - a replay that did not succeed is ``mismatch``, except a ``semantic`` ``failure``: that
      mode executes nothing, and fails only when a limit cut its comparison, so it found no
      difference;
    - ``mocked`` with a ``faithful`` fidelity verdict whose required checks all compared and
      agreed, and whose comparison is bound (*binding*, from :func:`derive_binding`) to the
      original and replay capsules, is ``semantic-match``, unless the result says its network
      observation coverage is not complete; with a ``diverged`` verdict it is
      ``mismatch``;
    - every other success (``exact`` and ``forensic`` and ``semantic`` check the recording
      and execute nothing; ``intervention`` changes the inputs; ``mocked`` with no
      completed or no bound comparison) is ``not-compared``.
    """
    cut_comparison = result.mode == "semantic" and result.status == "failure"
    if result.status != "success" and not cut_comparison:
        return "mismatch"
    if result.mode == "mocked":
        fidelity = _bound_fidelity(result, binding)
        record = {
            "match": "semantic-match",
            "replay_mode": "mocked",
            "fidelity": fidelity,
            "run_id": binding.get("original_run_id") if binding else None,
            "capsule_hash": binding.get("original_capsule_sha256") if binding else None,
        }
        if comparison_backs_match(record) and not _coverage_incomplete(result):
            return "semantic-match"
        if fidelity is not None and fidelity.get("verdict") == "diverged":
            return "mismatch"
    return "not-compared"


def _binding_for(
    capsule_dir: Path, result: ReplayResult, replay_capsule: Path | None
) -> tuple[dict[str, Any] | None, str | None]:
    facet = _fidelity_facet(result)
    if result.mode != "mocked" or facet is None:
        return None, None
    if replay_capsule is None:
        return None, "no replay capsule was given"
    return derive_binding(capsule_dir, replay_capsule, facet)


def build_reperformance_attestation(
    capsule_dir: Path,
    result: ReplayResult,
    replayer_version: str = "unknown",
    notes: str | None = None,
    *,
    replay_capsule: Path | None = None,
) -> ReperformanceAttestation:
    """Build the attestation from a completed :class:`ReplayResult`.

    *replay_capsule* is the capsule a ``mocked`` replay wrote (``<replays dir>/<replay_id>``,
    ADR-0321). It is what the comparison is bound to: without it, or when it is not a
    mocked replay of this run or its files changed, a ``mocked`` replay's verdict is
    ``not-compared`` and the notes say why.

    Raises:
        NotAttestableError: for an ``exact``-mode result whose ``exact_eligible`` is
            not ``True``; and for a replay of a capsule whose seal does not verify
            (ADR-0332). Exact mode re-executes nothing; it only checks the run's
            preconditions, so an ineligible (or unassessed) result must not become a
            signed ``match: exact`` (ADR-0269 option B: refuse to attest what was
            not performed).
        CapsuleManifestMissingError: ``capsule.yaml`` is absent or empty.
    """
    if (result.capsule_seal or {}).get("state") == "invalid":
        raise NotAttestableError(
            f"replay of {result.replay_of_run_id} is not attested: the capsule's seal does "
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
    binding, unbound = _binding_for(capsule_dir, result, replay_capsule)
    match = verdict_for(result, binding=binding)
    if notes is None and match == "not-compared":
        notes = _NOT_COMPARED_NOTE.format(
            mode=result.mode,
            ended="that the replay completed" if result.status == "success"
            else f"a replay that ended with status '{result.status}'",
        )
        if _fidelity_too_large(result):
            notes += (
                f"; the fidelity comparison was dropped because it lists more than "
                f"{MAX_CHECKS} checks"
            )
        if result.mode == "semantic" and result.status != "success":
            notes += "; a limit cut the similarity comparison, so there is no similarity score"
        if _coverage_incomplete(result):
            notes += "; the replay's network observation coverage is not complete"
        if unbound:
            notes += f"; the comparison is not bound to a replay capsule: {unbound}"
    return ReperformanceAttestation(
        run_id=result.replay_of_run_id,
        capsule_hash=capsule_hash,
        replayed_at=datetime.now(timezone.utc).isoformat(),
        replay_mode=result.mode,
        outcome_digest=outcome_digest_of(result),
        match=match,
        replayer={"name": "novafabric", "version": replayer_version},
        notes=notes,
        fidelity=_bound_fidelity(result, binding),
    )


def sign_reperformance(
    attestation: ReperformanceAttestation,
    signer: Any,
    *,
    replay_capsule: Path | None = None,
    original_capsule: Path | None = None,
) -> dict[str, Any]:
    """Wrap the attestation in an in-toto statement and DSSE-sign it.

    Raises:
        NotAttestableError: the ``match`` is ``exact`` or ``semantic-match`` and the record
            does not carry the comparison it rests on, or (``semantic-match``) the
            comparison's binding does not match *replay_capsule*; nothing is signed.
    """
    if attestation.match in ("exact", "semantic-match"):
        record = attestation.model_dump()
        if not comparison_backs_match(record):
            raise NotAttestableError(
                f"match {attestation.match!r} needs the comparison it rests on, and this "
                f"record (mode {attestation.replay_mode!r}) carries none that shows the "
                "outputs agreed for this run"
            )
        problems = binding_problems(record, replay_capsule, original_capsule)
        if problems:
            raise NotAttestableError(
                f"the comparison is not bound to the replay capsule: {'; '.join(problems)}"
            )
    statement = make_intoto_statement(
        predicate_type=REPERFORMANCE_PREDICATE_TYPE,
        subject_name=f"run-capsule/{attestation.run_id}",
        subject_sha256=attestation.capsule_hash,
        predicate=attestation.model_dump(),
    )
    envelope: dict[str, Any] = dsse_sign(statement, signer)
    return envelope
