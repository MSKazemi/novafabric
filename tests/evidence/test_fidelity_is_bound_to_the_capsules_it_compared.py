"""A ``semantic-match`` carries the identities its comparison was computed from.

The record binds the fidelity block to the original and replay capsule ids, the SHA-256 of
each ``capsule.yaml`` and the checks the verdict covers. The builder derives it from the
two capsules; the signer re-derives it from the replay capsule and refuses one that does not
match; the shared predicate refuses a block with no binding, another run's binding or a
scope that is not what the rows show.
"""

from __future__ import annotations

import copy
import hashlib
from pathlib import Path
from typing import Any

import pytest
import yaml
from _bound_pair import ORIGINAL, REPLAY, bound_pair, faithful_result
from _fidelity_blocks import required_checks

from novafabric.evidence.comparison_support import comparison_backs_match
from novafabric.evidence.measured_outcome import UnsupportedEquivalenceError
from novafabric.evidence.reperformance import (
    NotAttestableError,
    build_reperformance_attestation,
    sign_reperformance,
    verdict_for,
)
from novafabric.evidence.replay_attestation import (
    PinnedBlock,
    PinnedEnv,
    PinnedModel,
    attest_replay,
    from_reperformance,
)
from novafabric.evidence.signing import LocalSigner, generate_keypair


@pytest.fixture()
def signer(tmp_path: Path) -> LocalSigner:
    priv, _ = generate_keypair(tmp_path / "keys")
    return LocalSigner(priv)


def _built(tmp_path: Path):
    original, replay = bound_pair(tmp_path)
    attestation = build_reperformance_attestation(
        original, faithful_result(), replay_capsule=replay
    )
    return original, replay, attestation


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _predicate(attestation: Any, **fidelity_changes: Any) -> dict[str, Any]:
    record = copy.deepcopy(attestation.model_dump())
    record["fidelity"]["binding"].update(fidelity_changes)
    return record


def test_the_attestation_binds_its_comparison_to_both_capsules(tmp_path: Path) -> None:
    original, replay, attestation = _built(tmp_path)
    assert attestation.match == "semantic-match"
    binding = attestation.fidelity["binding"]
    assert binding["original_run_id"] == ORIGINAL
    assert binding["replay_run_id"] == REPLAY
    assert binding["original_capsule_sha256"] == _sha(original / "capsule.yaml")
    assert binding["replay_capsule_sha256"] == _sha(replay / "capsule.yaml")
    assert binding["replay_mode"] == "mocked"
    assert set(binding["scope"]) >= {"exit_code", "stdout_normalized_sha256"}
    assert comparison_backs_match(attestation.model_dump())


def test_without_the_replay_capsule_nothing_is_a_match(tmp_path: Path) -> None:
    original, _ = bound_pair(tmp_path)
    attestation = build_reperformance_attestation(original, faithful_result())
    assert attestation.match == "not-compared"
    assert attestation.notes is not None and "replay capsule" in attestation.notes
    assert verdict_for(faithful_result()) == "not-compared"


