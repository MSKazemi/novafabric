"""Policy input for the replay-attestation release gate (ADR-0094 B amendment).

``policies/novafabric/defaults/replay_attestation.rego`` decides from fields in
``input.resource``. A rego rule cannot check a signature or recompute a digest, so
whatever sets those fields decides what the gate means. This module is that boundary:
it verifies offline, from material the caller hands in, and writes the *result* of
each check, never a caller's claim that the check passed.

- **Certificate.** The DSSE envelope must verify under one of the trusted public keys,
  carry the replay-attestation predicate, parse as a certificate, and name in its
  subject the ``capsule_hash`` it records. Otherwise ``signature_verified`` is false.
- **Comparison.** ``BIT_EXACT`` needs the comparison the signer would have needed:
  re-derived here from the original and replay capsules
  (:func:`~novafabric.evidence.replay_attestation.check_claim_is_backed`). A legacy
  certificate with no comparison, or one the capsules do not reproduce, gets
  ``comparison_verified: false`` and a recorded problem; it still verifies.
- **Exception.** An approval exception is its own DSSE statement
  (:func:`sign_replay_gate_exception`), signed by an approver key, bound to the
  SHA-256 of the certificate's payload. ``maker`` and ``checker`` are fingerprints of
  the keys that verified the certificate and the exception, so they are derived, and
  equal keys are the same person for this purpose.

Status: library-only. No CLI command or server route calls :func:`build_replay_gate_input`
today, so the gate is not an automatic check on any flow; the enforcement that runs today is the
signer, the verdict classifier and the safety-case compiler and verifier (planned: a caller).

Nothing here uses the network or the clock.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from novafabric.evidence.intoto import dsse_verify, make_intoto_statement
from novafabric.evidence.measured_outcome import UnsupportedEquivalenceError
from novafabric.evidence.replay_attestation import (
    REPLAY_ATTESTATION_PREDICATE_TYPE,
    ReplayAttestation,
    check_claim_is_backed,
)
from novafabric.evidence.signing import verify_with_pem
from novafabric.policy import PolicyInput, PolicyResource, PolicySubject

REPLAY_GATE_EXCEPTION_PREDICATE_TYPE = "https://novafabric.io/replay-gate-exception/v0"
REPLAY_GATE_ACTION = "replay_attestation"


def key_fingerprint(public_pem: bytes) -> str:
    """Stable identity of a public key: SHA-256 of its PEM text, whitespace-trimmed."""
    return hashlib.sha256(public_pem.strip()).hexdigest()


def _verify(
    envelope: Any, public_keys: Sequence[bytes]
) -> tuple[dict[str, Any] | None, str | None]:
    """The statement and the verifying key's fingerprint, else ``(None, None)``."""
    if not isinstance(envelope, dict):
        return None, None
    for key in public_keys:
        try:
            statement = dsse_verify(
                envelope, lambda pae, sig, key=key: verify_with_pem(key, pae, sig)
            )
        except (ValueError, TypeError, KeyError, IndexError, binascii.Error):
            continue
        if isinstance(statement, dict):
            return statement, key_fingerprint(key)
    return None, None


def _payload_sha256(envelope: dict[str, Any]) -> str | None:
    try:
        return hashlib.sha256(base64.b64decode(envelope["payload"])).hexdigest()
    except (KeyError, TypeError, ValueError, binascii.Error):
        return None


def sign_replay_gate_exception(
    certificate_envelope: dict[str, Any], signer: Any, *, reason: str
) -> dict[str, Any]:
    """An approver's DSSE-signed exception for one certificate.

    The statement's predicate carries the SHA-256 of the certificate's payload, so it
    cannot be moved to another certificate. It states no equivalence: the gate reports
    an exception as such.
    """
    from novafabric.evidence.intoto import dsse_sign

    digest = _payload_sha256(certificate_envelope)
    if digest is None:
        raise ValueError("certificate_envelope has no decodable payload")
    statement = make_intoto_statement(
        predicate_type=REPLAY_GATE_EXCEPTION_PREDICATE_TYPE,
        subject_name="replay-attestation",
        subject_sha256=digest,
        predicate={"certificate_sha256": digest, "reason": reason},
    )
    envelope: dict[str, Any] = dsse_sign(statement, signer)
    return envelope


