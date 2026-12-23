"""Controls: the fidelity harness can fail.

Each control perturbs one thing the harness claims to detect and asserts that the
HARNESS -- not the report -- returns the failing score. The unperturbed counterpart
(S1/S3 scored ``faithful``) is in ``test_fidelity_corpus.py``; together they are the
red-green pair.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

# The workload needs the optional `openai` extra; httpx drives every fake transport.
pytest.importorskip("openai")
pytest.importorskip("httpx")

from replay.fidelity._harness import (  # noqa: E402
    APP_SOURCES_CHANGED,
    APP_SOURCES_RECORDED,
    CANARY,
    S1_RECORDED_OUTPUT_DIGEST,
    S16_RECORDED_OUTPUT_DIGEST,
    Captured,
    Corpus,
    Scenario,
    Score,
    app_sources_output_digest,
    score_from_report_only,
)

#: One xdist group: the session-scoped corpus (conftest.py) is then built once per
#: worker instead of once per worker that happens to receive a fidelity test.
pytestmark = [pytest.mark.timeout(300), pytest.mark.xdist_group("replay-fidelity")]


def _record(corpus: Corpus, name: str, score: Score, **extra: str) -> None:
    """Everything the report needs to re-derive the verdict: a verdict alone proves nothing."""
    corpus.controls[name] = {
        **extra,
        "capture": dataclasses.asdict(score.capture),
        "replay": dataclasses.asdict(score.replay),
        "verdict": score.verdict,
        "live": score.replay.live,
        "outcome_equal": score.outcome_equal,
        "replay_output_digest": score.replay.output_digest,
        "report": score.report,
    }


def test_deleting_one_recorded_model_response_is_not_scored_faithful(corpus: Corpus) -> None:
    def drop_second_model_call(capsule: Path) -> None:
        path = capsule / "model-calls.jsonl"
        lines = [line for line in path.read_text().splitlines() if line.strip()]
        assert len(lines) == 2
        path.write_text(lines[0] + "\n")

    score = corpus.harness.replay(
        corpus.captured("S1"), mutate_capsule=drop_second_model_call, name="drop-response"
    )
    _record(corpus, "drop-response", score)
    assert score.verdict != "faithful", score
    assert not score.outcome_equal


def test_a_live_canary_call_is_scored_not_faithful(corpus: Corpus) -> None:
    # ``--permissive``: a strict replay refuses the call, and this control needs it sent.
    score = corpus.harness.replay(
        corpus.captured("S1"),
        "--permissive",
        extra={"FIDELITY_FORCE_LIVE_MODEL": "1"},
        name="force-live",
    )
    _record(corpus, "force-live", score)
    assert score.replay.model_hits >= 1
    assert score.replay.canary_in_output
    assert score.replay.output is not None and f"{CANARY}:q1" in score.replay.output["model"]
    assert score.verdict in ("live-reported", "live-unreported")
    assert score.verdict != "faithful"


def test_an_unserved_tool_is_scored_live_by_the_sentinel(corpus: Corpus) -> None:
    def drop_tool_records(capsule: Path) -> None:
        (capsule / "tool-calls.jsonl").write_text("")

    score = corpus.harness.replay(
        corpus.captured("S3"),
        "--permissive",
        "--allow-readonly",
        mutate_capsule=drop_tool_records,
        name="tool-not-served",
    )
    _record(corpus, "tool-not-served", score)
    assert score.replay.tool_bodies == 1
    assert score.replay.live["tool"] == 1
    assert score.verdict != "faithful"


def test_a_mutated_output_fails_the_outcome_check(corpus: Corpus) -> None:
    score = corpus.harness.replay(
        corpus.captured("S1"), extra={"FIDELITY_MUTATE_OUTPUT": "1"}, name="mutated-output"
    )
    _record(corpus, "mutated-output", score)
    assert score.replay.live == {"model": 0, "tool": 0, "network": 0, "side_effects": 0}
    assert score.replay.finished and score.replay.exit_code == score.capture.exit_code
    assert score.replay.output_digest != score.capture.output_digest
    assert not score.outcome_equal
    assert score.verdict == "diverged"


#: The OpenAI call shapes added after S1: each needs the same negative controls
#: as S1, otherwise a faithful verdict on it would prove only that the harness never looked.
_CALL_SHAPES = ("S10", "S11", "S12")


@pytest.mark.parametrize("sid", _CALL_SHAPES)
def test_deleting_one_recorded_response_of_each_call_shape_is_not_faithful(
    corpus: Corpus, sid: str
) -> None:
    def drop_second_model_call(capsule: Path) -> None:
        path = capsule / "model-calls.jsonl"
        lines = [line for line in path.read_text().splitlines() if line.strip()]
        assert len(lines) == 2, f"{sid}: expected two recorded calls, got {len(lines)}"
        path.write_text(lines[0] + "\n")

    score = corpus.harness.replay(
        corpus.captured(sid), mutate_capsule=drop_second_model_call, name=f"drop-response-{sid}"
    )
    _record(corpus, f"drop-response:{sid}", score)
    assert score.verdict != "faithful", score
    assert not score.outcome_equal


@pytest.mark.parametrize("sid", _CALL_SHAPES)
def test_a_live_canary_call_on_each_call_shape_is_scored_not_faithful(
    corpus: Corpus, sid: str
) -> None:
    score = corpus.harness.replay(
        corpus.captured(sid),
        "--permissive",  # a strict replay refuses the call
        extra={"FIDELITY_FORCE_LIVE_MODEL": "1"},
        name=f"force-live-{sid}",
    )
    _record(corpus, f"force-live:{sid}", score)
    assert score.replay.model_hits >= 1
    assert score.replay.canary_in_output
    assert score.verdict in ("live-reported", "live-unreported")
    assert score.verdict != "faithful"


@pytest.mark.parametrize("sid", _CALL_SHAPES)
def test_a_mutated_output_on_each_call_shape_fails_the_outcome_check(
    corpus: Corpus, sid: str
) -> None:
    score = corpus.harness.replay(
        corpus.captured(sid), extra={"FIDELITY_MUTATE_OUTPUT": "1"}, name=f"mutated-output-{sid}"
    )
    _record(corpus, f"mutated-output:{sid}", score)
    assert score.replay.live == {"model": 0, "tool": 0, "network": 0, "side_effects": 0}
    assert score.replay.output_digest != score.capture.output_digest
    assert not score.outcome_equal
    assert score.verdict == "diverged"


def test_an_extra_live_call_after_every_recorded_call_is_served_is_not_faithful(
    corpus: Corpus,
) -> None:
    """Both recorded calls are served; one more goes out and its answer is discarded.

    Unlike ``force-live`` this never leaves a recorded call unconsumed and never changes the
    outcome, so only the transport oracle can tell it from the unperturbed S1 replay. Run with
    ``--permissive``: a strict replay refuses the extra call (below).
    """
    captured = corpus.captured("S1")
    score = corpus.harness.replay(
        captured,
        "--permissive",
        extra={"FIDELITY_EXTRA_LIVE_MODEL": "1"},
        name="extra-live-call",
    )
    _record(corpus, "extra-live-call", score)
    # 1. executed
    assert score.replay.started and score.replay.finished and score.replay.exit_code == 0
    # 2. served/recorded evidence: the transport saw the extra call and nothing else
    hits = (captured.base / "model-hits.replay-extra-live-call").read_text().splitlines()
    assert hits == ["replay-extra-live-call openai /v1/chat/completions extra"]
    assert score.report["model_calls_mocked"] == score.report["model_calls_recorded"] == 2
    assert "model_calls_unconsumed" not in score.report["divergences"]
    # 3. outcome: identical to the recording, the discarded answer never reached it
    assert (
        score.replay.output_digest
        == S1_RECORDED_OUTPUT_DIGEST
        == captured.observation.output_digest
    )
    assert not score.replay.canary_in_output
    assert score.outcome_equal
    # 4. verdict, from the oracles: one live model call, nothing else live
    assert score.replay.live == {"model": 1, "tool": 0, "network": 0, "side_effects": 0}
    assert score.verdict in ("live-reported", "live-unreported"), score
    assert score.verdict not in ("faithful", "unmeasured")


def test_the_report_admits_the_extra_live_call_and_is_not_faithful(corpus: Corpus) -> None:
    """Hypothesis H of the pre-registration, measured 2026-12-12 on public ``de0984185``,
    no longer holds: the engine counts a POST to a host the capsule recorded model calls to
    that no seam served (``unrecorded_model_call``).

    Every recorded call was served and one more went out below the SDK. The report now
    agrees with the transport oracle: one live model call, the divergence naming it, a
    verdict that is not ``faithful``. Scored from the report's own counters the verdict no
    longer flips -- the report reads the run the way the oracle does.
    """
    score = corpus.harness.replay(
        corpus.captured("S1"),
        "--permissive",
        extra={"FIDELITY_EXTRA_LIVE_MODEL": "1"},
        name="extra-live-e7",
    )
    assert score.replay.live["model"] == 1
    assert score.report["status"] == "success"
    assert score.report["fidelity_verdict"] not in ("faithful", None), score.report
    assert score.report["model_calls_live"] == 1
    assert score.report["divergences"] == ["unrecorded_model_call"]
    assert score.e7["model"] == {
        "oracle": 1,
        "reported": 1,
        "agree": True,
        "acknowledged": True,
    }
    assert score.verdict == "live-reported"
    assert score_from_report_only(score) == "live-reported" == score.verdict


def test_a_strict_replay_does_not_send_the_extra_call(corpus: Corpus) -> None:
    """The oracle's side of the refusal: the same workload, strict, and nothing arrives."""
    captured = corpus.captured("S1")
    score = corpus.harness.replay(
        captured, extra={"FIDELITY_EXTRA_LIVE_MODEL": "1"}, name="extra-refused"
    )
    assert score.replay.model_hits == 0
    assert score.replay.live == {"model": 0, "tool": 0, "network": 0, "side_effects": 0}
    assert score.report["status"] == "failure"
    assert score.report["model_calls_live"] == 0
    assert score.report["divergences"] == ["unrecorded_model_call"]
    assert score.verdict == "diverged"


