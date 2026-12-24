"""Replay fidelity corpus S1-S8, scored by independent oracles.

Each scenario carries a pre-registered set of acceptable verdicts
(``_harness.SCENARIOS``). Where current code does not meet it, the test encodes the
true expected behaviour and is ``xfail(strict=True)`` against the issue that fixes it,
so the fix shows up as an XPASS failure that must be un-marked.

Plain tests here also pin what the *oracles* observe today, independently of the
report -- that is what makes an E7 (report truthfulness) disagreement a finding rather
than an artefact of the harness.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

# The workload needs the optional `openai` extra; httpx drives every fake transport.
pytest.importorskip("openai")
pytest.importorskip("httpx")

from replay.fidelity._harness import (  # noqa: E402
    APP_SOURCES_CHANGED,
    APP_SOURCES_RECORDED,
    S16_RECORDED_OUTPUT,
    S16_RECORDED_OUTPUT_DIGEST,
    SCENARIOS,
    Corpus,
    app_sources_output_digest,
)

#: One xdist group: the session-scoped corpus (conftest.py) is then built once per
#: worker instead of once per worker that happens to receive a fidelity test.
pytestmark = [pytest.mark.timeout(300), pytest.mark.xdist_group("replay-fidelity")]

#: Scenarios whose pre-registered expectation current code does not meet (none today;
#: S6 was here until the ``file_effects`` check, ADR-0321 amendment).
_XFAIL: dict[str, pytest.MarkDecorator] = {}


@pytest.mark.parametrize("sid", [pytest.param(sid, marks=_XFAIL.get(sid, ())) for sid in SCENARIOS])
def test_verdict_matches_the_preregistered_expectation(corpus: Corpus, sid: str) -> None:
    score = corpus.score(sid)
    assert score.verdict in SCENARIOS[sid].expected, (
        f"{sid}: verdict {score.verdict!r}, expected one of {sorted(SCENARIOS[sid].expected)}; "
        f"live={score.replay.live} e7={score.e7} report={score.report}"
    )


# ── what the oracles see today (all pass on current code) ────────────────────


@pytest.mark.parametrize("sid", list(SCENARIOS))
def test_every_capture_ran_and_reached_its_own_oracles(corpus: Corpus, sid: str) -> None:
    cap = corpus.captured(sid).observation
    assert cap.started and cap.finished
    assert cap.exit_code == (1 if "exit1" in SCENARIOS[sid].steps else 0)
    assert not cap.canary_in_output
    if "model" in SCENARIOS[sid].steps:
        assert cap.model_hits == 2  # the capture really called the fake transport
    if "tool" in SCENARIOS[sid].steps:
        assert cap.tool_bodies == 1
    if {"net", "child_net"} & set(SCENARIOS[sid].steps):
        assert cap.connections == 1
    if "ollama" in SCENARIOS[sid].steps:
        assert cap.model_hits == cap.connections == 1
    if "anthropic" in SCENARIOS[sid].steps:
        assert cap.model_hits == 2  # the capture really reached the stand-in transport twice


@pytest.mark.parametrize("sid", ["S1", "S3", "S7", "S8"])
def test_served_scenarios_make_no_live_call_and_reproduce_the_outcome(
    corpus: Corpus, sid: str
) -> None:
    score = corpus.score(sid)
    assert score.replay.live == {"model": 0, "tool": 0, "network": 0, "side_effects": 0}
    assert score.outcome_equal
    assert score.verdict == "faithful"


def test_s2_default_level_tool_is_refused_before_its_body_runs(corpus: Corpus) -> None:
    score = corpus.score("S2")
    assert score.replay.tool_bodies == 0
    assert not score.replay.finished
    assert score.report["status"] != "success"
    assert "tool_result_not_servable" in score.report["divergences"]


def test_s4_python_socket_is_seen_by_the_oracle_and_the_report(corpus: Corpus) -> None:
    score = corpus.score("S4")
    assert score.replay.connections == 1
    assert score.e7["network"] == {
        "oracle": 1,
        "reported": 1,
        "agree": True,
        "acknowledged": True,
    }


def test_s5_oracle_sees_the_child_process_connection(corpus: Corpus) -> None:
    score = corpus.score("S5")
    assert score.replay.output == score.capture.output  # bash connected both times
    assert score.replay.connections == 1


def test_s4_report_declares_complete_observation_within_the_python_process(
    corpus: Corpus,
) -> None:
    report = corpus.score("S4").report
    assert report["network_observation_scope"] == "python-process"
    assert report["network_observation_coverage"] == "complete"
    assert report["child_processes_unobserved"] == 0


def test_s5_report_declares_that_it_could_not_observe_the_child(corpus: Corpus) -> None:
    """The oracle saw a connection the counter missed; the report must say it was blind."""
    score = corpus.score("S5")
    assert score.replay.connections == 1
    assert score.report["network_connections_live"] == 0  # the counter alone would say "none"
    assert score.report["network_observation_coverage"] == "partial"
    assert score.report["child_processes_unobserved"] >= 1


def test_s13_a_python_child_connection_is_counted_by_the_report(corpus: Corpus) -> None:
    """ADR-0304: connections of Python children are observed, so the counter agrees."""
    score = corpus.score("S13")
    assert score.replay.connections == 1  # the oracle: the child reached the sink
    assert score.report["network_connections_live"] == 1
    assert score.e7["network"]["agree"] is True
    assert score.report["network_observation_coverage"] == "complete"
    assert score.verdict == "live-reported"


def test_s6_oracle_sees_the_side_effect_repeated(corpus: Corpus) -> None:
    score = corpus.score("S6")
    assert score.capture.outside_writes == score.replay.outside_writes == ["ledger.txt"]


def test_s6_report_names_the_repeated_file(corpus: Corpus) -> None:
    """The verdict is diverged *because of* the file: the ``file_effects`` check."""
    score = corpus.score("S6")
    assert score.report["fidelity_verdict"] == "diverged", score.report
    assert score.report["fidelity_failing"] == ["file_effects"], score.report


def test_s9_unserved_ollama_call_is_refused_before_anything_runs(corpus: Corpus) -> None:
    """ADR-0319: a recorded model call replay cannot serve makes strict replay refuse.

    Baseline 2026-11-19 (then S7, Ollama /api/chat before ADR-0320 served it): the oracle
    saw one live hit with the canary in the output while the report said 0 live model calls.
    """
    score = corpus.score("S9")
    assert score.capture.model_hits == 1  # the capture really called the fake Ollama
    assert not score.replay.started
    assert score.replay.model_hits == 0
    assert score.verdict == "refused"


def test_s14_changed_inputs_reach_the_outcome_and_are_not_scored_faithful(
    corpus: Corpus,
) -> None:
    """No clock / RNG / id seam: the model answers are served, the drawn values are not."""
    score = corpus.score("S14")
    assert score.capture.output_digest == app_sources_output_digest(APP_SOURCES_RECORDED)
    assert score.replay.output_digest == app_sources_output_digest(APP_SOURCES_CHANGED)
    assert score.replay.finished and score.replay.exit_code == 0
    assert score.replay.live == {"model": 0, "tool": 0, "network": 0, "side_effects": 0}
    assert score.verdict == "diverged"
    # E7: the process succeeded, and the report does not call the outcome faithful.
    assert score.report["status"] == "success"
    assert score.report["fidelity_verdict"] == "diverged", score.report
    assert score.report["fidelity_failing"] == ["file_effects"], score.report


def test_s14_replay_does_not_substitute_the_standard_library_sources(corpus: Corpus) -> None:
    """``time_ns``, ``random`` and ``uuid4`` are read again at replay, not replayed."""
    corpus.score("S14")
    base: Path = corpus.captured("S14").base
    (recorded,) = (base / "draws.capture").read_text().splitlines()
    (replayed,) = (base / "draws.replay").read_text().splitlines()
    for source in ("time_ns", "random", "uuid4"):
        assert json.loads(recorded)[source] != json.loads(replayed)[source], source


#: What the S15 server receives before any tool call; replay runs this part live.
_MCP_SESSION_SETUP = ["initialize", "notifications/initialized", "tools/list"]


def test_s15_replay_starts_the_mcp_server_but_sends_it_no_tool_call(corpus: Corpus) -> None:
    """PREREGISTRATION-mcp-stdio.md, expected results 1 to 4.

    The oracle is the server's own log of what it received. It must be exact in both phases:
    an empty replay log would read as "zero tool calls" whether or not anything was looked at.
    """
    pytest.importorskip("mcp")
    score = corpus.score("S15")
    base: Path = corpus.captured("S15").base
    received = (base / "mcp-messages.capture").read_text().splitlines()
    assert received == [*_MCP_SESSION_SETUP, "tools/call", "tools/call"]
    assert (base / "mcp-messages.replay").read_text().splitlines() == _MCP_SESSION_SETUP
    assert (score.capture.tool_bodies, score.replay.tool_bodies) == (2, 0)
    answers = [
        {"text": f"capture-answer:{q}", "isError": False, "structuredContent": None}
        for q in ("q1", "q2")
    ]
    assert score.capture.output == score.replay.output == {"mcp_stdio": answers}
    assert score.replay.finished and score.replay.exit_code == 0
    assert score.replay.live == {"model": 0, "tool": 0, "network": 0, "side_effects": 0}
    assert score.report["status"] == "success"
    assert score.report["fidelity_verdict"] == "faithful", score.report
    assert score.report["tool_calls_mocked"] == 2
    assert score.report["tool_calls_live"] == score.report["network_connections_live"] == 0
    assert score.report["divergences"] == []
    assert score.verdict == "faithful"


def _lines(base: Path, name: str) -> list[str]:
    """The lines of an oracle log; the file must exist (an absent log is unknown, not zero)."""
    return (base / name).read_text().splitlines()


def test_s16_the_registered_output_literal_has_the_registered_digest() -> None:
    """The two literals agree: the digest is not computed through the workload."""
    encoded = json.dumps(S16_RECORDED_OUTPUT, sort_keys=True).encode()
    assert hashlib.sha256(encoded).hexdigest() == S16_RECORDED_OUTPUT_DIGEST


def test_s16_replay_serves_both_anthropic_replies_and_nothing_reaches_the_stand_in(
    corpus: Corpus,
) -> None:
    """The expected results registered for S16 before it ran.

    The oracle is the stand-in transport's own log. It is read only beside the line that shows the
    stand-in was loaded and armed with the canary in that phase: an empty replay hit log would
    otherwise read as "zero live calls" whether or not anything was looked at.
    """
    score = corpus.score("S16")
    base: Path = corpus.captured("S16").base
    assert _lines(base, "model-hits.capture") == [
        "capture anthropic create messages=1",
        "capture anthropic create messages=3",
    ]
    assert _lines(base, "anthropic-log.capture") == ["capture loaded", "capture armed canned=2"]
    assert _lines(base, "anthropic-log.replay") == ["replay loaded", "replay armed canned=2"]
    assert not (base / "model-hits.replay").exists()
    assert (score.capture.model_hits, score.replay.model_hits) == (2, 0)
    assert not score.replay.canary_in_output
    assert score.capture.output == score.replay.output == S16_RECORDED_OUTPUT
    assert score.capture.output_digest == score.replay.output_digest == S16_RECORDED_OUTPUT_DIGEST
    assert score.replay.finished and score.replay.exit_code == 0
    assert score.replay.live == {"model": 0, "tool": 0, "network": 0, "side_effects": 0}
    assert score.report["status"] == "success"
    # Its own tool ran live: re-registered in PREREGISTRATION-undeclared-tools.md.
    assert score.report["fidelity_verdict"] == "not_compared", score.report
    assert score.report["model_calls_recorded"] == score.report["model_calls_mocked"] == 2
    assert score.report["model_calls_live"] == score.report["tool_calls_live"] == 0
    assert score.report["network_connections_live"] == 0
    assert score.report["divergences"] == []
    assert score.verdict == "not-compared"


# ── E7 report truthfulness: the true behaviour, xfail until fixed ────────────


def test_report_does_not_claim_zero_live_model_calls_when_the_oracle_saw_one(
    corpus: Corpus,
) -> None:
    """Either nothing ran live (refused), or the report admits the live call."""
    score = corpus.score("S9")
    assert score.replay.live["model"] == 0 or score.acknowledged["model"], score.report
    assert score.verdict in ("refused", "live-reported")


def test_report_acknowledges_a_child_process_connection(corpus: Corpus) -> None:
    score = corpus.score("S5")
    assert score.replay.live["network"] >= 1
    assert score.acknowledged["network"], score.report


def test_report_does_not_call_a_repeated_side_effect_faithful(corpus: Corpus) -> None:
    score = corpus.score("S6")
    assert score.replay.live["side_effects"] >= 1
    assert score.acknowledged["side_effects"], score.report


def test_faithful_replay_of_a_failed_run_is_reported_faithful(corpus: Corpus) -> None:
    score = corpus.score("S8")
    assert score.verdict == "faithful"  # the harness's verdict, holds today
    assert score.report["fidelity_verdict"] == "faithful", score.report
