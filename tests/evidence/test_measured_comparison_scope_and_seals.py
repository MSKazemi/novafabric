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