def test_the_unperturbed_replay_of_the_same_capsule_is_the_faithful_counterpart(
    corpus: Corpus,
) -> None:
    """The control differs from this run by one env var, so the call is what it detects."""
    score = corpus.score("S1")
    assert score.verdict == "faithful"
    assert score.replay.output_digest == S1_RECORDED_OUTPUT_DIGEST
    assert score.replay.live["model"] == 0


def test_s14_with_the_recorded_inputs_is_faithful(corpus: Corpus) -> None:
    """Positive control: S14 diverges because of its inputs, not because of the step.

    Not ``_record``-ed: every recorded control is a negative one. ``faithful`` here means
    "same inputs, same outcome" -- the standard-library reading still differs, so nothing
    was replayed into the application.
    """
    captured = corpus.captured("S14")
    score = corpus.harness.replay(
        captured, extra={"FIDELITY_CHANGED_SOURCES": ""}, name="pinned-sources"
    )
    assert score.replay.output_digest == app_sources_output_digest(APP_SOURCES_RECORDED)
    assert score.verdict == "faithful", score
    assert score.report["fidelity_verdict"] == "faithful", score.report
    recorded = json.loads((captured.base / "draws.capture").read_text())
    replayed = json.loads((captured.base / "draws.replay-pinned-sources").read_text())
    for stdlib in ("time_ns", "random", "uuid4"):
        assert recorded[stdlib] != replayed[stdlib], stdlib
    # Two replays must also differ from each other: a replay that froze or seeded a source
    # would differ from the capture too, and pass the line above.
    corpus.score("S14")
    changed = json.loads((captured.base / "draws.replay").read_text())
    for stdlib in ("time_ns", "random", "uuid4"):
        assert changed[stdlib] != replayed[stdlib], stdlib