@pytest.mark.parametrize(
    "mutate",
    [
        pytest.param(lambda m: m.update(replay_of_run_id="01HXSOMEOTHERRUN000000000"), id="other-original"),
        pytest.param(lambda m: m.pop("evidence_digests"), id="no-evidence-digests"),
        pytest.param(lambda m: m.update(replay_mode="forensic"), id="other-mode"),
    ],
)
def test_a_replay_capsule_that_is_not_this_replay_binds_nothing(
    tmp_path: Path, mutate: Any
) -> None:
    original, replay = bound_pair(tmp_path)
    manifest = yaml.safe_load((replay / "capsule.yaml").read_text())
    mutate(manifest)
    (replay / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    attestation = build_reperformance_attestation(
        original, faithful_result(), replay_capsule=replay
    )
    assert attestation.match == "not-compared"


def test_a_replay_capsule_with_an_edited_evidence_file_binds_nothing(tmp_path: Path) -> None:
    original, replay = bound_pair(tmp_path)
    (replay / "outputs" / "stdout.txt").write_bytes(b"answer: 43\n")
    attestation = build_reperformance_attestation(
        original, faithful_result(), replay_capsule=replay
    )
    assert attestation.match == "not-compared"


# --- the shared predicate -------------------------------------------------------------


def test_a_single_check_block_is_not_a_comparison(tmp_path: Path) -> None:
    _, _, attestation = _built(tmp_path)
    record = copy.deepcopy(attestation.model_dump())
    record["fidelity"]["checks"] = record["fidelity"]["checks"][:1]
    record["fidelity"]["binding"]["scope"] = ["exit_code"]
    assert not comparison_backs_match(record)


def test_a_missing_required_check_is_not_a_comparison(tmp_path: Path) -> None:
    _, _, attestation = _built(tmp_path)
    record = copy.deepcopy(attestation.model_dump())
    names = [c.name for c in required_checks()]
    dropped = names[-1]
    record["fidelity"]["checks"] = [c for c in record["fidelity"]["checks"] if c[0] != dropped]
    record["fidelity"]["binding"]["scope"] = [n for n in names if n != dropped]
    assert not comparison_backs_match(record)


@pytest.mark.parametrize(
    "change",
    [
        pytest.param({"original_run_id": "01HXOTHERORIGINAL000000"}, id="another-original-run"),
        pytest.param({"original_capsule_sha256": "ab" * 32}, id="another-original-capsule"),
        pytest.param({"replay_run_id": ORIGINAL}, id="replay-is-the-original"),
        pytest.param({"replay_mode": "exact"}, id="wrong-mode"),
        pytest.param({"scope": ["exit_code"]}, id="scope-too-small"),
        pytest.param({"scope": ["exit_code", "stdout_normalized_sha256", "made_up"]}, id="scope-invented"),
        pytest.param({"replay_capsule_sha256": ""}, id="no-replay-digest"),
    ],
)
def test_a_binding_that_is_not_this_comparison_is_refused(tmp_path: Path, change: dict) -> None:
    _, _, attestation = _built(tmp_path)
    assert comparison_backs_match(attestation.model_dump())
    assert not comparison_backs_match(_predicate(attestation, **change))


def test_a_block_with_no_binding_is_refused(tmp_path: Path) -> None:
    _, _, attestation = _built(tmp_path)
    record = copy.deepcopy(attestation.model_dump())
    record["fidelity"].pop("binding")
    assert not comparison_backs_match(record)


# --- the signers -----------------------------------------------------------------------


def test_the_signer_signs_a_bound_comparison(tmp_path: Path, signer: LocalSigner) -> None:
    _, replay, attestation = _built(tmp_path)
    assert sign_reperformance(attestation, signer, replay_capsule=replay)["signatures"]


def test_the_signer_needs_the_replay_capsule(tmp_path: Path, signer: LocalSigner) -> None:
    _, _, attestation = _built(tmp_path)
    with pytest.raises(NotAttestableError, match="replay capsule"):
        sign_reperformance(attestation, signer)


def test_the_signer_refuses_an_altered_digest(tmp_path: Path, signer: LocalSigner) -> None:
    _, replay, attestation = _built(tmp_path)
    attestation.fidelity["binding"]["replay_capsule_sha256"] = "ab" * 32  # type: ignore[index]
    with pytest.raises(NotAttestableError, match="does not match"):
        sign_reperformance(attestation, signer, replay_capsule=replay)


def test_the_signer_refuses_a_block_bound_to_other_capsules(
    tmp_path: Path, signer: LocalSigner
) -> None:
    _, _, attestation = _built(tmp_path)
    (tmp_path / "other").mkdir()
    _, other_replay = bound_pair(tmp_path / "other")
    manifest = yaml.safe_load((other_replay / "capsule.yaml").read_text())
    manifest["run_id"] = "01HXANOTHERREPLAY000000"
    (other_replay / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    with pytest.raises(NotAttestableError, match="does not match"):
        sign_reperformance(attestation, signer, replay_capsule=other_replay)


def test_attest_replay_needs_the_replay_capsule_for_a_semantic_match(
    tmp_path: Path, signer: LocalSigner
) -> None:
    _, replay, attestation = _built(tmp_path)
    pinned = PinnedBlock(
        model=PinnedModel(request_model="m", response_model="m"),
        env=PinnedEnv(lock_mode="deterministic"),
    )
    certificate = from_reperformance(
        attestation, determinism_class="NON_DETERMINISTIC", pinned=pinned
    )
    with pytest.raises(UnsupportedEquivalenceError, match="replay capsule"):
        attest_replay(certificate, signer)
    assert attest_replay(certificate, signer, replay_capsule=replay)["signatures"]


# --- the original capsule and the replay capsule's seal ------------------------------------


def test_the_signer_checks_the_binding_against_the_original_capsule(
    tmp_path: Path, signer: LocalSigner
) -> None:
    original, replay, attestation = _built(tmp_path)
    assert sign_reperformance(
        attestation, signer, original_capsule=original, replay_capsule=replay
    )["signatures"]


def test_the_signer_refuses_an_original_capsule_that_changed_since_the_comparison(
    tmp_path: Path, signer: LocalSigner
) -> None:
    original, replay, attestation = _built(tmp_path)
    with (original / "capsule.yaml").open("a") as fh:
        fh.write("edited_after_the_comparison: true\n")
    with pytest.raises(NotAttestableError, match="original capsule"):
        sign_reperformance(attestation, signer, original_capsule=original, replay_capsule=replay)


def test_the_signer_refuses_another_original_capsule(
    tmp_path: Path, signer: LocalSigner
) -> None:
    _, replay, attestation = _built(tmp_path)
    other = tmp_path / "other-original"
    other.mkdir()
    (other / "capsule.yaml").write_text(yaml.safe_dump({"run_id": "01HXOTHER00000000000000", "exit_code": 0}))
    with pytest.raises(NotAttestableError, match="original capsule"):
        sign_reperformance(attestation, signer, original_capsule=other, replay_capsule=replay)


def test_attest_replay_checks_the_original_capsule_too(
    tmp_path: Path, signer: LocalSigner
) -> None:
    original, replay, attestation = _built(tmp_path)
    pinned = PinnedBlock(
        model=PinnedModel(request_model="m", response_model="m"),
        env=PinnedEnv(lock_mode="deterministic"),
    )
    certificate = from_reperformance(
        attestation, determinism_class="NON_DETERMINISTIC", pinned=pinned
    )
    assert attest_replay(
        certificate, signer, original_capsule=original, replay_capsule=replay
    )["signatures"]
    with (original / "capsule.yaml").open("a") as fh:
        fh.write("edited: true\n")
    with pytest.raises(UnsupportedEquivalenceError, match="original capsule"):
        attest_replay(certificate, signer, original_capsule=original, replay_capsule=replay)


def test_the_signer_refuses_a_replay_capsule_whose_seal_does_not_verify(
    tmp_path: Path, signer: LocalSigner, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.replay._capsule_seal import CapsuleSeal

    _, replay, attestation = _built(tmp_path)
    monkeypatch.setattr(
        "novafabric.evidence.comparison_support.read_capsule_seal",
        lambda _dir, **_: CapsuleSeal("invalid", reason="signature_mismatch"),
    )
    with pytest.raises(NotAttestableError, match="seal does not verify"):
        sign_reperformance(attestation, signer, replay_capsule=replay)


@pytest.mark.real_seal
def test_a_sealed_replay_capsule_is_accepted_and_one_edited_after_sealing_is_not(
    tmp_path: Path, signer: LocalSigner
) -> None:
    from _seal_capsule import seal_in_place

    original, replay = bound_pair(tmp_path)
    seal_in_place(replay, tmp_path / "work")
    attestation = build_reperformance_attestation(
        original, faithful_result(), replay_capsule=replay
    )
    assert attestation.match == "semantic-match"
    assert sign_reperformance(attestation, signer, replay_capsule=replay)["signatures"]
    with (replay / "capsule.yaml").open("a") as fh:
        fh.write("edited_after_sealing: true\n")
    with pytest.raises(NotAttestableError):
        sign_reperformance(attestation, signer, replay_capsule=replay)
