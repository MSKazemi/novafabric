"""Weak or self-contradicting evidence is not accepted (issue #59).

Every case starts from a complete baseline the report accepts, breaks one thing, and asserts
the reason the report then gives -- so a check that is removed takes its own case down with
it. Zero observed calls does not prove zero actual calls, and a missing observation is never
a pass. Synthetic records only: no capture, no network.
"""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from replay.fidelity import _report
from replay.fidelity._checks import control_claims
from replay.fidelity._harness import CANARY, SCENARIOS
from replay.fidelity.test_fidelity_report import (
    _complete_baseline,
    _good_provenance,
    _rescored,
)

Record = dict[str, Any]
Mutation = Callable[[Record], object]


def _broken(where: str, name: str, mutate: Mutation, **over: Any) -> Record:
    """A complete, accepted baseline with one record of *where* changed by *mutate*."""
    baseline = copy.deepcopy(_complete_baseline(**over))
    assert _report.build([baseline])["ok"], "the baseline must be accepted before it is broken"
    mutate(baseline[where][name])
    return baseline


def _set(path: str, value: Any) -> Mutation:
    def mutate(record: Record) -> None:
        *parents, leaf = path.split(".")
        for key in parents:
            record = record[key]
        record[leaf] = value

    return mutate


def _drop(path: str) -> Mutation:
    def mutate(record: Record) -> None:
        *parents, leaf = path.split(".")
        for key in parents:
            record = record[key]
        del record[leaf]

    return mutate


def _both(*mutations: Mutation) -> Mutation:
    def mutate(record: Record) -> None:
        for one in mutations:
            one(record)

    return mutate


# ── a scenario record that is not well formed is unusable input ───────────────


@pytest.mark.parametrize(
    ("mutate", "reason"),
    [
        (_set("report", None), "report"),
        (_set("report", {}), "report.status"),
        (_drop("report.model_calls_live"), "report.model_calls_live"),
        (_set("report.model_calls_live", "0"), "report.model_calls_live"),
        (_set("report.divergences", None), "report.divergences"),
        (_set("expected", []), "expected"),
        (_set("verdict", "banana"), "verdict"),
        (_set("outcome_equal", "true"), "outcome_equal"),
        (_set("sid", "S99"), "sid"),
        (_set("replay.started", "false"), "replay.started"),
        (_drop("replay.exit_code"), "replay"),
        (_set("replay.extra", 1), "replay"),
        (_set("capture.model_hits", -1), "capture.model_hits"),
        (_set("capture.model_hits", True), "capture.model_hits"),
        (_set("replay.outside_writes", "x"), "replay.outside_writes"),
        (_set("replay.wall_s", float("nan")), "replay.wall_s"),
        (_set("live.model", None), "live"),
        (_set("acknowledged.model", "yes"), "acknowledged"),
        (_set("e7", None), "e7"),
        (_set("report.divergences", [1]), "report.divergences"),
        (_drop("live.tool"), "live"),
        (_set("expected", {"faithful": 1}), "expected"),
        (_set("expected", ["faithful", "banana"]), "expected"),
        (_set("acknowledged", None), "acknowledged"),
        (_drop("acknowledged.tool"), "acknowledged"),
        (_set("replay.outside_writes", [1]), "replay.outside_writes"),
        (_set("replay.wall_s", float("inf")), "replay.wall_s"),
        (_set("replay.wall_s", -1.0), "replay.wall_s"),
    ],
)
def test_a_malformed_scenario_record_is_refused(mutate: Mutation, reason: str) -> None:
    baseline = _broken("scenarios", "S1", mutate)
    with pytest.raises(_report.EvidenceError, match=rf"S1: {reason}"):
        _report.build([baseline])


def test_a_scenario_that_is_not_an_object_is_refused() -> None:
    with pytest.raises(_report.EvidenceError, match="S1: not an object"):
        _report.build([_complete_baseline() | {"scenarios": {"S1": []}}])


def test_controls_that_are_not_an_object_are_refused() -> None:
    with pytest.raises(_report.EvidenceError, match="controls"):
        _report.build([_complete_baseline(controls=[])])


# ── a well-formed record that contradicts itself is not accepted ─────────────

_UNSERVED = {"status": "failure", "exit_code": 1}