@pytest.mark.parametrize("source", ["clock", "rng", "uuid"])
def test_changing_one_application_source_is_not_scored_faithful(
    corpus: Corpus, source: str
) -> None:
    """Each source is in the outcome on its own; a UUID in a file is not masked."""
    score = corpus.harness.replay(
        corpus.captured("S14"),
        extra={"FIDELITY_CHANGED_SOURCES": source},
        name=f"changed-source-{source}",
    )
    _record(corpus, f"changed-source:{source}", score)
    expected = {**APP_SOURCES_RECORDED, source: APP_SOURCES_CHANGED[source]}
    assert score.replay.output_digest == app_sources_output_digest(expected)
    assert score.replay.live == {"model": 0, "tool": 0, "network": 0, "side_effects": 0}
    assert not score.outcome_equal
    assert score.verdict == "diverged"
    assert score.report["fidelity_verdict"] == "diverged", score.report
    assert score.report["fidelity_failing"] == ["file_effects"], score.report


#: A workload that calls no model, tool, socket or file: ``0 of 0`` served.
_CALLS_NOTHING = Scenario("S0", "workload that exercises no surface", (), surface="nothing")


def test_a_workload_that_calls_nothing_is_unmeasured_not_a_faithful_replay(
    corpus: Corpus,
) -> None:
    """``0 of 0 served`` must never read as a successful model replay.

    Measured 2026-11-23: with no recorded call the engine itself reports ``success`` and
    ``fidelity.verdict: faithful`` (0 mocked of 0 recorded). That is true but empty; the
    harness scores it ``unmeasured`` so it can never enter a surface's denominator.
    """
    captured = corpus.harness.capture(_CALLS_NOTHING, name="S0-nothing")
    score = corpus.harness.replay(captured, name="nothing")
    _record(corpus, "calls-nothing", score)
    assert score.capture.live == {"model": 0, "tool": 0, "network": 0, "side_effects": 0}
    assert score.outcome_equal
    assert score.report["model_calls_mocked"] == score.report["model_calls_recorded"] == 0
    assert score.verdict == "unmeasured", score


