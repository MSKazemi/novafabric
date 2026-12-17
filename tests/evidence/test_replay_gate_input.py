"""The replay-attestation release gate decides from verified facts, never from a class string.

``evidence/replay_gate.py`` builds the policy input: it verifies the certificate signature,
re-derives the comparison from the capsules and verifies any approval exception, and writes
the results. These tests pin the boundary (``build_replay_gate_input``) and, when the
``opa`` binary is present, the whole gate through ``OpaEngine``.
"""

from __future__ import annotations

import base64
import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from _measured_pair import ORIGINAL_RUN_ID, capsule_hash, capsule_pair

from novafabric.evidence.intoto import dsse_sign, make_intoto_statement
from novafabric.evidence.measured_outcome import measure_comparison
from novafabric.evidence.replay_attestation import (
    REPLAY_ATTESTATION_PREDICATE_TYPE,
    PinnedBlock,
    PinnedEnv,
    PinnedModel,
    ReplayAttestation,
    attest_replay,
)
from novafabric.evidence.replay_gate import (
    build_replay_gate_input,
    key_fingerprint,
    sign_replay_gate_exception,
)
from novafabric.evidence.signing import LocalSigner, generate_keypair
from novafabric.policy import OpaEngine, PolicyInput

_LEGACY = Path(__file__).resolve().parents[1] / "fixtures" / "replay-attestation"
_OPA = shutil.which("opa")


def _pinned() -> PinnedBlock:
    return PinnedBlock(
        model=PinnedModel(
            request_model="m",
            response_model="m",
            model_digest="sha256:" + "2c" * 32,
            seed=42,
            temperature=0.0,
            top_p=1.0,
        ),
        env=PinnedEnv(lock_mode="deterministic"),
    )


class _Keys:
    def __init__(self, root: Path, name: str) -> None:
        private, public = generate_keypair(root / name)
        self.signer = LocalSigner(private)
        self.pem = public.read_bytes()


@pytest.fixture()
def maker(tmp_path: Path) -> _Keys:
    return _Keys(tmp_path, "maker")


@pytest.fixture()
def checker(tmp_path: Path) -> _Keys:
    return _Keys(tmp_path, "checker")


def _certificate(
    determinism_class: str, *, original: Path | None = None, **fields: Any
) -> ReplayAttestation:
    base: dict[str, Any] = {
        "run_id": ORIGINAL_RUN_ID,
        "capsule_hash": capsule_hash(original) if original else "sha256:" + "9d" * 32,
        "replayed_at": "2026-12-15T08:00:00Z",
        "replay_mode": "exact",
        "outcome_digest": "ab" * 32,
        "match": "exact" if determinism_class == "BIT_EXACT" else "not-compared",
        "determinism_class": determinism_class,
        "pinned": _pinned(),
    }
    base.update(fields)
    return ReplayAttestation(**base)


def _signed_directly(certificate: ReplayAttestation, signer: LocalSigner) -> dict[str, Any]:
    """Sign without ``attest_replay``'s checks: a certificate from a cooperating signer."""
    statement = make_intoto_statement(
        predicate_type=REPLAY_ATTESTATION_PREDICATE_TYPE,
        subject_name=f"run-capsule/{certificate.run_id}",
        subject_sha256=certificate.capsule_hash,
        predicate=certificate.to_record(),
    )
    return dsse_sign(statement, signer)


def _genuine(tmp_path: Path, maker: _Keys) -> tuple[dict[str, Any], Path, Path]:
    original, replay = capsule_pair(tmp_path)
    certificate = _certificate(
        "BIT_EXACT", original=original, comparison=measure_comparison(original, replay)
    )
    envelope = attest_replay(
        certificate, maker.signer, original_capsule=original, replay_capsule=replay
    )
    return envelope, original, replay


def _evidence(policy_input: PolicyInput) -> dict[str, Any]:
    evidence = policy_input.resource.replay_evidence
    assert evidence is not None
    return evidence


def _build(envelope: dict[str, Any], maker: _Keys, **kwargs: Any) -> PolicyInput:
    return build_replay_gate_input(
        envelope, certificate_public_keys=[maker.pem], user="ci", **kwargs
    )


# --- the builder verifies; it does not copy -----------------------------------------


def test_a_genuine_measured_certificate_is_verified_on_both_counts(
    tmp_path: Path, maker: _Keys
) -> None:
    envelope, original, replay = _genuine(tmp_path, maker)
    evidence = _evidence(_build(envelope, maker, original_capsule=original, replay_capsule=replay))
    assert evidence["signature_verified"] is True
    assert evidence["comparison_verified"] is True
    assert evidence["certificate_key"] == key_fingerprint(maker.pem)


