"""S17: the OpenAI ``chat.completions.stream()`` helper, scored against a loopback server.

Registered in ``PREREGISTRATION-stream-helper.md``. The corpus test scores the verdict; these
pin the registered output, the served stream bytes, and that the oracle can fail.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml

pytest.importorskip("openai")
pytest.importorskip("httpx")

from replay.fidelity._harness import S17_RECORDED_OUTPUT, Corpus, Score  # noqa: E402
from replay.fidelity.test_fidelity_controls import _record  # noqa: E402

pytestmark = [pytest.mark.timeout(300), pytest.mark.xdist_group("replay-fidelity")]

_NONE_LIVE = {"model": 0, "tool": 0, "network": 0, "side_effects": 0}


def _shape_log(base: Path, phase: str) -> list[dict]:
    return [json.loads(line) for line in (base / f"shape-log.{phase}").read_text().splitlines()]


def test_s17_capture_and_replay_write_the_registered_output(corpus: Corpus) -> None:
    captured, score = corpus.captured("S17"), corpus.score("S17")
    assert captured.observation.model_hits == 2
    assert captured.observation.output == S17_RECORDED_OUTPUT
    assert score.replay.output == S17_RECORDED_OUTPUT
    assert score.replay.live == _NONE_LIVE
    records = (captured.capsule / "model-calls.jsonl").read_text().splitlines()
    assert len(records) == 2


def _expected_shape() -> list[dict]:
    return [
        {
            "content_deltas": ["capture-", "answer:", "q1"],
            "argument_deltas": ['{"city":"Paris",', '"days":2}'],
            "arguments": ['{"city":"Paris","days":2}'],
        },
        {"content_deltas": ["capture-", "answer:", "q2"], "argument_deltas": [], "arguments": []},
    ]


def _replay_with_fidelity(
    corpus: Corpus, name: str, alter: Callable[[Path], None] | None = None
) -> tuple[Score, dict]:
    """One S17 replay of its own, with the ``fidelity`` block of its result."""
    captured = corpus.captured("S17")
    replays = captured.base / "replays"
    before = set(replays.iterdir())
    score = corpus.harness.replay(captured, mutate_capsule=alter, name=name)
    (made,) = set(replays.iterdir()) - before
    return score, yaml.safe_load((made / "replay_result.yaml").read_text())["fidelity"]


def _stream_bytes(fidelity: dict) -> tuple:
    (check,) = [c for c in fidelity["checks"] if c["name"] == "stream_bytes"]
    return check["equal"], check["recorded"], check["replayed"]


def test_s17_replay_serves_the_recorded_bytes(corpus: Corpus) -> None:
    """Registered in ``PREREGISTRATION-stream-bytes.md``."""
    base = corpus.captured("S17").base
    score, fidelity = _replay_with_fidelity(corpus, "bytes-S17")
    assert _shape_log(base, "capture") == _expected_shape()
    assert _shape_log(base, "replay-bytes-S17") == _expected_shape()
    # Its tool call is never answered: PREREGISTRATION-undeclared-tools.md.
    assert fidelity["verdict"] == "not_compared", fidelity
    assert "'get_weather' may have run live" in fidelity["reason"]
    assert _stream_bytes(fidelity) == (True, 2, 2)
    assert score.replay.model_hits == 0 and score.replay.live == _NONE_LIVE


@pytest.mark.parametrize(
    ("name", "equal", "verdict"),
    [("no-cuts", None, "not_compared"), ("other-style", False, "diverged")],
)
def test_s17_bytes_that_cannot_be_served_are_not_faithful(
    corpus: Corpus, name: str, equal: bool | None, verdict: str
) -> None:
    def alter(capsule: Path) -> None:
        path = capsule / "model-calls.jsonl"
        records = [json.loads(line) for line in path.read_text().splitlines()]
        for record in records:
            if name == "no-cuts":
                del record["extensions"]["io.novafabric.stream_fragments"]
                continue
            for style in record["extensions"]["io.novafabric.stream_fragments"]["argument_styles"]:
                style[2] = "spaced"
        path.write_text("".join(json.dumps(r) + "\n" for r in records))

    score, fidelity = _replay_with_fidelity(corpus, f"{name}-S17", alter)
    assert _stream_bytes(fidelity)[0] is equal
    assert fidelity["verdict"] == verdict, fidelity
    assert score.replay.model_hits == 0 and score.replay.live == _NONE_LIVE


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