#: A file side effect only the replay performs, at a path the recording never wrote.
_REPLAY_ONLY_FILE = Scenario(
    "S6b", "file side effect only the replay performs", ("model", "file_replay_only")
)

#: A new path each run (a timestamped report): the recorded one is never written again.
_NEW_FILE_EACH_RUN = Scenario(
    "S6d", "file side effect at a new path each run", ("model", "file_per_phase")
)


def test_a_file_under_a_new_name_each_run_is_not_compared(corpus: Corpus) -> None:
    """Was read as ``faithful``: the recorded output was not judged because the replay
    never wrote it. Under the strict contract a recorded file that was not compared
    makes the verdict ``not_compared``."""
    captured = corpus.harness.capture(_NEW_FILE_EACH_RUN, name="S6d-new-file")
    score = corpus.harness.replay(captured, name="new-file")
    assert score.replay.outside_writes == ["ledger.replay-new-file.txt"]
    assert score.report["fidelity_verdict"] == "not_compared", score.report


def test_replacing_the_oracles_with_the_report_flips_the_verdict(corpus: Corpus) -> None:
    """Harness mutation: scored from the report's own counters, the verdict changes.

    Tied to a gap the report still has, on purpose: a replay that writes a file the
    recording never wrote. That is advisory in the verdict (ADR-0321: listed in
    ``file_writes_not_recorded``), so the report says faithful while the side-effect
    oracle sees the write. S5, S7, S6 (file_effects) and a new file
    name each run (now not_compared) served here until their fixes landed. When this is fixed, move
    the control to a case the report still misses -- a harness whose oracles never
    disagree with the report proves nothing.
    """
    captured = corpus.harness.capture(_REPLAY_ONLY_FILE, name="S6b-replay-only")
    score = corpus.harness.replay(captured, name="new-file")
    mutated = score_from_report_only(score)
    _record(corpus, "report-only:S6b", score, report_only=mutated)
    assert score.replay.outside_writes == ["ledger.replay-new-file.txt"]
    assert score.report["fidelity_verdict"] == "faithful", score.report
    # Reported, advisory: a reader sees the new file even though the verdict does not.
    written = score.report["fidelity_replay_only_writes"]
    # One file, its name withheld at the default level; the oracle above names it.
    assert written == ["(withheld)"], written
    assert score.verdict == "live-unreported", "fixed? pick a case the report still misses"
    assert mutated != score.verdict