@pytest.mark.parametrize(
    ("sid", "mutate", "reason"),
    [
        # markers and return code
        ("S1", _set("replay.finished", False), "end marker and return code disagree"),
        (
            "S9",
            _both(_set("replay.finished", True), _set("replay.exit_code", 0)),
            "finished without a start marker",
        ),
        ("S9", _set("replay.output_digest", "a" * 64), "output without a start marker"),
        ("S2", _set("replay.output", {}), "output without its digest"),
        ("S2", _set("replay.canary_in_output", True), "output without its digest"),
        ("S1", _set("capture.started", False), "capture did not start and finish"),
        ("S1", _set("capture.canary_in_output", True), "canary in the capture output"),
        # the recorded verdict must be the one the observations give
        ("S1", _set("replay.model_hits", 5), "recorded verdict 'faithful'"),
        (
            "S9",
            _both(
                _set("replay.started", True),
                _set("replay.finished", True),
                _set("replay.exit_code", 1),
            ),
            "recorded verdict 'refused'",
        ),
        ("S2", _set("report.divergences", []), "recorded verdict 'refused-mid-run'"),
        ("S4", _set("replay.connections", 0), "recorded verdict 'live-reported'"),
        ("S14", _set("replay.started", False), "output without a start marker"),
        # stored derived fields
        ("S1", _set("outcome_equal", False), "stored outcome_equal"),
        ("S4", _set("live.network", 0), "stored live"),
        ("S4", _set("acknowledged.network", False), "stored acknowledged"),
        ("S1", _set("e7", {}), "stored e7"),
        # a claim the capture never exercised measured nothing, whatever the verdict
        ("S9", _set("capture.model_hits", 0), "capture never saw the claimed model"),
        # faithful, against the engine's own report
        (
            "S1",
            _both(
                _set("capture.output_digest", None),
                _set("capture.output", None),
                _set("replay.output_digest", None),
                _set("replay.output", None),
            ),
            "faithful without a recorded output",
        ),
        ("S1", _set("report.status", "failure"), "faithful, yet the report's outcome"),
        ("S1", _set("report.exit_code", 1), "faithful, yet the report's outcome"),
        ("S1", _set("report.model_calls_live", 2), "faithful, yet model_calls_live"),
        ("S1", _set("report.model_calls_live", None), "faithful, yet model_calls_live"),
        ("S1", _set("report.tool_calls_live", 1), "faithful, yet tool_calls_live"),
        ("S1", _set("report.network_connections_live", 1), "yet network_connections_live"),
        ("S1", _set("report.fidelity_verdict", "diverged"), "report's fidelity verdict"),
        ("S1", _set("report.divergences", ["model_calls_unconsumed"]), "names divergences"),
        ("S1", _set("report.model_calls_mocked", 0), "model calls served"),
        (
            "S1",
            _both(_set("report.model_calls_mocked", 1), _set("report.model_calls_recorded", 1)),
            "model calls served",
        ),
        ("S1", _set("report.model_calls_mocked", None), "model calls served"),
        ("S3", _set("report.tool_calls_mocked", 0), "tool calls served"),
        ("S3", _set("report.tool_calls_mocked", None), "tool calls served"),
        ("S1", _set("report.model_calls_mocked", 3), "model calls served"),
        (
            "S1",
            _both(
                _set("report.model_calls_mocked", None),
                _set("report.model_calls_recorded", None),
            ),
            "model calls served",
        ),
        (
            "S1",
            _both(_set("capture.finished", False), _set("capture.exit_code", None)),
            "capture did not start and finish",
        ),
        # a refusal that served something, or counted something live, is not one
        ("S9", _set("report.model_calls_mocked", 1), "refused, yet model_calls_mocked"),
        ("S9", _set("report.tool_calls_live", 1), "refused, yet tool_calls_live"),
        ("S2", _set("report.model_calls_live", 1), "refused-mid-run, yet model_calls_live"),
    ],
)
def test_contradicting_evidence_is_not_accepted(sid: str, mutate: Mutation, reason: str) -> None:
    report = _report.build([_broken("scenarios", sid, mutate)])
    assert report["ok"] is False
    assert any(f"{sid}: " in p and reason in p for p in report["problems"]), report["problems"]


def test_a_recorded_run_that_failed_stays_faithful_when_the_report_agrees() -> None:
    """S8: the engine says ``failure`` because the recorded workload exits 1. Not a clash."""
    s8 = _complete_baseline()["scenarios"]["S8"]
    assert (s8["verdict"], s8["report"]["status"]) == ("faithful", "failure")
    assert _report.build([_complete_baseline()])["ok"] is True


# ── the session as a whole ───────────────────────────────────────────────────


