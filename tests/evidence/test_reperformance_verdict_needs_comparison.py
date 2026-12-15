"""A re-performance verdict says outputs matched only when a comparison of outputs was made.

``exact``, ``forensic`` and ``semantic`` replays check the recording and execute nothing;
``intervention`` changes the inputs; a ``mocked`` replay compares the replayed process with
the recording in its ``fidelity`` block (ADR-0321). ``verdict_for`` used to sign
``semantic-match`` / ``exact`` for all of them. The signed ``match`` now follows the
evidence: ``semantic-match`` only from a faithful mocked comparison, ``mismatch`` from a
diverged one or a failed replay, and ``not-compared`` (an additive value) otherwise.
"""

from __future__ import annotations

from typing import Any

import pytest

from novafabric.evidence.reperformance import outcome_digest_of, verdict_for
from novafabric.replay._result import ReplayResult


def _result(
    mode: str = "mocked", status: str = "success", fidelity: dict[str, Any] | None = None
) -> ReplayResult:
    return ReplayResult(
        replay_id="rp",
        replay_of_run_id="run",
        mode=mode,
        status=status,
        start_time="2026-12-15T00:00:00Z",
        end_time="2026-12-15T00:00:01Z",
        duration_ms=1000,
        policy_flags_used=[],
        env_warnings=[],
        exact_eligible=True if mode == "exact" else None,
        fidelity=fidelity,
    )


def _fidelity(verdict: str, **checks: Any) -> dict[str, Any]:
    return {
        "verdict": verdict,
        "checks": [
            {"name": name, "equal": equal, "recorded": rec, "replayed": rep}
            for name, (equal, rec, rep) in checks.items()
        ],
    }


@pytest.mark.parametrize("mode", ["exact", "forensic", "semantic", "intervention"])
@pytest.mark.parametrize("fidelity", [None, _fidelity("faithful")])
def test_a_mode_that_compares_nothing_never_signs_a_match(
    mode: str, fidelity: dict[str, Any] | None
) -> None:
    # even a stray faithful block cannot turn an eligibility or recording check into a match
    assert verdict_for(_result(mode=mode, fidelity=fidelity)) == "not-compared"


@pytest.mark.parametrize(
    ("fidelity", "expected"),
    [
        pytest.param(_fidelity("faithful"), "semantic-match", id="faithful"),
        pytest.param(_fidelity("diverged"), "mismatch", id="diverged"),
        pytest.param(_fidelity("failed"), "not-compared", id="comparison-failed"),
        pytest.param(_fidelity("not_compared"), "not-compared", id="not-compared"),
        pytest.param(None, "not-compared", id="absent"),
    ],
)
def test_a_mocked_replay_is_judged_by_its_fidelity_comparison(
    fidelity: dict[str, Any] | None, expected: str
) -> None:
    assert verdict_for(_result(fidelity=fidelity)) == expected


def test_a_replay_that_did_not_succeed_is_still_a_mismatch() -> None:
    assert verdict_for(_result(status="failure", fidelity=_fidelity("faithful"))) == "mismatch"


def test_the_outcome_digest_binds_the_comparison() -> None:
    same = _fidelity("faithful", stdout_normalized_sha256=(True, "sha256:aa", "sha256:aa"))
    other = _fidelity("faithful", stdout_normalized_sha256=(True, "sha256:aa", "sha256:bb"))
    assert outcome_digest_of(_result(fidelity=same)) != outcome_digest_of(_result(fidelity=other))


def test_a_result_with_no_comparison_digests_as_it_always_did() -> None:
    # additive: the facet is added only when a fidelity block exists
    assert outcome_digest_of(_result(fidelity=None)) == outcome_digest_of(_result())