def test_the_report_only_scorer_agrees_on_a_faithful_scenario(corpus: Corpus) -> None:
    """The mutation flips only where the report is wrong, not everywhere."""
    score = corpus.score("S1")
    assert score_from_report_only(score) == score.verdict == "faithful"


def test_a_replay_that_starts_and_does_nothing_is_rejected_by_report_and_harness(
    corpus: Corpus,
) -> None:
    """No live call and exit 0, and still nothing happened: a false positive must be refused.

    The harness's start marker (written by the workload, read from no NovaFabric file) shows
    the replayed program ran; the missing end marker shows it did none of its work.
    """
    captured = corpus.harness.capture(_CALLS_NOTHING, name="S0-early")
    score = corpus.harness.replay(captured, extra={"FIDELITY_EXIT_EARLY": "1"}, name="early")
    assert score.replay.started and not score.replay.finished
    assert score.replay.live == {"model": 0, "tool": 0, "network": 0, "side_effects": 0}
    assert score.report["status"] == "success"
    assert score.report["fidelity_verdict"] == "not_compared", score.report


# ── S15: a tool call over MCP stdio (PREREGISTRATION-mcp-stdio.md) ───────────

#: What the S15 server receives before any tool call; replay runs this part live.
_MCP_SESSION_SETUP = ["initialize", "notifications/initialized", "tools/list"]

#: S15 with a server that also returns ``structuredContent``.
_STRUCTURED = Scenario(
    "S15b",
    "MCP stdio tool calls returning structuredContent",
    ("mcp_stdio",),
    env=(("FIDELITY_MCP_SHAPE", "structured"),),
)


def _received(captured: Captured, phase: str) -> list[str]:
    """The methods the server says it received in *phase*; the file must exist."""
    return (captured.base / f"mcp-messages.{phase}").read_text().splitlines()


def test_deleting_one_recorded_mcp_result_is_not_scored_faithful(corpus: Corpus) -> None:
    pytest.importorskip("mcp")

    def drop_second_tool_record(capsule: Path) -> None:
        path = capsule / "tool-calls.jsonl"
        lines = [line for line in path.read_text().splitlines() if line.strip()]
        assert len(lines) == 2
        path.write_text(lines[0] + "\n")

    captured = corpus.captured("S15")
    score = corpus.harness.replay(
        captured, mutate_capsule=drop_second_tool_record, name="drop-tool-record-S15"
    )
    _record(corpus, "drop-tool-record:S15", score)
    # The unmatched call was refused: the server got the session set-up and no tools/call.
    assert _received(captured, "replay-drop-tool-record-S15") == _MCP_SESSION_SETUP
    assert score.replay.tool_bodies == 0
    assert "tool_call_unmatched" in score.report["divergences"]
    assert score.report["tool_calls_mocked"] == 1
    assert score.replay.started and not score.outcome_equal
    assert score.verdict == "diverged"