@pytest.mark.parametrize("sid", ["S5", "S1"])
def test_a_registered_scenario_missing_from_a_session_fails_the_report(sid: str) -> None:
    partial = _complete_baseline()
    del partial["scenarios"][sid]
    report = _report.build([_complete_baseline(), partial])
    assert report["ok"] is False
    assert f"session 1: registered scenario(s) missing: {sid}" in report["problems"]


@pytest.mark.parametrize("failed", [None, 1, "0", False])
def test_a_session_that_does_not_show_zero_failed_tests_is_not_accepted(failed: Any) -> None:
    report = _report.build([_complete_baseline(tests_failed=failed)])
    assert report["ok"] is False
    assert any("failed tests" in p for p in report["problems"]), report["problems"]


@pytest.mark.parametrize(
    ("over", "reason"),
    [
        ({"fixture_sha256": {"x": "a" * 64}}, "measuring files"),
        ({"replay_budget_s": 1e9}, "replay budget"),
    ],
)
def test_provenance_of_another_harness_is_not_evidence_grade(
    over: dict[str, Any], reason: str
) -> None:
    report = _report.build([_complete_baseline(provenance=_good_provenance(**over))])
    assert report["ok"] is False
    assert any(reason in p for p in report["problems"]), report["problems"]


# ── controls ─────────────────────────────────────────────────────────────────


def _claims(name: str) -> tuple[str, ...]:
    sid = {"tool-not-served": "S3", "changed-source:clock": "S14"}.get(name, "S1")
    sid = "S15" if name.endswith(":S15") else sid
    sid = "S16" if name.endswith(":S16") else sid
    if name == "calls-nothing":
        return ()
    if name == "report-only:S6b":
        return ("model",)
    return SCENARIOS[sid].claims


def _consistently(name: str, *mutations: Mutation) -> Mutation:
    """Change the observations, then recompute every derived field, as a harness would."""

    def mutate(record: Record) -> None:
        for one in mutations:
            one(record)
        record.update(_rescored(record, _claims(name)))

    return mutate


def _control_fails(name: str, baseline: Record, reason: str) -> None:
    report = _report.build([baseline])
    assert report["ok"] is False
    control = report["controls"][name]
    assert control["status"] == "FAILED"
    assert any(reason in r for r in control["reasons"]), control["reasons"]


@pytest.mark.parametrize(
    ("name", "record"),
    [
        ("drop-response", {"verdict": "refused"}),
        ("mutated-output", {"verdict": "diverged"}),
        ("force-live", {"verdict": "live-reported"}),
        ("calls-nothing", {"verdict": "unmeasured"}),
        ("report-only:S6b", {"oracle": "live-unreported", "report_only": "faithful"}),
        ("changed-source:clock", {"oracle": "diverged"}),
    ],
)
def test_a_verdict_without_evidence_does_not_pass_a_control(name: str, record: Record) -> None:
    baseline = _complete_baseline()
    baseline["controls"][name] = record
    _control_fails(name, baseline, "not evidence")


def test_an_unlisted_control_needs_a_known_verdict_and_evidence() -> None:
    baseline = _complete_baseline()
    baseline["controls"]["surprise"] = {"verdict": "banana"}
    _control_fails("surprise", baseline, "not evidence")


_BUDGET = _set("replay.wall_s", 100.0)  # over the replay budget: diverged with the same output


