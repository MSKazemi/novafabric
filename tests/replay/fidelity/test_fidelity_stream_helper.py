"""S17: the OpenAI ``chat.completions.stream()`` helper, scored against a loopback server.

Registered in ``PREREGISTRATION-stream-helper.md``. The corpus test scores the verdict; these
pin the registered output, what replay does not keep, and that the oracle can fail.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip("openai")
pytest.importorskip("httpx")

from replay.fidelity._harness import S17_RECORDED_OUTPUT, Corpus  # noqa: E402
from replay.fidelity.test_fidelity_controls import _record  # noqa: E402

pytestmark = [pytest.mark.timeout(300), pytest.mark.xdist_group("replay-fidelity")]

_NONE_LIVE = {"model": 0, "tool": 0, "network": 0, "side_effects": 0}


def _stream_log(base: Path, phase: str) -> list[dict]:
    return [json.loads(line) for line in (base / f"stream-log.{phase}").read_text().splitlines()]


def test_s17_capture_and_replay_write_the_registered_output(corpus: Corpus) -> None:
    captured, score = corpus.captured("S17"), corpus.score("S17")
    assert captured.observation.model_hits == 2
    assert captured.observation.output == S17_RECORDED_OUTPUT
    assert score.replay.output == S17_RECORDED_OUTPUT
    assert score.replay.live == _NONE_LIVE
    records = (captured.capsule / "model-calls.jsonl").read_text().splitlines()
    assert len(records) == 2


def test_s17_replay_keeps_neither_chunk_boundaries_nor_argument_bytes(corpus: Corpus) -> None:
    """A limitation, not a goal: if replay starts keeping either, update this and S17's record."""
    base = corpus.captured("S17").base
    corpus.score("S17")
    assert _stream_log(base, "capture") == [
        {"deltas": 3, "arguments": ['{"city":"Paris","days":2}']},
        {"deltas": 3, "arguments": []},
    ]
    assert _stream_log(base, "replay") == [
        {"deltas": 1, "arguments": ['{"city": "Paris", "days": 2}']},
        {"deltas": 1, "arguments": []},
    ]


def test_s17_a_recording_without_the_second_reply_is_not_faithful(corpus: Corpus) -> None:
    def drop_second(capsule: Path) -> None:
        path = capsule / "model-calls.jsonl"
        path.write_text(path.read_text().splitlines()[0] + "\n")

    score = corpus.harness.replay(
        corpus.captured("S17"), mutate_capsule=drop_second, name="drop-response-S17"
    )
    _record(corpus, "drop-response:S17", score)
    assert score.verdict == "diverged"
    assert score.replay.live == _NONE_LIVE


def test_s17_a_call_around_the_sdk_reaches_the_server_and_is_seen(corpus: Corpus) -> None:
    score = corpus.harness.replay(
        corpus.captured("S17"), extra={"FIDELITY_FORCE_LIVE_MODEL": "1"}, name="force-live-S17"
    )
    _record(corpus, "force-live:S17", score)
    assert score.replay.model_hits == 1
    assert score.verdict in {"live-reported", "live-unreported"}, score.verdict


def test_s17_a_mutated_output_fails_the_outcome_check(corpus: Corpus) -> None:
    score = corpus.harness.replay(
        corpus.captured("S17"), extra={"FIDELITY_MUTATE_OUTPUT": "1"}, name="mutated-output-S17"
    )
    _record(corpus, "mutated-output:S17", score)
    assert score.replay.live == _NONE_LIVE
    assert score.verdict == "diverged"