def test_a_legacy_certificate_still_verifies_but_has_no_comparison_evidence() -> None:
    envelope = json.loads((_LEGACY / "certificate-bit-exact-no-comparison.intoto.json").read_text())
    pem = (_LEGACY / "certificate-signer-public-key.txt").read_bytes()
    policy_input = build_replay_gate_input(envelope, certificate_public_keys=[pem], user="ci")
    evidence = _evidence(policy_input)
    assert evidence["signature_verified"] is True  # verification and reading are unchanged
    assert evidence["comparison_verified"] is False  # but nothing backs the class
    assert any("no measured comparison" in p for p in evidence["comparison_problems"])
    assert policy_input.resource.replay_attestation["determinism_class"] == "BIT_EXACT"


def test_an_invalid_signature_yields_no_attestation_at_all(
    tmp_path: Path, maker: _Keys, checker: _Keys
) -> None:
    envelope, original, replay = _genuine(tmp_path, maker)
    policy_input = build_replay_gate_input(
        envelope, certificate_public_keys=[checker.pem], user="ci",
        original_capsule=original, replay_capsule=replay,
    )  # signed by the maker, verified against the wrong key
    assert policy_input.resource.replay_attestation is None
    assert _evidence(policy_input)["signature_verified"] is False
    assert _evidence(policy_input)["comparison_verified"] is False


def test_a_tampered_payload_does_not_verify(tmp_path: Path, maker: _Keys) -> None:
    envelope, original, replay = _genuine(tmp_path, maker)
    statement = json.loads(base64.b64decode(envelope["payload"]))
    statement["predicate"]["determinism_class"] = "BIT_EXACT"
    statement["predicate"]["pinned"]["model"]["seed"] = 7
    envelope["payload"] = base64.b64encode(json.dumps(statement).encode()).decode()
    policy_input = _build(envelope, maker, original_capsule=original, replay_capsule=replay)
    assert policy_input.resource.replay_attestation is None


def test_a_non_deterministic_certificate_verifies_but_claims_no_comparison(
    maker: _Keys,
) -> None:
    envelope = attest_replay(_certificate("NON_DETERMINISTIC"), maker.signer)
    evidence = _evidence(_build(envelope, maker))
    assert evidence["signature_verified"] is True
    assert evidence["comparison_verified"] is False


def test_a_fabricated_comparison_signed_by_a_cooperating_signer_is_not_verified(
    tmp_path: Path, maker: _Keys
) -> None:
    # every field filled in, signed with a valid key, but the digests are invented
    original, replay = capsule_pair(tmp_path, replay_stdout=b"answer: 41\n")
    real = measure_comparison(original, replay)
    altered = real.model_copy(
        update={"original_outcome_digest": "ab" * 32, "replay_outcome_digest": "ab" * 32}
    )
    certificate = _certificate("BIT_EXACT", original=original, comparison=altered)
    envelope = _signed_directly(certificate, maker.signer)
    evidence = _evidence(_build(envelope, maker, original_capsule=original, replay_capsule=replay))
    assert evidence["signature_verified"] is True
    assert evidence["comparison_verified"] is False
    assert any("not what the capsules measure" in p for p in evidence["comparison_problems"])


def test_a_comparison_over_unrelated_executions_is_not_verified(
    tmp_path: Path, maker: _Keys
) -> None:
    envelope, _, _ = _genuine(tmp_path / "a", maker)
    other_original, other_replay = capsule_pair(
        tmp_path / "b", replay_of="01HXSOMEOTHERRUN000000000"
    )
    evidence = _evidence(
        _build(envelope, maker, original_capsule=other_original, replay_capsule=other_replay)
    )
    assert evidence["comparison_verified"] is False


def test_a_certificate_with_no_capsules_to_check_is_not_verified(
    tmp_path: Path, maker: _Keys
) -> None:
    envelope, _, _ = _genuine(tmp_path, maker)
    assert _evidence(_build(envelope, maker))["comparison_verified"] is False


def test_a_subject_that_is_not_the_recorded_capsule_hash_is_refused(
    tmp_path: Path, maker: _Keys
) -> None:
    original, replay = capsule_pair(tmp_path)
    certificate = _certificate(
        "BIT_EXACT", original=original, comparison=measure_comparison(original, replay)
    )
    statement = make_intoto_statement(
        predicate_type=REPLAY_ATTESTATION_PREDICATE_TYPE,
        subject_name="run-capsule/x",
        subject_sha256="0" * 64,
        predicate=certificate.to_record(),
    )
    envelope = dsse_sign(statement, maker.signer)
    policy_input = _build(envelope, maker, original_capsule=original, replay_capsule=replay)
    assert policy_input.resource.replay_attestation is None


# --- exceptions are verified approvals, and are not equivalence ---------------------


def _exception_input(
    tmp_path: Path, maker: _Keys, approver: _Keys, *, approver_trusted: bool = True
) -> tuple[PolicyInput, dict[str, Any]]:
    envelope = attest_replay(_certificate("NON_DETERMINISTIC"), maker.signer)
    exception = sign_replay_gate_exception(envelope, approver.signer, reason="reviewed by hand")
    policy_input = build_replay_gate_input(
        envelope,
        certificate_public_keys=[maker.pem],
        user="ci",
        exception_envelope=exception,
        approver_public_keys=[approver.pem] if approver_trusted else [],
    )
    return policy_input, envelope