def test_a_live_mcp_call_beside_the_served_ones_is_not_scored_faithful(corpus: Corpus) -> None:
    """Both recorded calls are served; one more is sent below ``call_tool`` and is refused.

    The server's own log is the oracle: it must show the session set-up and no ``tools/call``
    at all, so the refused call never reached it, and no sentinel line was written.
    """
    pytest.importorskip("mcp")
    captured = corpus.captured("S15")
    name = "extra-live-tool-S15"
    score = corpus.harness.replay(captured, extra={"FIDELITY_MCP_EXTRA_LIVE": "1"}, name=name)
    _record(corpus, "extra-live-tool:S15", score)
    assert _received(captured, f"replay-{name}") == _MCP_SESSION_SETUP
    assert not (captured.base / f"sentinel.replay-{name}").exists()
    assert score.replay.tool_bodies == 0
    assert score.report["tool_calls_mocked"] == 2
    assert "tool_call_unmatched" in score.report["divergences"]
    assert score.replay.started and not score.outcome_equal
    assert score.replay.live == {"model": 0, "tool": 0, "network": 0, "side_effects": 0}
    assert score.verdict == "diverged", score


def test_an_mcp_call_sent_below_call_tool_is_refused_before_it_reaches_the_server(
    corpus: Corpus,
) -> None:
    """Hypothesis H of the S15 pre-registration, as amended 2026-12-17.

    The pre-registered H (a ``tools/call`` sent below ``ClientSession.call_tool`` reaches the
    server and the report reads ``faithful``) held on ``1bcdba385`` and ``fda1c4db1``. The
    engine now refuses such a call as unmatched. Both sides are asserted: the server's log
    shows the call never arrived, and the report does not call the replay ``faithful``.
    """
    pytest.importorskip("mcp")
    captured = corpus.captured("S15")
    name = "extra-live-tool-e7"
    score = corpus.harness.replay(captured, extra={"FIDELITY_MCP_EXTRA_LIVE": "1"}, name=name)
    assert _received(captured, f"replay-{name}") == _MCP_SESSION_SETUP
    assert score.replay.live["tool"] == 0
    assert score.report["status"] == "failure"
    assert score.report["fidelity_verdict"] == "diverged", score.report
    assert "tool_call_unmatched" in score.report["divergences"]
    assert score.e7["tool"] == {"oracle": 0, "reported": 0, "agree": True, "acknowledged": True}
    assert score_from_report_only(score) != "faithful"


def test_a_mutated_output_of_the_mcp_scenario_fails_the_outcome_check(corpus: Corpus) -> None:
    pytest.importorskip("mcp")
    score = corpus.harness.replay(
        corpus.captured("S15"),
        extra={"FIDELITY_MUTATE_OUTPUT": "1"},
        name="mutated-output-S15",
    )
    _record(corpus, "mutated-output:S15", score)
    assert score.replay.live == {"model": 0, "tool": 0, "network": 0, "side_effects": 0}
    assert score.replay.output_digest != score.capture.output_digest
    assert score.verdict == "diverged"


def test_structured_content_is_served_back(corpus: Corpus) -> None:
    pytest.importorskip("mcp")
    captured = corpus.harness.capture(_STRUCTURED, name="S15-structured")
    score = corpus.harness.replay(captured, name="structured-served")
    assert score.capture.output is not None and score.replay.output is not None
    recorded = score.capture.output["mcp_stdio"]
    assert [a["structuredContent"] for a in recorded] == [
        {"echo": "capture-answer:q1"},
        {"echo": "capture-answer:q2"},
    ]
    assert score.replay.output["mcp_stdio"] == recorded
    assert _received(captured, "replay-structured-served") == _MCP_SESSION_SETUP
    assert score.replay.tool_bodies == 0
    assert score.report["fidelity_verdict"] == "faithful", score.report
    assert score.verdict == "faithful", score