@pytest.mark.parametrize(
    ("name", "mutate", "reason"),
    [
        ("drop-response", _set("replay_output_digest", "a" * 64), "stored replay_output_digest"),
        ("drop-response", _set("outcome_equal", True), "stored outcome_equal"),
        ("force-live", _set("capture.canary_in_output", True), "canary in the capture output"),
        (
            "drop-response",
            _consistently(
                "drop-response",
                _set("replay.started", False),
                _set("report.status", "success"),
            ),
            "diverged, yet the workload never started",
        ),
        (
            "drop-response",
            _consistently(
                "drop-response",
                _set("replay.finished", True),
                _set("replay.exit_code", 0),
                _set("replay.output_digest", "d" * 64),
                _set("replay.output", {}),
                _BUDGET,
            ),
            "reproduced the outcome",
        ),
        (
            "force-live",
            _consistently(
                "force-live",
                _set("replay.model_hits", 0),
                _set("replay.canary_in_output", False),
                _set("replay.connections", 1),
            ),
            "no live model call with its canary",
        ),
        (
            "force-live",
            _consistently("force-live", _set("replay.canary_in_output", False)),
            "no live model call with its canary",
        ),
        (
            "tool-not-served",
            _consistently(
                "tool-not-served", _set("replay.tool_bodies", 0), _set("replay.connections", 1)
            ),
            "the tool body never ran",
        ),
        (
            "mutated-output",
            _consistently("mutated-output", _set("replay.output_digest", "d" * 64), _BUDGET),
            "did not finish as recorded with another output",
        ),
        (
            "mutated-output",
            _consistently("mutated-output", _set("replay.exit_code", 2)),
            "did not finish as recorded with another output",
        ),
        (
            "changed-source:clock",
            _consistently("changed-source:clock", _set("replay.exit_code", 2)),
            "did not finish as recorded with another output",
        ),
        (
            "calls-nothing",
            _consistently("calls-nothing", _set("capture.model_hits", 1)),
            "exercised something",
        ),
        (
            "extra-live-call",
            _set("report.model_calls_mocked", 1),
            "not every recorded call was served",
        ),
        (
            "extra-live-call",
            _set("report.divergences", ["model_calls_unconsumed"]),
            "not every recorded call was served",
        ),
        (
            "extra-live-call",
            _consistently("extra-live-call", _set("capture.output_digest", "f" * 64)),
            "the recorded outcome was not reproduced",
        ),
        (
            "drop-tool-record:S15",
            _consistently("drop-tool-record:S15", _set("replay.tool_bodies", 1)),
            "a tool call reached the server",
        ),
        (
            "drop-tool-record:S15",
            _set("report.divergences", []),
            "not exactly one recorded result was missing",
        ),
        (
            "drop-tool-record:S15",
            _set("report.tool_calls_mocked", 2),
            "not exactly one recorded result was missing",
        ),
        (
            "drop-tool-record:S15",
            _set("outcome_equal", True),
            "did not start and then fail to reproduce the outcome",
        ),
        (
            "extra-live-tool:S15",
            _consistently("extra-live-tool:S15", _set("replay.tool_bodies", 1)),
            "the extra call, or another, reached the server",
        ),
        (
            "extra-live-tool:S15",
            _set("report.divergences", []),
            "the extra call was not refused as unmatched",
        ),
        (
            "extra-live-tool:S15",
            _set("report.tool_calls_mocked", 0),
            "not every recorded call was served",
        ),
        (
            "extra-live-tool:S15",
            _set("outcome_equal", True),
            "did not start and then fail on the refused call",
        ),
        (
            "structured-content:S15",
            _consistently(
                "structured-content:S15",
                _set("replay.output", {"mcp_stdio": [{"structuredContent": {"echo": "q1"}}]}),
            ),
            "structuredContent was not captured and then lost without a live call",
        ),
        (
            "structured-content:S15",
            _consistently(
                "structured-content:S15",
                _set("capture.output", {"mcp_stdio": [{"structuredContent": None}]}),
            ),
            "structuredContent was not captured and then lost without a live call",
        ),
        (
            "structured-content:S15",
            _consistently("structured-content:S15", _set("replay.tool_bodies", 1)),
            "structuredContent was not captured and then lost without a live call",
        ),
        (
            "report-only:S6b",
            _set("report.status", "failure"),
            "report_only is not what the report alone gives",
        ),
        (
            "report-only:S6b",
            _consistently(
                "report-only:S6b",
                _set("replay.outside_writes", []),
                _set("replay.model_hits", 1),
            ),
            "no file side effect was observed",
        ),
        (
            "report-only:S6b",
            _consistently("report-only:S6b", _set("capture.outside_writes", ["ledger.txt"])),
            "the recording itself wrote a file",
        ),
    ],
)
def test_a_control_must_show_its_own_failure(name: str, mutate: Mutation, reason: str) -> None:
    _control_fails(name, _broken("controls", name, mutate), reason)


