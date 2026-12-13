"""A pre-execution refusal is not a post-start failure (issue #59).

Pre-registered in ``PREREGISTRATION-refusal-vs-failure.md`` before any of this exists. Each
control is a separate unit control on ``classify``: synthetic observation pairs, no capture, no
network. R1 differs from F1/F2/F3 only in whether the replayed workload ever started.
"""

from __future__ import annotations

from typing import Any

import pytest

from replay.fidelity._harness import VERDICTS, PhaseObservation, classify

_RECORDED = "d" * 64
_OTHER = "e" * 64
_REPORT_FAILURE = {"status": "failure", "divergences": []}
_REPORT_SUCCESS = {"status": "success", "divergences": []}
_REFUSE_NOTHING = _REPORT_FAILURE


def _obs(**kw: Any) -> PhaseObservation:
    base: dict[str, Any] = {
        "started": True,
        "finished": True,
        "exit_code": 0,
        "output_digest": _RECORDED,
        "output": {},
        "model_hits": 0,
        "canary_in_output": False,
        "tool_bodies": 0,
        "connections": 0,
        "outside_writes": [],
        "wall_s": 0.1,
    }
    return PhaseObservation(**{**base, **kw})


_CAPTURE = _obs(model_hits=2)

#: Replay observations that differ only in how far the workload got.
_NEVER_STARTED = {"started": False, "finished": False, "exit_code": None, "output_digest": None}
_NONZERO_EXIT = {"started": True, "finished": True, "exit_code": 1, "output_digest": None}
_DIED_MID_RUN = {"started": True, "finished": False, "exit_code": None, "output_digest": None}
_WRONG_OUTPUT = {"started": True, "finished": True, "exit_code": 0, "output_digest": _OTHER}


def _verdict(report: dict[str, Any], **replay: Any) -> str:
    return classify(_CAPTURE, _obs(**replay), report, claims=("model",))[0]


def test_r1_a_workload_that_never_started_is_a_pre_execution_refusal() -> None:
    assert _verdict(_REPORT_FAILURE, **_NEVER_STARTED) == "refused"


@pytest.mark.parametrize(
    "replay",
    [_NONZERO_EXIT, _DIED_MID_RUN, _WRONG_OUTPUT],
    ids=["f1-nonzero-exit", "f2-died-mid-run", "f3-wrong-output-report-failure"],
)
def test_f_a_failure_after_the_workload_started_is_not_a_refusal(replay: dict[str, Any]) -> None:
    verdict = _verdict(_REPORT_FAILURE, **replay)
    assert verdict not in ("refused", "faithful"), verdict
    assert verdict == "diverged"


def test_the_two_events_differ_only_in_whether_the_workload_started() -> None:
    """R1 and F1 share capture, report and absence of output: the sole difference is start."""
    refused = _obs(**_NEVER_STARTED)
    failed = _obs(**_NONZERO_EXIT)
    differing = {
        f
        for f in ("started", "finished", "exit_code", "output_digest")
        if getattr(refused, f) != getattr(failed, f)
    }
    assert "started" in differing
    assert (
        classify(_CAPTURE, refused, _REPORT_FAILURE, claims=("model",))[0]
        != classify(_CAPTURE, failed, _REPORT_FAILURE, claims=("model",))[0]
    )


def test_live_activity_still_outranks_a_refusal_and_a_failure() -> None:
    for replay in (_NEVER_STARTED, _NONZERO_EXIT):
        verdict = _verdict(_REPORT_FAILURE, model_hits=1, **replay)
        assert verdict in ("live-reported", "live-unreported"), verdict


def test_a_started_replay_that_reproduced_the_outcome_is_still_faithful() -> None:
    assert _verdict(_REPORT_SUCCESS) == "faithful"


def test_a_report_claiming_success_never_turns_a_non_start_into_a_refusal() -> None:
    """Refusal needs the report not to claim success: that rule is unchanged."""
    assert _verdict(_REPORT_SUCCESS, **_NEVER_STARTED) == "diverged"


# ── a refusal after the workload started (amendment: S2) ─────────────────────

_REFUSES_TOOL = {"status": "failure", "divergences": ["tool_result_not_servable"]}
_REFUSES_TOOL_BUT_SUCCESS = {"status": "success", "divergences": ["tool_result_not_servable"]}


def test_m1_an_engine_refusal_after_the_workload_started_is_scored_refused_mid_run() -> None:
    assert _verdict(_REFUSES_TOOL, **_DIED_MID_RUN) == "refused-mid-run"


def test_m2_a_report_claiming_success_is_never_a_mid_run_refusal() -> None:
    assert _verdict(_REFUSES_TOOL_BUT_SUCCESS, **_DIED_MID_RUN) == "diverged"


def test_m3_a_refusal_before_the_workload_started_stays_a_plain_refusal() -> None:
    assert _verdict(_REFUSES_TOOL, **_NEVER_STARTED) == "refused"


def test_m4_a_post_start_failure_that_names_no_refusal_is_diverged() -> None:
    assert _verdict(_REFUSE_NOTHING, **_NONZERO_EXIT) == "diverged"


#: Added under ``--permissive`` as a warning while the run continues, so it names no refusal.
_WARNS_MODEL_SURFACE = {"status": "failure", "divergences": ["model_surface_not_servable"]}


def test_m5_a_permissive_model_surface_warning_does_not_make_a_crash_a_refusal() -> None:
    assert _verdict(_WARNS_MODEL_SURFACE, **_NONZERO_EXIT) == "diverged"


def test_a_mid_run_refusal_is_a_verdict_of_its_own() -> None:
    assert "refused-mid-run" in VERDICTS
    assert len(set(VERDICTS)) == len(VERDICTS)
