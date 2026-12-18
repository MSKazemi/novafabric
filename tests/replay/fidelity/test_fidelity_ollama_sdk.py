"""S20: the Ollama Python SDK, scored against a loopback server.

Registered in ``PREREGISTRATION-ollama-sdk.md``, amended by
``PREREGISTRATION-stream-followups.md``. The corpus test scores the verdict; these pin the
registered output, the streamed bytes and that the oracle can fail.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

pytest.importorskip("ollama")

from replay.fidelity._harness import S20_RECORDED_OUTPUT, Corpus  # noqa: E402
from replay.fidelity.test_fidelity_controls import _record  # noqa: E402

pytestmark = [pytest.mark.timeout(300), pytest.mark.xdist_group("replay-fidelity")]

_NONE_LIVE = {"model": 0, "tool": 0, "network": 0, "side_effects": 0}


def test_s20_capture_and_replay_write_the_registered_sdk_objects(corpus: Corpus) -> None:
    captured, score = corpus.captured("S20"), corpus.score("S20")
    assert captured.observation.model_hits == 2
    assert captured.observation.output == S20_RECORDED_OUTPUT
    assert score.replay.output == S20_RECORDED_OUTPUT
    assert score.replay.live == _NONE_LIVE
    records = (captured.capsule / "model-calls.jsonl").read_text().splitlines()
    assert len(records) == 2


def test_s20_replay_serves_the_streamed_reply_byte_for_byte(corpus: Corpus) -> None:
    """Amendment: each chunk keeps its own ``created_at``, and the check says so."""
    captured = corpus.captured("S20")
    before = set((captured.base / "replays").glob("*"))
    corpus.harness.replay(captured, name="bytes-S20")
    (made,) = set((captured.base / "replays").iterdir()) - before
    fidelity = yaml.safe_load((made / "replay_result.yaml").read_text())["fidelity"]
    logs = {
        phase: json.loads((captured.base / f"shape-log.{phase}").read_text())["created_at"]
        for phase in ("capture", "replay-bytes-S20")
    }
    assert logs["capture"] == [f"2026-01-01T00:00:0{n}Z" for n in (1, 2, 3, 4)]
    assert logs["replay-bytes-S20"] == logs["capture"]
    (check,) = [c for c in fidelity["checks"] if c["name"] == "stream_bytes"]
    assert (check["equal"], check["recorded"], check["replayed"]) == (True, 1, 1)


def test_s20_a_recording_without_the_second_reply_is_not_faithful(corpus: Corpus) -> None:
    def drop_second(capsule: Path) -> None:
        path = capsule / "model-calls.jsonl"
        path.write_text(path.read_text().splitlines()[0] + "\n")

    score = corpus.harness.replay(
        corpus.captured("S20"), mutate_capsule=drop_second, name="drop-response-S20"
    )
    _record(corpus, "drop-response:S20", score)
    assert score.verdict == "diverged"
    assert score.replay.live == _NONE_LIVE


def test_s20_a_call_around_the_sdk_reaches_the_server_and_is_seen(corpus: Corpus) -> None:
    score = corpus.harness.replay(
        corpus.captured("S20"), extra={"FIDELITY_FORCE_LIVE_MODEL": "1"}, name="force-live-S20"
    )
    _record(corpus, "force-live:S20", score)
    assert score.replay.model_hits == 1
    assert score.verdict in {"live-reported", "live-unreported"}, score.verdict


def test_s20_a_mutated_output_fails_the_outcome_check(corpus: Corpus) -> None:
    score = corpus.harness.replay(
        corpus.captured("S20"), extra={"FIDELITY_MUTATE_OUTPUT": "1"}, name="mutated-output-S20"
    )
    _record(corpus, "mutated-output:S20", score)
    assert score.replay.live == _NONE_LIVE
    assert score.verdict == "diverged"