@pytest.mark.parametrize(
    ("name", "mutate", "reason"),
    [
        ("drop-response", _drop("replay_output_digest"), "replay_output_digest is missing"),
        ("report-only:S6b", _drop("report_only"), "report_only is missing or unknown"),
        ("report-only:S6b", _set("report_only", "banana"), "report_only is missing or unknown"),
        (
            "force-live",
            _consistently("force-live", _set("replay.model_hits", 0)),
            "no live model call with its canary",
        ),
        (
            "extra-live-call",
            _set("report.model_calls_recorded", 3),
            "not every recorded call was served",
        ),
        (
            "extra-live-call",
            _consistently("extra-live-call", _set("replay.canary_in_output", True)),
            "the recorded outcome was not reproduced",
        ),
        (
            "report-only:S6b",
            _consistently(
                "report-only:S6b",
                _set("replay.model_hits", 1),
                _set("report.model_calls_live", 1),
                _set("report.fidelity_verdict", "diverged"),  # admits the new file
                _set("report_only", "live-reported"),
            ),
            "the report alone gives the same verdict",
        ),
        # the pre-registration rules, on records that agree with their own observations
        (
            "mutated-output",
            _consistently(
                "mutated-output",
                _set("replay.started", False),
                _set("replay.finished", False),
                _set("replay.exit_code", None),
                _set("replay.output_digest", None),
                _set("replay.output", None),
                _set("report.status", "failure"),
            ),
            "verdict 'refused' is not one the control accepts",
        ),
        (
            "changed-source:clock",
            _consistently("changed-source:clock", _set("replay.output_digest", "e" * 64)),
            "not the registered replay output",
        ),
        (
            "extra-live-call:S16",
            _consistently("extra-live-call:S16", _set("replay.output_digest", "e" * 64)),
            "not the registered replay output",
        ),
        (
            "extra-live-call:S16",
            _consistently("extra-live-call:S16", _set("replay.model_hits", 2)),
            "not the one extra model call",
        ),
        (
            "extra-live-call",
            _consistently("extra-live-call", _set("replay.model_hits", 2)),
            "not the one extra model call",
        ),
    ],
)
def test_a_record_that_agrees_with_itself_must_still_be_the_control(
    name: str, mutate: Mutation, reason: str
) -> None:
    _control_fails(name, _broken("controls", name, mutate), reason)


def test_an_engine_that_refuses_the_dropped_response_before_it_starts_passes() -> None:
    """``refused`` is one of the two registered answers: nothing ran, and nothing has to."""
    never = _consistently(
        "drop-response",
        _set("replay.started", False),
        _set("replay.output", None),
        _set("report.model_calls_mocked", 0),  # nothing ran, so nothing was served
    )
    report = _report.build([_broken("controls", "drop-response", never)])
    assert report["controls"]["drop-response"]["verdicts"] == {"refused": 1}
    assert report["ok"] is True, report["problems"]


def test_an_unlisted_control_that_really_scores_faithful_still_fails() -> None:
    baseline = _complete_baseline()
    good = baseline["scenarios"]["S1"]
    baseline["controls"]["surprise"] = {
        **{k: good[k] for k in ("capture", "replay", "report", "verdict", "live")},
        "outcome_equal": True,
        "replay_output_digest": good["replay"]["output_digest"],
    }
    _control_fails("surprise", baseline, "came back faithful")


@pytest.mark.parametrize(
    ("name", "claims"),
    [
        ("drop-response", ("model",)),
        ("force-live:S12", ("model",)),
        ("mutated-output:S10", ("model",)),
        ("tool-not-served", ("model", "tool")),
        ("changed-source:uuid", ("model",)),
        ("extra-live-call", ("model",)),
        ("extra-live-call:S16", ("model",)),
        ("drop-response:S16", ("model",)),
        ("force-live:S16", ("model",)),
        ("mutated-output:S16", ("model",)),
        ("drop-tool-record:S15", ("tool",)),
        ("extra-live-tool:S15", ("tool",)),
        ("mutated-output:S15", ("tool",)),
        ("structured-content:S15", ("tool",)),
        ("calls-nothing", ()),
        ("report-only:S6b", ("model",)),
        ("surprise", None),
    ],
)
def test_each_control_is_scored_against_what_its_workload_exercises(
    name: str, claims: tuple[str, ...] | None
) -> None:
    assert control_claims(name) == claims


# ── the command line ─────────────────────────────────────────────────────────


def _write(path: Path, text: str) -> str:
    path.write_text(text)
    return str(path)


def test_cli_refuses_a_duplicated_json_key(tmp_path: Path) -> None:
    text = json.dumps(_complete_baseline())
    twice = text.replace('"tests_failed": 0', '"tests_failed": 1, "tests_failed": 0')
    assert twice != text
    assert _report.main([_write(tmp_path / "a.json", twice)]) == 2


def test_cli_refuses_a_non_finite_number(tmp_path: Path) -> None:
    text = json.dumps(_complete_baseline() | {"note": float("inf")})
    assert _report.main([_write(tmp_path / "a.json", text)]) == 2