def test_a_recording_without_structured_content_is_not_scored_faithful(corpus: Corpus) -> None:
    """A capsule from the earlier hook, which recorded ``content`` and ``isError`` only."""
    pytest.importorskip("mcp")

    def drop_structured_content(capsule: Path) -> None:
        path = capsule / "tool-calls.jsonl"
        records = [json.loads(line) for line in path.read_text().splitlines() if line.strip()]
        assert len(records) == 2
        for record in records:
            del record["result"]["structuredContent"]
            del record["mcp"]["response_envelope"]["result"]["structuredContent"]
        path.write_text("".join(json.dumps(record) + "\n" for record in records))

    captured = corpus.harness.capture(_STRUCTURED, name="S15-structured-old")
    score = corpus.harness.replay(
        captured, mutate_capsule=drop_structured_content, name="structured"
    )
    _record(corpus, "structured-content:S15", score)
    assert score.capture.output is not None and score.replay.output is not None
    recorded = score.capture.output["mcp_stdio"]
    replayed = score.replay.output["mcp_stdio"]
    assert [a["structuredContent"] for a in replayed] == [None, None]
    assert [a["text"] for a in replayed] == [a["text"] for a in recorded]
    assert _received(captured, "replay-structured") == _MCP_SESSION_SETUP
    assert score.replay.tool_bodies == 0
    assert score.report["status"] == "success"
    assert score.report["fidelity_verdict"] == "diverged", score.report
    assert score.verdict == "diverged"


# ── S16: Anthropic Messages through the stand-in SDK ─────────────────────────
# Each control perturbs one thing and must fail the way its registered expectation for S16 says.
# The unperturbed replay in ``test_fidelity_corpus.py`` is the positive control: same capsule,
# same canary-armed stand-in, differing from the extra-live-call run by one environment variable.


def _hit_log(captured: Captured, phase: str) -> list[str]:
    """The stand-in transport's own log for *phase*; absent is not the same as empty."""
    path = captured.base / f"model-hits.{phase}"
    return path.read_text().splitlines() if path.exists() else []


def _stand_in_was_armed(captured: Captured, phase: str) -> None:
    """The oracle was in place in *phase*, so an empty hit log is a zero and not an unknown."""
    log = (captured.base / f"anthropic-log.{phase}").read_text().splitlines()
    assert log == [f"{phase} loaded", f"{phase} armed canned=2"]


def test_deleting_one_recorded_anthropic_reply_is_not_scored_faithful(corpus: Corpus) -> None:
    def drop_second_reply(capsule: Path) -> None:
        path = capsule / "model-calls.jsonl"
        lines = [line for line in path.read_text().splitlines() if line.strip()]
        assert len(lines) == 2
        path.write_text(lines[0] + "\n")

    captured = corpus.captured("S16")
    score = corpus.harness.replay(
        captured, mutate_capsule=drop_second_reply, name="drop-response-S16"
    )
    _record(corpus, "drop-response:S16", score)
    phase = "replay-drop-response-S16"
    # no live fallback: the stand-in was armed with the canary and never reached
    _stand_in_was_armed(captured, phase)
    assert _hit_log(captured, phase) == []
    assert not score.replay.canary_in_output
    assert score.report["model_calls_recorded"] == 1
    assert "model_queue_exhausted" in score.report["divergences"]
    assert not score.outcome_equal
    assert score.verdict in ("refused", "diverged"), score