def _certificate_evidence(
    envelope: dict[str, Any],
    public_keys: Sequence[bytes],
    original_capsule: Path | None,
    replay_capsule: Path | None,
) -> tuple[dict[str, Any] | None, dict[str, Any]]:
    """``(predicate or None, evidence block)`` for the certificate envelope."""
    evidence: dict[str, Any] = {
        "signature_verified": False,
        "comparison_verified": False,
        "comparison_problems": [],
        "certificate_sha256": _payload_sha256(envelope),
        "certificate_key": None,
    }
    statement, fingerprint = _verify(envelope, public_keys)
    if statement is None:
        evidence["comparison_problems"].append("the certificate signature does not verify")
        return None, evidence
    predicate = statement.get("predicate")
    if statement.get("predicateType") != REPLAY_ATTESTATION_PREDICATE_TYPE or not isinstance(
        predicate, dict
    ):
        evidence["comparison_problems"].append("the signed statement is not a replay attestation")
        return None, evidence
    try:
        certificate = ReplayAttestation(**predicate)
    except (ValueError, TypeError) as exc:
        evidence["comparison_problems"].append(f"the certificate does not parse: {exc}")
        return None, evidence
    subjects = statement.get("subject")
    bound = {
        s.get("digest", {}).get("sha256")
        for s in (subjects if isinstance(subjects, list) else [])
        if isinstance(s, dict)
    }
    if certificate.capsule_hash.removeprefix("sha256:") not in bound:
        evidence["comparison_problems"].append(
            "the statement's subject is not the capsule_hash the certificate records"
        )
        return None, evidence
    evidence["signature_verified"] = True
    evidence["certificate_key"] = fingerprint
    try:
        check_claim_is_backed(
            certificate, original_capsule=original_capsule, replay_capsule=replay_capsule
        )
    except UnsupportedEquivalenceError as exc:
        evidence["comparison_problems"].append(str(exc))
    else:
        # check_claim_is_backed passes NON_DETERMINISTIC (it claims nothing); only a class
        # that claims equivalence has a comparison to verify.
        evidence["comparison_verified"] = certificate.determinism_class != "NON_DETERMINISTIC"
    return predicate, evidence


def _exception_evidence(
    exception_envelope: dict[str, Any] | None,
    approver_keys: Sequence[bytes],
    certificate_sha256: str | None,
    maker: str | None,
) -> dict[str, Any] | None:
    if exception_envelope is None:
        return None
    result: dict[str, Any] = {
        "verified": False,
        "maker": maker,
        "checker": None,
        "certificate_sha256": certificate_sha256,
        "problems": [],
    }
    statement, checker = _verify(exception_envelope, approver_keys)
    if statement is None:
        result["problems"].append("the exception signature does not verify")
        return result
    predicate = statement.get("predicate")
    if statement.get("predicateType") != REPLAY_GATE_EXCEPTION_PREDICATE_TYPE or not isinstance(
        predicate, dict
    ):
        result["problems"].append("the signed statement is not a replay-gate exception")
        return result
    if certificate_sha256 is None or predicate.get("certificate_sha256") != certificate_sha256:
        result["problems"].append("the exception is for another certificate")
        return result
    result["checker"] = checker
    reason = predicate.get("reason")
    result["reason"] = reason if isinstance(reason, str) else None
    result["verified"] = True
    return result


def build_replay_gate_input(
    certificate_envelope: dict[str, Any],
    *,
    certificate_public_keys: Sequence[bytes],
    user: str,
    roles: Sequence[str] = (),
    original_capsule: Path | None = None,
    replay_capsule: Path | None = None,
    exception_envelope: dict[str, Any] | None = None,
    approver_public_keys: Sequence[bytes] = (),
) -> PolicyInput:
    """The policy input for ``replay_attestation``: verified facts, not asserted ones.

    A certificate that does not verify yields an input with no ``replay_attestation``,
    so the gate denies it. The evidence block always records what was checked and why
    a check failed.

    Whoever supplies ``certificate_public_keys`` and ``approver_public_keys`` supplies the
    trust: a key in the list is trusted for that role. The exception check requires two
    different keys, so one person holding two keys can still approve their own exception.
    """
    predicate, evidence = _certificate_evidence(
        certificate_envelope, certificate_public_keys, original_capsule, replay_capsule
    )
    exception = _exception_evidence(
        exception_envelope,
        approver_public_keys,
        evidence["certificate_sha256"],
        evidence["certificate_key"],
    )
    run_id = predicate.get("run_id") if isinstance(predicate, dict) else None
    return PolicyInput(
        action=REPLAY_GATE_ACTION,
        subject=PolicySubject(user=user, roles=list(roles)),
        resource=PolicyResource(
            kind="replay",
            ref=run_id if isinstance(run_id, str) else "unverified",
            replay_attestation=predicate,
            replay_evidence=evidence,
            replay_exception=exception,
        ),
    )


def policy_input_json(policy_input: PolicyInput) -> str:
    """The input as the engine sends it (for ``opa eval`` and for tests)."""
    return json.dumps(policy_input.model_dump(mode="json"), sort_keys=True)