def test_cli_refuses_the_same_session_offered_twice(tmp_path: Path) -> None:
    baseline = _complete_baseline()
    first = _write(tmp_path / "a.json", json.dumps(baseline))
    assert _report.main([first]) == 0
    assert _report.main([first, first]) == 2
    reformatted = _write(tmp_path / "b.json", json.dumps(baseline, indent=2, sort_keys=True))
    assert _report.main([first, reformatted]) == 2


def test_cli_turns_a_misshapen_manifest_into_unusable_input(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.json", json.dumps(_complete_baseline(evidence=["x"])))
    assert _report.main([path, "--verify"]) == 2


def test_cli_outputs_do_not_say_ok_when_verification_fails(tmp_path: Path) -> None:
    path = _write(tmp_path / "a.json", json.dumps(_complete_baseline()))
    out, md = tmp_path / "r.json", tmp_path / "r.md"
    assert _report.main([path, "--verify", "--json", str(out), "--md", str(md)]) == 1
    written = json.loads(out.read_text())
    assert written["ok"] is False
    assert "a.json: no evidence manifest" in written["problems"]
    assert "Overall: **NOT OK**" in md.read_text()


# ── evidence the first review found accepted ─────────────────────────────────

_LEAK = {"model": [CANARY]}


@pytest.mark.parametrize(
    ("sid", "mutate", "reason"),
    [
        (
            "S1",
            _both(_set("capture.output", _LEAK), _set("replay.output", _LEAK)),
            "canary flag contradicts the output",
        ),
        ("S1", _set("replay.output", {"model": ["other"]}), "same digest, different outputs"),
        (
            "S1",
            _both(_set("report.model_calls_mocked", 5), _set("report.model_calls_recorded", 5)),
            "model calls served",
        ),
        ("S3", _set("report.tool_calls_mocked", 5), "tool calls served"),
    ],
)
def test_counts_and_outputs_must_match_what_was_observed(
    sid: str, mutate: Mutation, reason: str
) -> None:
    report = _report.build([_broken("scenarios", sid, mutate)])
    assert report["ok"] is False
    assert any(f"{sid}: " in p and reason in p for p in report["problems"]), report["problems"]


@pytest.mark.parametrize(
    "mutate",
    [
        _set("report.divergences", []),
        _both(_set("report.model_calls_mocked", 2), _set("report.model_calls_recorded", 2)),
    ],
    ids=["no-exhausted-queue", "nothing-dropped"],
)
def test_a_drop_response_control_must_show_a_dropped_response(mutate: Mutation) -> None:
    baseline = _broken("controls", "drop-response", _consistently("drop-response", mutate))
    _control_fails("drop-response", baseline, "no recorded response was missing")


@pytest.mark.parametrize(
    ("files", "missing"),
    [
        ({"S1/markers.capture"}, "S10/markers.capture"),
        (None, "S1/markers.replay"),
    ],
    ids=["one-file", "no-replay-marker"],
)
def test_verify_requires_evidence_for_every_scenario(
    tmp_path: Path, files: set[str] | None, missing: str
) -> None:
    baseline = _complete_baseline()
    if files is None:
        files = _required_evidence(baseline) - {missing}
    manifest: dict[str, str] = {}
    for rel in sorted(files):
        target = tmp_path / "a.evidence" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rel)
        manifest[rel] = hashlib.sha256(rel.encode()).hexdigest()
    baseline["evidence"] = {"files": manifest}
    out = tmp_path / "r.json"
    path = _write(tmp_path / "a.json", json.dumps(baseline))
    assert _report.main([path, "--verify", "--json", str(out)]) == 1
    assert f"a.json: no evidence for {missing}" in json.loads(out.read_text())["problems"]


def test_verify_accepts_evidence_that_covers_every_scenario(tmp_path: Path) -> None:
    baseline = _complete_baseline()
    manifest: dict[str, str] = {}
    for rel in sorted(_required_evidence(baseline)):
        target = tmp_path / "a.evidence" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(rel)
        manifest[rel] = hashlib.sha256(rel.encode()).hexdigest()
    baseline["evidence"] = {"files": manifest}
    assert _report.main([_write(tmp_path / "a.json", json.dumps(baseline)), "--verify"]) == 0


def _required_evidence(baseline: Record) -> set[str]:
    return {
        f"{sid}/markers.{phase}"
        for sid, run in baseline["scenarios"].items()
        for phase in ("capture", "replay")
        if phase == "capture" or run["replay"]["started"]
    }
