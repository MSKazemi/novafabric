"""S21: an OpenAI Agents SDK run with one function tool, scored against a loopback server.

Registered in ``PREREGISTRATION-openai-agents.md``. The corpus test scores the verdict; these
pin the registered output, the registered limitations and that the oracle can fail.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

pytest.importorskip("agents")

from replay.fidelity._harness import S21_RECORDED_OUTPUT, Corpus  # noqa: E402
from replay.fidelity.test_fidelity_controls import _record  # noqa: E402

pytestmark = [pytest.mark.timeout(300), pytest.mark.xdist_group("replay-fidelity")]

_NONE_LIVE = {"model": 0, "tool": 0, "network": 0, "side_effects": 0}


def test_s21_capture_and_replay_write_the_registered_run(corpus: Corpus) -> None:
    captured, score = corpus.captured("S21"), corpus.score("S21")
    assert captured.observation.model_hits == 2
    assert captured.observation.tool_bodies == 1
    assert captured.observation.output == S21_RECORDED_OUTPUT
    assert score.replay.output == S21_RECORDED_OUTPUT
    assert score.replay.live == _NONE_LIVE
    assert score.report["model_calls_mocked"] == 2
    assert score.report["tool_calls_mocked"] == 1
    assert score.report["model_calls_live"] == score.report["tool_calls_live"] == 0
    for name in ("model-calls.jsonl", "tool-calls.jsonl"):
        records = (captured.capsule / name).read_text().splitlines()
        assert len(records) == (2 if name == "model-calls.jsonl" else 1), name


def test_s21_replay_rebuilds_item_ids_argument_string_and_token_details(corpus: Corpus) -> None:
    """The registered limitations: none of the three is reproduced."""
    captured = corpus.captured("S21")
    corpus.score("S21")
    logs = {
        phase: json.loads((captured.base / f"shape-log.{phase}").read_text())
        for phase in ("capture", "replay")
    }
    assert logs["capture"] == {
        "item_ids": ["msg_fid_1", "fc_fid_1", "msg_fid_2"],
        "arguments": ['{"x":21}'],
        "cached_tokens": 6,
        "reasoning_tokens": 4,
    }
    assert logs["replay"] == {
        "item_ids": ["msg_resp_fid_1", "fc_call_fid_1", "msg_resp_fid_2"],
        "arguments": ['{"x": 21}'],
        "cached_tokens": 0,
        "reasoning_tokens": 0,
    }


def test_s21_a_recording_without_the_second_reply_is_not_faithful(corpus: Corpus) -> None:
    def drop_second(capsule: Path) -> None:
        path = capsule / "model-calls.jsonl"
        path.write_text(path.read_text().splitlines()[0] + "\n")

    score = corpus.harness.replay(
        corpus.captured("S21"), mutate_capsule=drop_second, name="drop-response-S21"
    )
    _record(corpus, "drop-response:S21", score)
    assert score.verdict == "diverged"
    assert score.replay.live == _NONE_LIVE


def test_s21_a_call_around_the_sdk_reaches_the_server_and_is_seen(corpus: Corpus) -> None:
    score = corpus.harness.replay(
        corpus.captured("S21"), extra={"FIDELITY_FORCE_LIVE_MODEL": "1"}, name="force-live-S21"
    )
    _record(corpus, "force-live:S21", score)
    assert score.replay.model_hits == 1
    assert score.verdict in {"live-reported", "live-unreported"}, score.verdict


def test_s21_a_mutated_output_fails_the_outcome_check(corpus: Corpus) -> None:
    score = corpus.harness.replay(
        corpus.captured("S21"), extra={"FIDELITY_MUTATE_OUTPUT": "1"}, name="mutated-output-S21"
    )
    _record(corpus, "mutated-output:S21", score)
    assert score.replay.live == _NONE_LIVE
    assert score.verdict == "diverged"
