"""S26: a Google ADK run with one function tool, scored by its own transport and tool body.

Registered in ``PREREGISTRATION-google-adk.md``. The corpus test scores the verdict; these pin
the registered observations and that each oracle can fail.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("google.adk")
pytest.importorskip("openai")

from replay.fidelity._harness import (  # noqa: E402
    S26_CAPTURE_HITS,
    S26_CAPTURE_SENTINEL,
    S26_RECORDED_OUTPUT,
    Corpus,
    Score,
)
from replay.fidelity.test_fidelity_controls import _record  # noqa: E402

pytestmark = [pytest.mark.timeout(300), pytest.mark.xdist_group("replay-fidelity")]

_NONE_LIVE = {"model": 0, "tool": 0, "network": 0, "side_effects": 0}


def _control(corpus: Corpus, control: str, **kwargs: Any) -> Score:
    return corpus.harness.replay(
        corpus.captured("S26"), name=control.replace(":", "-"), **kwargs
    )


def test_s26_the_registered_run_is_captured_and_reproduced_with_nothing_live(
    corpus: Corpus,
) -> None:
    captured, score = corpus.captured("S26"), corpus.score("S26")
    base = captured.base
    assert (base / "model-hits.capture").read_text().splitlines() == S26_CAPTURE_HITS
    assert (base / "sentinel.capture").read_text().splitlines() == S26_CAPTURE_SENTINEL
    assert captured.observation.output == S26_RECORDED_OUTPUT
    # Absent logs mean "nothing reached them" only because the run itself finished.
    assert score.replay.started and score.replay.finished and score.replay.exit_code == 0
    assert not (base / "model-hits.replay").exists()
    assert not (base / "sentinel.replay").exists()
    assert score.replay.live == _NONE_LIVE
    assert score.replay.output == S26_RECORDED_OUTPUT
    assert score.report["status"] == "success"
    assert score.report["fidelity_verdict"] == "faithful", score.report
    assert score.report["model_calls_mocked"] == 2
    assert score.report["tool_calls_mocked"] == 1
    assert score.report["model_calls_live"] == score.report["tool_calls_live"] == 0
    assert score.report["divergences"] == []


def test_s26_a_recording_without_the_second_reply_is_not_reproduced(corpus: Corpus) -> None:
    def drop_second(capsule: Path) -> None:
        path = capsule / "model-calls.jsonl"
        path.write_text(path.read_text().splitlines()[0] + "\n")

    score = _control(corpus, "drop-response:S26", mutate_capsule=drop_second)
    _record(corpus, "drop-response:S26", score)
    assert score.verdict == "diverged"
    assert score.replay.live == _NONE_LIVE


def test_s26_a_call_around_the_sdk_reaches_the_transport_and_is_seen(corpus: Corpus) -> None:
    score = _control(corpus, "force-live:S26", extra={"FIDELITY_FORCE_LIVE_MODEL": "1"})
    _record(corpus, "force-live:S26", score)
    assert score.replay.model_hits == 1
    assert score.verdict in {"live-reported", "live-unreported"}, score.verdict


def test_s26_without_the_plugin_adk_runs_the_tool_and_only_the_sentinel_tells(
    corpus: Corpus,
) -> None:
    score = _control(corpus, "tool-live:S26", extra={"FIDELITY_FORCE_LIVE_TOOL": "1"})
    _record(corpus, "tool-live:S26", score)
    log = corpus.captured("S26").base / "sentinel.replay-tool-live-S26"
    assert log.read_text().splitlines() == ["replay-tool-live-S26 double 21"]
    assert score.replay.output == S26_RECORDED_OUTPUT  # the output alone looks served
    assert score.verdict in {"live-reported", "live-unreported"}, score.verdict


def test_s26_a_tool_call_without_its_record_is_refused_before_the_body(corpus: Corpus) -> None:
    def drop_tool(capsule: Path) -> None:
        (capsule / "tool-calls.jsonl").write_text("")

    score = _control(corpus, "drop-tool-record:S26", mutate_capsule=drop_tool)
    _record(corpus, "drop-tool-record:S26", score)
    assert score.verdict == "diverged"
    assert "tool_call_unmatched" in score.report["divergences"]
    assert score.replay.live == _NONE_LIVE


def test_s26_a_mutated_output_fails_the_outcome_check(corpus: Corpus) -> None:
    score = _control(corpus, "mutated-output:S26", extra={"FIDELITY_MUTATE_OUTPUT": "1"})
    _record(corpus, "mutated-output:S26", score)
    assert score.replay.live == _NONE_LIVE
    assert score.verdict == "diverged"
