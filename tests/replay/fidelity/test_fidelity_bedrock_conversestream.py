"""S19: AWS Bedrock ``ConverseStream`` through boto3, scored against a loopback server.

Registered in ``PREREGISTRATION-bedrock-conversestream.md``. The corpus test scores the verdict;
these pin the registered event sequence and that the oracle can fail.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

pytest.importorskip("boto3")

from replay.fidelity._harness import S19_RECORDED_OUTPUT, Corpus  # noqa: E402
from replay.fidelity.test_fidelity_controls import _record  # noqa: E402

pytestmark = [pytest.mark.timeout(300), pytest.mark.xdist_group("replay-fidelity")]

_NONE_LIVE = {"model": 0, "tool": 0, "network": 0, "side_effects": 0}


def test_s19_capture_and_replay_write_the_registered_events(corpus: Corpus) -> None:
    captured, score = corpus.captured("S19"), corpus.score("S19")
    assert captured.observation.model_hits == 2
    assert captured.observation.output == S19_RECORDED_OUTPUT
    assert score.replay.output == S19_RECORDED_OUTPUT
    assert score.replay.live == _NONE_LIVE
    records = (captured.capsule / "model-calls.jsonl").read_text().splitlines()
    assert len(records) == 2


def test_s19_replay_serves_both_streams_byte_for_byte(corpus: Corpus) -> None:
    """Amendment in ``PREREGISTRATION-stream-followups.md``."""
    captured = corpus.captured("S19")
    before = set((captured.base / "replays").glob("*"))
    corpus.harness.replay(captured, name="bytes-S19")
    (made,) = set((captured.base / "replays").iterdir()) - before
    fidelity = yaml.safe_load((made / "replay_result.yaml").read_text())["fidelity"]
    # Its tool call is never answered: PREREGISTRATION-undeclared-tools.md.
    assert fidelity["verdict"] == "not_compared", fidelity
    assert "'get_weather' may have run live" in fidelity["reason"]
    (check,) = [c for c in fidelity["checks"] if c["name"] == "stream_bytes"]
    assert (check["equal"], check["recorded"], check["replayed"]) == (True, 2, 2)


def test_s19_a_recording_without_the_second_reply_is_not_faithful(corpus: Corpus) -> None:
    def drop_second(capsule: Path) -> None:
        path = capsule / "model-calls.jsonl"
        path.write_text(path.read_text().splitlines()[0] + "\n")

    score = corpus.harness.replay(
        corpus.captured("S19"), mutate_capsule=drop_second, name="drop-response-S19"
    )
    _record(corpus, "drop-response:S19", score)
    assert score.verdict == "diverged"
    assert score.replay.live == _NONE_LIVE


def test_s19_a_call_around_the_sdk_reaches_the_server_and_is_seen(corpus: Corpus) -> None:
    score = corpus.harness.replay(
        corpus.captured("S19"), extra={"FIDELITY_FORCE_LIVE_MODEL": "1"}, name="force-live-S19"
    )
    _record(corpus, "force-live:S19", score)
    assert score.replay.model_hits == 1
    assert score.verdict in {"live-reported", "live-unreported"}, score.verdict


def test_s19_a_mutated_output_fails_the_outcome_check(corpus: Corpus) -> None:
    score = corpus.harness.replay(
        corpus.captured("S19"), extra={"FIDELITY_MUTATE_OUTPUT": "1"}, name="mutated-output-S19"
    )
    _record(corpus, "mutated-output:S19", score)
    assert score.replay.live == _NONE_LIVE
    assert score.verdict == "diverged"
