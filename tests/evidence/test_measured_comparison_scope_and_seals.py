"""What a measured comparison covers, and which capsules it accepts.

The comparison is over the exit code, the output streams and the recorded call and file
files, as bytes, between two capsules whose seals verify. Equal exit codes alone are not a
comparison, a capsule whose seal does not verify is refused, and ``BIT_EXACT`` needs both
seals to verify.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from _measured_pair import capsule_pair
from _seal_capsule import seal_in_place

from novafabric.evidence.measured_outcome import (
    UnsupportedEquivalenceError,
    measure_comparison,
)


def test_two_silent_runs_with_the_same_exit_code_compare_nothing(tmp_path: Path) -> None:
    original, replay = capsule_pair(tmp_path, original_stdout=None, replay_stdout=None)
    with pytest.raises(UnsupportedEquivalenceError, match="output stream"):
        measure_comparison(original, replay)


def test_an_incomplete_stream_is_not_measured(tmp_path: Path) -> None:
    original, replay = capsule_pair(tmp_path)
    with (original / "capsule.yaml").open("a") as fh:
        fh.write("metadata:\n  workload_output: incomplete\n")
    with pytest.raises(UnsupportedEquivalenceError, match="incomplete"):
        measure_comparison(original, replay)


def test_the_recorded_call_files_are_part_of_the_comparison(tmp_path: Path) -> None:
    original, replay = capsule_pair(tmp_path)
    same = measure_comparison(original, replay)
    assert same.original_outcome_digest == same.replay_outcome_digest
    (original / "tool-calls.jsonl").write_text('{"tool":"a"}\n')
    (replay / "tool-calls.jsonl").write_text('{"tool":"b"}\n')
    differing = measure_comparison(original, replay)
    assert differing.original_outcome_digest != differing.replay_outcome_digest
    assert "tool-calls.jsonl" in (differing.scope or [])


def test_equal_streams_do_not_hide_a_different_model_call_record(tmp_path: Path) -> None:
    original, replay = capsule_pair(tmp_path)
    (original / "model-calls.jsonl").write_text('{"model":"a"}\n')
    (replay / "model-calls.jsonl").write_text('{"model":"b"}\n')
    pair = measure_comparison(original, replay)
    assert pair.original_outcome_digest != pair.replay_outcome_digest


def test_an_oversized_file_is_refused_not_truncated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original, replay = capsule_pair(tmp_path)
    monkeypatch.setattr("novafabric.evidence.measured_outcome.MAX_FILE_BYTES", 4)
    with pytest.raises(UnsupportedEquivalenceError, match="cannot be read"):
        measure_comparison(original, replay)


def test_a_linked_stream_is_refused_not_a_crash(tmp_path: Path) -> None:
    original, replay = capsule_pair(tmp_path)
    (replay / "outputs" / "stdout.txt").unlink()
    (replay / "outputs" / "stdout.txt").symlink_to(original / "outputs" / "stdout.txt")
    with pytest.raises(UnsupportedEquivalenceError, match="cannot be read"):
        measure_comparison(original, replay)


@pytest.mark.real_seal
def test_an_unsealed_pair_is_refused(tmp_path: Path) -> None:
    original, replay = capsule_pair(tmp_path)
    with pytest.raises(UnsupportedEquivalenceError, match="not sealed"):
        measure_comparison(original, replay)


@pytest.mark.real_seal
def test_a_pair_that_changed_after_sealing_is_refused(tmp_path: Path) -> None:
    original, replay = capsule_pair(tmp_path)
    seal_in_place(original, tmp_path / "w1")
    seal_in_place(replay, tmp_path / "w2")
    with (replay / "capsule.yaml").open("a") as fh:
        fh.write("edited_after_sealing: true\n")
    with pytest.raises(UnsupportedEquivalenceError, match="seal does not verify"):
        measure_comparison(original, replay)


@pytest.mark.real_seal
def test_a_pair_with_one_unsealed_side_is_refused(tmp_path: Path) -> None:
    original, replay = capsule_pair(tmp_path)
    seal_in_place(original, tmp_path / "w1")
    with pytest.raises(UnsupportedEquivalenceError, match="replay capsule is not sealed"):
        measure_comparison(original, replay)


@pytest.mark.real_seal
def test_a_verified_pair_is_measured(tmp_path: Path) -> None:
    original, replay = capsule_pair(tmp_path)
    seal_in_place(original, tmp_path / "w1")
    seal_in_place(replay, tmp_path / "w2")
    pair = measure_comparison(original, replay)
    assert pair.original_outcome_digest == pair.replay_outcome_digest


@pytest.mark.real_seal
def test_a_manifest_only_seal_does_not_vouch_for_the_streams(tmp_path: Path) -> None:
    # the seal verifies, but it names no evidence file: the streams could be edited after it
    original, replay = capsule_pair(tmp_path)
    seal_in_place(original, tmp_path / "w1", bind_evidence=False)
    seal_in_place(replay, tmp_path / "w2", bind_evidence=False)
    (replay / "outputs" / "stdout.txt").write_bytes(b"answer: 43\n")
    with pytest.raises(UnsupportedEquivalenceError, match="does not bind"):
        measure_comparison(original, replay)


@pytest.mark.real_seal
def test_a_stream_added_after_sealing_is_not_covered(tmp_path: Path) -> None:
    original, replay = capsule_pair(tmp_path)
    seal_in_place(original, tmp_path / "w1")
    seal_in_place(replay, tmp_path / "w2")
    (replay / "tool-calls.jsonl").write_text('{"tool":"added"}\n')
    with pytest.raises(UnsupportedEquivalenceError, match="does not bind"):
        measure_comparison(original, replay)


@pytest.mark.real_seal
def test_bit_exact_is_signed_only_for_a_pair_whose_seals_bind_the_evidence(
    tmp_path: Path,
) -> None:
    """End to end through the signer with real seals, so the stub in conftest cannot mask it."""
    from _measured_pair import capsule_hash

    from novafabric.evidence.replay_attestation import (
        PinnedBlock,
        PinnedEnv,
        PinnedModel,
        ReplayAttestation,
        attest_replay,
    )
    from novafabric.evidence.signing import LocalSigner, generate_keypair

    def certificate(original: Path, replay: Path) -> ReplayAttestation:
        return ReplayAttestation(
            run_id="01HXMEASUREDORIGINAL000000",
            capsule_hash=capsule_hash(original),
            replayed_at="2026-12-15T00:00:00Z",
            replay_mode="exact",
            outcome_digest="ab" * 32,
            match="exact",
            determinism_class="BIT_EXACT",
            pinned=PinnedBlock(
                model=PinnedModel(
                    request_model="m", response_model="m",
                    model_digest="sha256:" + "2c" * 32, seed=1, temperature=0.0, top_p=1.0,
                ),
                env=PinnedEnv(lock_mode="deterministic"),
            ),
            comparison=measure_comparison(original, replay),
        )

    priv, _ = generate_keypair(tmp_path / "keys")
    signer = LocalSigner(priv)
    original, replay = capsule_pair(tmp_path / "bound")
    seal_in_place(original, tmp_path / "w1")
    seal_in_place(replay, tmp_path / "w2")
    cert = certificate(original, replay)
    assert attest_replay(
        cert, signer, original_capsule=original, replay_capsule=replay
    )["signatures"]

    original2, replay2 = capsule_pair(tmp_path / "manifest-only")
    seal_in_place(original2, tmp_path / "w3", bind_evidence=False)
    seal_in_place(replay2, tmp_path / "w4", bind_evidence=False)
    with pytest.raises(UnsupportedEquivalenceError):
        certificate(original2, replay2)
