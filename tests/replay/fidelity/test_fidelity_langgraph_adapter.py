"""S25: a LangGraph run captured by the native ``wrap()`` adapter, no ``nova capture``.

Registered in ``PREREGISTRATION-langgraph-adapter.md``. The adapter records no process output, so
the engine says ``not_compared`` and the harness must not count the run as faithful, although its
own oracles see the recorded outcome reproduced with nothing live.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml

pytest.importorskip("langchain_core")
pytest.importorskip("langgraph")
pytest.importorskip("openai")
pytest.importorskip("httpx")

from replay.fidelity._harness import (  # noqa: E402
    S25_RECORDED_OUTPUT,
    Corpus,
    PhaseObservation,
    Score,
    classify,
)
from replay.fidelity.test_fidelity_controls import _record  # noqa: E402

pytestmark = [pytest.mark.timeout(300), pytest.mark.xdist_group("replay-fidelity")]

_NONE_LIVE = {"model": 0, "tool": 0, "network": 0, "side_effects": 0}


def _replay(corpus: Corpus, name: str, **kwargs: Any) -> tuple[Score, dict[str, Any]]:
    """One more replay of the S25 capsule, with the engine's own result beside the score."""
    captured = corpus.captured("S25")
    replays = captured.base / "replays"
    before = set(replays.iterdir())
    score = corpus.harness.replay(captured, name=name, **kwargs)
    (new,) = set(replays.iterdir()) - before
    return score, yaml.safe_load((new / "replay_result.yaml").read_text())


def _control(corpus: Corpus, control: str, **kwargs: Any) -> tuple[Score, dict[str, Any]]:
    return _replay(corpus, control.replace(":", "-"), **kwargs)


def _edit_manifest(edit: Callable[[dict[str, Any]], None]) -> Callable[[Path], None]:
    def mutate(capsule: Path) -> None:
        path = capsule / "capsule.yaml"
        manifest = yaml.safe_load(path.read_text())
        edit(manifest)
        path.write_text(yaml.safe_dump(manifest))

    return mutate


def test_s25_the_adapter_writes_the_capsule_itself(corpus: Corpus) -> None:
    captured = corpus.captured("S25")
    manifest = yaml.safe_load((captured.capsule / "capsule.yaml").read_text())
    assert manifest["command"] == ["@langgraph:fidelity"]
    assert manifest["facets"]["process_invocation"]["entry"] == "agent.py"
    assert captured.observation.model_hits == 2
    assert captured.observation.tool_bodies == 1


def test_s25_replay_reproduces_the_registered_run_and_is_not_counted_faithful(
    corpus: Corpus,
) -> None:
    captured = corpus.captured("S25")
    score, result = _replay(corpus, "checks-S25")
    assert captured.observation.output == score.replay.output == S25_RECORDED_OUTPUT
    assert score.replay.live == _NONE_LIVE
    assert score.outcome_equal
    assert score.report["status"] == "success"
    assert score.report["model_calls_mocked"] == 2
    assert score.report["tool_calls_mocked"] == 1
    assert score.report["model_calls_live"] == score.report["tool_calls_live"] == 0
    assert score.report["fidelity_verdict"] == "not_compared", score.report
    checks = {c["name"]: c["equal"] for c in result["fidelity"]["checks"]}
    assert checks["stdout_sha256"] is None
    assert checks["model_call_sequence"] is checks["tool_call_sequence"] is True
    assert corpus.score("S25").verdict == "not-compared"


@pytest.mark.parametrize(
    ("engine", "live", "expected"),
    [
        ("not_compared", 0, "not-compared"),
        ("faithful", 0, "faithful"),
        # The report can only move a run down: it never hides what an oracle saw.
        ("not_compared", 1, "live-unreported"),
    ],
)
def test_an_engine_not_compared_is_never_scored_faithful(
    engine: str, live: int, expected: str
) -> None:
    def seen(hits: int) -> PhaseObservation:
        return PhaseObservation(True, True, 0, "d" * 64, {}, hits, False, 0, 0, [], 0.1)

    report = {"status": "success", "divergences": [], "fidelity_verdict": engine}
    verdict, _, _ = classify(seen(2), seen(live), report, claims=("model",))
    assert verdict == expected


def test_s25_a_recording_without_the_second_reply_is_not_reproduced(corpus: Corpus) -> None:
    def drop_second(capsule: Path) -> None:
        path = capsule / "model-calls.jsonl"
        path.write_text(path.read_text().splitlines()[0] + "\n")

    score, _ = _control(corpus, "drop-response:S25", mutate_capsule=drop_second)
    _record(corpus, "drop-response:S25", score)
    assert score.verdict == "diverged"
    assert score.replay.live == _NONE_LIVE


def test_s25_a_call_around_the_sdk_reaches_the_transport_and_is_seen(corpus: Corpus) -> None:
    score, _ = _control(corpus, "force-live:S25", extra={"FIDELITY_FORCE_LIVE_MODEL": "1"})
    _record(corpus, "force-live:S25", score)
    assert score.replay.model_hits == 1
    assert score.verdict in {"live-reported", "live-unreported"}, score.verdict


def test_s25_a_tool_body_run_around_the_graph_is_seen(corpus: Corpus) -> None:
    score, _ = _control(corpus, "tool-live:S25", extra={"FIDELITY_FORCE_LIVE_TOOL": "1"})
    _record(corpus, "tool-live:S25", score)
    assert score.replay.tool_bodies == 1
    assert score.verdict in {"live-reported", "live-unreported"}, score.verdict


def test_s25_a_mutated_output_fails_the_outcome_check(corpus: Corpus) -> None:
    score, _ = _control(corpus, "mutated-output:S25", extra={"FIDELITY_MUTATE_OUTPUT": "1"})
    _record(corpus, "mutated-output:S25", score)
    assert score.replay.live == _NONE_LIVE
    assert score.verdict == "diverged"


def test_s25_without_the_recorded_invocation_nothing_runs(corpus: Corpus) -> None:
    score, result = _control(
        corpus, "facet-removed:S25", mutate_capsule=_edit_manifest(lambda m: m.pop("facets"))
    )
    _record(corpus, "facet-removed:S25", score)
    assert score.verdict == "refused"
    assert not score.replay.started
    assert result["error"]["type"] == "CapsuleNotReplayable"


def test_s25_an_entry_script_edited_after_capture_is_refused(corpus: Corpus) -> None:
    script = corpus.captured("S25").base / "work" / "agent.py"
    original = script.read_text()
    script.write_text(original + "\n# edited\n")
    try:
        score, result = _control(corpus, "entry-changed:S25")
    finally:
        script.write_text(original)
    _record(corpus, "entry-changed:S25", score)
    assert score.verdict == "refused"
    assert not score.replay.started
    assert result["error"]["guard"] == "entry_changed"


def test_s25_a_second_adapter_run_in_the_replayed_process_diverges(corpus: Corpus) -> None:
    score, _ = _control(corpus, "second-run:S25", extra={"FIDELITY_ADAPTER_RUNS_COUNT": "2"})
    _record(corpus, "second-run:S25", score)
    assert score.verdict == "diverged"
    assert "adapter_run_count_mismatch" in score.report["divergences"]
    assert score.replay.live == _NONE_LIVE
