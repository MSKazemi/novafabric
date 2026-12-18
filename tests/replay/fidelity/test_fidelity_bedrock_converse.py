"""S18: AWS Bedrock ``Converse`` through boto3, scored against a loopback server.

Registered in ``PREREGISTRATION-bedrock-converse.md``. The corpus test scores the verdict; these
pin the registered output, what replay does not keep, and that the oracle can fail.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip("boto3")

from replay.fidelity._harness import S18_RECORDED_OUTPUT, Corpus  # noqa: E402
from replay.fidelity.test_fidelity_controls import _record  # noqa: E402

pytestmark = [pytest.mark.timeout(300), pytest.mark.xdist_group("replay-fidelity")]

_NONE_LIVE = {"model": 0, "tool": 0, "network": 0, "side_effects": 0}
_RECORDED_HEADERS = ["content-length", "content-type", "date", "x-amzn-requestid"]


def _header_names(base: Path, phase: str) -> list[list[str]]:
    lines = (base / f"shape-log.{phase}").read_text().splitlines()
    return [json.loads(line)["headers"] for line in lines]


def test_s18_capture_and_replay_write_the_registered_output(corpus: Corpus) -> None:
    captured, score = corpus.captured("S18"), corpus.score("S18")
    assert captured.observation.model_hits == 2
    assert captured.observation.output == S18_RECORDED_OUTPUT
    assert score.replay.output == S18_RECORDED_OUTPUT
    assert score.replay.live == _NONE_LIVE
    records = (captured.capsule / "model-calls.jsonl").read_text().splitlines()
    assert len(records) == 2


def test_s18_replay_serves_only_the_allowlisted_response_headers(corpus: Corpus) -> None:
    """A limitation, not a goal: an agent reading another header finds it missing on replay."""
    base = corpus.captured("S18").base
    corpus.score("S18")
    unlisted = ["server", "x-fidelity-extra"]
    assert _header_names(base, "capture") == [sorted(_RECORDED_HEADERS + unlisted)] * 2
    assert _header_names(base, "replay") == [_RECORDED_HEADERS] * 2


def test_s18_a_recording_without_the_second_reply_is_not_faithful(corpus: Corpus) -> None:
    def drop_second(capsule: Path) -> None:
        path = capsule / "model-calls.jsonl"
        path.write_text(path.read_text().splitlines()[0] + "\n")

    score = corpus.harness.replay(
        corpus.captured("S18"), mutate_capsule=drop_second, name="drop-response-S18"
    )
    _record(corpus, "drop-response:S18", score)
    assert score.verdict == "diverged"
    assert score.replay.live == _NONE_LIVE


def test_s18_a_call_around_the_sdk_reaches_the_server_and_is_seen(corpus: Corpus) -> None:
    score = corpus.harness.replay(
        corpus.captured("S18"), extra={"FIDELITY_FORCE_LIVE_MODEL": "1"}, name="force-live-S18"
    )
    _record(corpus, "force-live:S18", score)
    assert score.replay.model_hits == 1
    assert score.verdict in {"live-reported", "live-unreported"}, score.verdict


def test_s18_a_mutated_output_fails_the_outcome_check(corpus: Corpus) -> None:
    score = corpus.harness.replay(
        corpus.captured("S18"), extra={"FIDELITY_MUTATE_OUTPUT": "1"}, name="mutated-output-S18"
    )
    _record(corpus, "mutated-output:S18", score)
    assert score.replay.live == _NONE_LIVE
    assert score.verdict == "diverged"