def test_a_verified_exception_from_a_different_key_is_recorded_with_distinct_keys(
    tmp_path: Path, maker: _Keys, checker: _Keys
) -> None:
    policy_input, _ = _exception_input(tmp_path, maker, checker)
    exception = policy_input.resource.replay_exception
    assert exception is not None and exception["verified"] is True
    assert exception["maker"] == key_fingerprint(maker.pem)
    assert exception["checker"] == key_fingerprint(checker.pem)
    assert exception["maker"] != exception["checker"]
    assert _evidence(policy_input)["comparison_verified"] is False  # it is not equivalence


def test_an_exception_from_an_untrusted_key_is_not_verified(
    tmp_path: Path, maker: _Keys, checker: _Keys
) -> None:
    policy_input, _ = _exception_input(tmp_path, maker, checker, approver_trusted=False)
    assert policy_input.resource.replay_exception["verified"] is False  # type: ignore[index]


def test_an_exception_for_another_certificate_is_not_verified(
    tmp_path: Path, maker: _Keys, checker: _Keys
) -> None:
    other = attest_replay(_certificate("NON_DETERMINISTIC", run_id="other"), maker.signer)
    exception = sign_replay_gate_exception(other, checker.signer, reason="x")
    envelope = attest_replay(_certificate("NON_DETERMINISTIC"), maker.signer)
    policy_input = build_replay_gate_input(
        envelope, certificate_public_keys=[maker.pem], user="ci",
        exception_envelope=exception, approver_public_keys=[checker.pem],
    )
    result = policy_input.resource.replay_exception
    assert result is not None and result["verified"] is False


def test_a_self_approved_exception_has_equal_maker_and_checker(
    tmp_path: Path, maker: _Keys
) -> None:
    policy_input, _ = _exception_input(tmp_path, maker, maker)
    exception = policy_input.resource.replay_exception
    assert exception is not None and exception["maker"] == exception["checker"]


# --- the whole gate, when opa is installed ------------------------------------------

needs_opa = pytest.mark.skipif(_OPA is None, reason="opa binary not on PATH")
# conftest hides opa from shutil.which unless a test opts out with real_opa
real_opa = pytest.mark.real_opa


@needs_opa
@real_opa
def test_the_gate_allows_a_genuine_measured_certificate(tmp_path: Path, maker: _Keys) -> None:
    envelope, original, replay = _genuine(tmp_path, maker)
    decision = OpaEngine().evaluate(
        _build(envelope, maker, original_capsule=original, replay_capsule=replay)
    )
    assert decision.allow, decision.reason
    assert decision.reason.startswith("measured equivalence")


@needs_opa
@real_opa
def test_the_gate_refuses_a_legacy_bit_exact_certificate() -> None:
    envelope = json.loads((_LEGACY / "certificate-bit-exact-no-comparison.intoto.json").read_text())
    pem = (_LEGACY / "certificate-signer-public-key.txt").read_bytes()
    decision = OpaEngine().evaluate(
        build_replay_gate_input(envelope, certificate_public_keys=[pem], user="ci")
    )
    assert not decision.allow
    assert "without verifiable comparison evidence" in decision.reason


@needs_opa
@real_opa
def test_the_gate_refuses_an_altered_comparison_and_a_bad_signature(
    tmp_path: Path, maker: _Keys, checker: _Keys
) -> None:
    original, replay = capsule_pair(tmp_path, replay_stdout=b"answer: 41\n")
    altered = measure_comparison(original, replay).model_copy(
        update={"original_outcome_digest": "ab" * 32, "replay_outcome_digest": "ab" * 32}
    )
    envelope = _signed_directly(
        _certificate("BIT_EXACT", original=original, comparison=altered), maker.signer
    )
    engine = OpaEngine()
    assert not engine.evaluate(
        _build(envelope, maker, original_capsule=original, replay_capsule=replay)
    ).allow
    wrong_key = build_replay_gate_input(
        envelope, certificate_public_keys=[checker.pem], user="ci",
        original_capsule=original, replay_capsule=replay,
    )
    decision = engine.evaluate(wrong_key)
    assert not decision.allow
    assert decision.reason == "replay attestation not present in policy input"


@needs_opa
@real_opa
def test_the_gate_allows_a_verified_exception_and_says_it_is_not_equivalence(
    tmp_path: Path, maker: _Keys, checker: _Keys
) -> None:
    engine = OpaEngine()
    policy_input, _ = _exception_input(tmp_path, maker, checker)
    decision = engine.evaluate(policy_input)
    assert decision.allow, decision.reason
    assert "no equivalence established" in decision.reason
    assert not decision.reason.startswith("measured equivalence")
    self_approved, _ = _exception_input(tmp_path / "s", maker, maker)
    assert not engine.evaluate(self_approved).allow
