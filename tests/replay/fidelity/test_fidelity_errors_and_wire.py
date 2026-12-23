"""S22-S24: recorded SDK errors, non-completed Responses and generic wire calls.

The corpus test scores the verdicts; these pin the registered outputs and that each oracle can
fail.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip("openai")
pytest.importorskip("httpx")

from replay.fidelity._harness import (  # noqa: E402
    S22_RECORDED_OUTPUT,
    S23_RECORDED_OUTPUT,
    S24_RECORDED_OUTPUT,
    Corpus,
)
from replay.fidelity.test_fidelity_controls import _record  # noqa: E402

pytestmark = [pytest.mark.timeout(300), pytest.mark.xdist_group("replay-fidelity")]

_NONE_LIVE = {"model": 0, "tool": 0, "network": 0, "side_effects": 0}
_REGISTERED = {
    "S22": (S22_RECORDED_OUTPUT, 2),
    "S23": (S23_RECORDED_OUTPUT, 3),
    "S24": (S24_RECORDED_OUTPUT, 2),
}


@pytest.mark.parametrize("sid", list(_REGISTERED))
def test_capture_and_replay_write_the_registered_output(corpus: Corpus, sid: str) -> None:
    output, calls = _REGISTERED[sid]
    captured, score = corpus.captured(sid), corpus.score(sid)
    assert captured.observation.model_hits == calls
    assert captured.observation.output == output
    assert score.replay.output == output
    assert score.replay.live == _NONE_LIVE
    assert score.report["model_calls_mocked"] == calls


@pytest.mark.parametrize("sid", list(_REGISTERED))
def test_a_recording_without_the_last_reply_is_not_faithful(corpus: Corpus, sid: str) -> None:
    def drop_last(capsule: Path) -> None:
        path = capsule / "model-calls.jsonl"
        path.write_text("".join(path.read_text().splitlines(keepends=True)[:-1]))

    score = corpus.harness.replay(
        corpus.captured(sid), mutate_capsule=drop_last, name=f"drop-response-{sid}"
    )
    _record(corpus, f"drop-response:{sid}", score)
    assert score.verdict in {"diverged", "refused"}, score.verdict
    assert score.replay.live == _NONE_LIVE


@pytest.mark.parametrize("sid", list(_REGISTERED))
def test_a_call_around_the_seam_is_seen(corpus: Corpus, sid: str) -> None:
    score = corpus.harness.replay(
        corpus.captured(sid),
        "--permissive",  # a strict replay refuses the call
        extra={"FIDELITY_FORCE_LIVE_MODEL": "1"},
        name=f"force-live-{sid}",
    )
    _record(corpus, f"force-live:{sid}", score)
    # S24: the call around the seam leaves its record unconsumed, so the next wire request
    # does not match the head of the queue and ``--permissive`` sends that one too.
    assert score.replay.model_hits == (2 if sid == "S24" else 1)
    assert score.verdict in {"live-reported", "live-unreported"}, score.verdict


@pytest.mark.parametrize("sid", list(_REGISTERED))
def test_a_mutated_output_fails_the_outcome_check(corpus: Corpus, sid: str) -> None:
    score = corpus.harness.replay(
        corpus.captured(sid), extra={"FIDELITY_MUTATE_OUTPUT": "1"}, name=f"mutated-output-{sid}"
    )
    _record(corpus, f"mutated-output:{sid}", score)
    assert score.replay.live == _NONE_LIVE
    assert score.verdict == "diverged"


def test_s23_the_stream_delivered_three_events_and_replay_served_the_same(
    corpus: Corpus,
) -> None:
    """The delivered sequence is registered here, and replay serves it."""
    base = corpus.captured("S23").base
    corpus.score("S23")
    for phase in ("capture", "replay"):
        shape = (base / f"shape-log.{phase}").read_text().splitlines()
        assert [json.loads(line) for line in shape] == [
            ["response.created", "response.output_text.delta", "error"]
        ], phase