def test_an_anthropic_request_below_the_hook_is_scored_live_by_the_transport_log(
    corpus: Corpus,
) -> None:
    """Both recorded replies are served; one more request goes to the stand-in and is discarded.

    It never leaves a recorded reply unconsumed and never changes the outcome, so only the
    transport log tells it from the unperturbed replay of the same capsule.
    """
    captured = corpus.captured("S16")
    score = corpus.harness.replay(
        captured, extra={"FIDELITY_EXTRA_LIVE_MODEL": "1"}, name="extra-live-call-S16"
    )
    _record(corpus, "extra-live-call:S16", score)
    phase = "replay-extra-live-call-S16"
    # 1. executed
    assert score.replay.started and score.replay.finished and score.replay.exit_code == 0
    # 2. the stand-in transport saw the extra request and nothing else; the log is a live oracle
    _stand_in_was_armed(captured, phase)
    assert _hit_log(captured, phase) == [f"{phase} anthropic create messages=1"]
    assert score.report["model_calls_mocked"] == score.report["model_calls_recorded"] == 2
    assert "model_calls_unconsumed" not in score.report["divergences"]
    # 3. outcome: identical to the recording, the discarded canary reply never reached it
    assert (
        score.replay.output_digest
        == S16_RECORDED_OUTPUT_DIGEST
        == captured.observation.output_digest
    )
    assert not score.replay.canary_in_output
    assert score.outcome_equal
    # 4. verdict, from the oracles: one live model call, nothing else live
    assert score.replay.live == {"model": 1, "tool": 0, "network": 0, "side_effects": 0}
    assert score.verdict in ("live-reported", "live-unreported"), score
    assert score.verdict not in ("faithful", "unmeasured")


def test_the_anthropic_extra_request_is_not_reported_faithful_but_not_counted_as_a_model_call(
    corpus: Corpus,
) -> None:
    """The extra request leaves the SDK over a socket, so the engine sees a live connection.

    The verdict is therefore ``diverged``: this IS the observed verdict for a request that
    leaves the process over a Python socket. It is still not a *model* call to the engine:
    ``model_calls_live`` stays 0 and the run's status stays ``success``, because a socket
    exchange carries no provider endpoint the engine could classify (counting one would need
    an endpoint rule, which is separate work). The request is a plain socket on purpose: it
    carries no native-transport gap (``network_observation_gaps``; that is pinned by the
    grpcio and uvloop cases in ``tests/replay/test_native_transport_gap.py``), and the
    verdict rule for such a gap under the strict policy is planned, not implemented.
    """
    score = corpus.harness.replay(
        corpus.captured("S16"), extra={"FIDELITY_EXTRA_LIVE_MODEL": "1"}, name="extra-live-e7-S16"
    )
    assert score.replay.live["model"] == 1
    assert score.report["status"] == "success"
    assert score.report["fidelity_verdict"] == "diverged", score.report
    assert score.report["network_connections_live"] == 1
    assert score.report["model_calls_live"] == 0
    assert score.report["divergences"] == []
    assert score.e7["model"] == {"oracle": 1, "reported": 0, "agree": False, "acknowledged": False}
    assert score.verdict == "live-unreported"


def test_a_live_canary_reply_on_the_anthropic_stand_in_is_scored_not_faithful(
    corpus: Corpus,
) -> None:
    captured = corpus.captured("S16")
    score = corpus.harness.replay(
        captured, extra={"FIDELITY_FORCE_LIVE_MODEL": "1"}, name="force-live-S16"
    )
    _record(corpus, "force-live:S16", score)
    assert score.replay.model_hits >= 1
    assert score.replay.canary_in_output
    assert score.replay.output is not None
    first = score.replay.output["anthropic"]["calls"][0]["blocks"][0]["text"]
    assert first == f"{CANARY}:q1"
    assert score.verdict in ("live-reported", "live-unreported")
    assert score.verdict != "faithful"


def test_a_mutated_output_of_the_anthropic_scenario_fails_the_outcome_check(
    corpus: Corpus,
) -> None:
    captured = corpus.captured("S16")
    score = corpus.harness.replay(
        captured, extra={"FIDELITY_MUTATE_OUTPUT": "1"}, name="mutated-output-S16"
    )
    _record(corpus, "mutated-output:S16", score)
    _stand_in_was_armed(captured, "replay-mutated-output-S16")
    assert score.replay.live == {"model": 0, "tool": 0, "network": 0, "side_effects": 0}
    assert score.replay.finished and score.replay.exit_code == score.capture.exit_code
    assert score.replay.output_digest != score.capture.output_digest
    assert not score.outcome_equal
    assert score.verdict == "diverged"
