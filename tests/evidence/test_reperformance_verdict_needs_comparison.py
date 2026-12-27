"""A re-performance verdict says outputs matched only when a comparison of outputs was made.

``exact``, ``forensic`` and ``semantic`` replays check the recording and execute nothing;
``intervention`` changes the inputs; a ``mocked`` replay compares the replayed process with
the recording in its ``fidelity`` block (ADR-0321). The signed ``match`` follows the
evidence: ``semantic-match`` only from a faithful mocked comparison whose required checks
compared and agreed, ``mismatch`` from a diverged one or a failed replay, and
``not-compared`` (an additive value) otherwise.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from _fidelity_blocks import real_faithful_block, required_checks

from novafabric.evidence.comparison_support import covered_scope
from novafabric.evidence.reperformance import (
    _fidelity_facet,
    build_reperformance_attestation,
    outcome_digest_of,
)
from novafabric.evidence.reperformance import verdict_for as _verdict_for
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


def verdict_for(result: ReplayResult, *, bound: bool = True) -> str:
    """The verdict with the binding the builder derives from two real capsules (or none)."""
    facet = _fidelity_facet(result)
    if not bound or facet is None:
        return _verdict_for(result)
    binding = {
        "original_run_id": result.replay_of_run_id,
        "original_capsule_sha256": "ab" * 32,
        "replay_run_id": result.replay_id,
        "replay_capsule_sha256": "cd" * 32,
        "replay_mode": "mocked",
        "scope": covered_scope(facet),
    }
    return _verdict_for(result, binding=binding)


def _fidelity(verdict: str, **checks: Any) -> dict[str, Any]:
    return {
        "verdict": verdict,
        "checks": [
            {"name": name, "equal": equal, "recorded": rec, "replayed": rep}
            for name, (equal, rec, rep) in checks.items()
        ],
    }


_AGREEING = {
    "verdict": "faithful",
    "checks": [
        {"name": c.name, "equal": c.equal, "recorded": c.recorded, "replayed": c.replayed}
        for c in required_checks()
    ],
}


@pytest.mark.parametrize("mode", ["exact", "forensic", "semantic", "intervention"])
@pytest.mark.parametrize("fidelity", [None, _AGREEING])
def test_a_mode_that_compares_nothing_never_signs_a_match(
    mode: str, fidelity: dict[str, Any] | None
) -> None:
    # even a stray faithful block cannot turn an eligibility or recording check into a match
    assert verdict_for(_result(mode=mode, fidelity=fidelity)) == "not-compared"


@pytest.mark.parametrize(
    ("fidelity", "expected"),
    [
        pytest.param(_AGREEING, "semantic-match", id="faithful"),
        pytest.param(real_faithful_block(), "semantic-match", id="faithful-as-a-replay-emits-it"),
        pytest.param(_fidelity("faithful"), "not-compared", id="faithful-with-no-checks"),
        pytest.param(
            _fidelity("faithful", exit_code=(True, 0, 0)),
            "not-compared",
            id="faithful-without-the-output-check",
        ),
        pytest.param(
            _fidelity(
                "faithful",
                exit_code=(True, None, None),
                stdout_normalized_sha256=(True, "sha256:aa", "sha256:aa"),
            ),
            "not-compared",
            id="faithful-with-nothing-recorded-on-either-side",
        ),
        pytest.param(
            _fidelity(
                "faithful",
                exit_code=(True, 0, 0),
                stdout_normalized_sha256=(True, "sha256:aa", "sha256:aa"),
                file_effects=(False, 1, 2),
            ),
            "not-compared",
            id="faithful-verdict-with-an-unequal-required-check",
        ),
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


def test_a_faithful_comparison_with_no_binding_is_not_a_match() -> None:
    assert verdict_for(_result(fidelity=_AGREEING), bound=False) == "not-compared"
    assert verdict_for(_result(fidelity=_AGREEING)) == "semantic-match"


@pytest.mark.parametrize(
    ("contract", "expected"),
    [
        (None, "semantic-match"),  # a result that records no coverage: judged as before
        ({"network_observation_coverage": "complete"}, "semantic-match"),
        ({"network_observation_coverage": "partial"}, "not-compared"),
        ({"network_observation_coverage": "none"}, "not-compared"),
    ],
)
def test_an_older_faithful_result_with_incomplete_coverage_is_not_a_match(
    contract: dict[str, Any] | None, expected: str
) -> None:
    result = _result(fidelity=_AGREEING)
    result.replay_contract = contract
    assert verdict_for(result) == expected


def test_a_block_that_reports_its_coverage_as_unknown_backs_no_match() -> None:
    unknown = {"name": "network_coverage", "equal": None, "recorded": "complete",
               "replayed": "partial"}
    block = {**_AGREEING, "checks": [*_AGREEING["checks"], unknown]}
    assert verdict_for(_result(fidelity=block)) == "not-compared"


def test_a_replay_that_did_not_succeed_is_still_a_mismatch() -> None:
    assert verdict_for(_result(status="failure", fidelity=_AGREEING)) == "mismatch"


def test_a_semantic_comparison_cut_by_a_limit_is_not_a_mismatch() -> None:
    """Nothing was compared in full, so there is no difference to sign."""
    assert verdict_for(_result(mode="semantic", status="failure")) == "not-compared"


@pytest.mark.parametrize(
    ("status", "said", "not_said"),
    [
        ("success", "the replay completed", "ended with status"),
        ("failure", "a replay that ended with status 'failure'", "the replay completed"),
    ],
)
def test_the_note_says_how_the_replay_ended(
    tmp_path: Path, status: str, said: str, not_said: str
) -> None:
    (tmp_path / "capsule.yaml").write_text("run_id: run\n")
    attestation = build_reperformance_attestation(
        tmp_path, _result(mode="semantic", status=status)
    )
    assert attestation.match == "not-compared"
    assert said in (attestation.notes or "")
    assert not_said not in (attestation.notes or "")


def test_the_outcome_digest_binds_the_comparison() -> None:
    same = _fidelity("faithful", stdout_normalized_sha256=(True, "sha256:aa", "sha256:aa"))
    other = _fidelity("faithful", stdout_normalized_sha256=(True, "sha256:aa", "sha256:bb"))
    assert outcome_digest_of(_result(fidelity=same)) != outcome_digest_of(_result(fidelity=other))


def test_a_result_with_no_comparison_digests_over_its_status_facets_only() -> None:
    # additive: the digest of a result with no fidelity block is the digest over these facets
    import hashlib
    import json

    facets = {
        "replay_of_run_id": "run",
        "mode": "mocked",
        "status": "success",
        "exit_code": None,
        "model_calls_mocked": 0,
        "tool_calls_mocked": 0,
    }
    expected = hashlib.sha256(
        json.dumps(facets, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    assert outcome_digest_of(_result(fidelity=None)) == expected
    assert outcome_digest_of(_result(fidelity=_AGREEING)) != expected


def test_a_comparison_dropped_for_size_says_so() -> None:
    from novafabric.evidence.comparison_support import MAX_CHECKS
    from novafabric.evidence.reperformance import build_reperformance_attestation

    checks = {f"check_{i}": (True, i, i) for i in range(MAX_CHECKS + 1)}
    checks["exit_code"] = (True, 0, 0)
    checks["stdout_normalized_sha256"] = (True, "sha256:aa", "sha256:aa")
    result = _result(fidelity=_fidelity("faithful", **checks))
    assert verdict_for(result) == "not-compared"
    import tempfile
    from pathlib import Path

    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "capsule.yaml").write_text("run_id: run\n")
        attestation = build_reperformance_attestation(Path(tmp), result)
    assert attestation.match == "not-compared"
    assert attestation.notes is not None and "dropped" in attestation.notes
    assert str(MAX_CHECKS) in attestation.notes


def test_a_long_recorded_value_is_kept_as_its_digest() -> None:
    long_value = "x" * 5000
    fidelity = {
        "verdict": "faithful",
        "checks": [
            {"name": c["name"], "equal": c["equal"],
             "recorded": long_value if c["name"] == "stdout_normalized_sha256" else c["recorded"],
             "replayed": long_value if c["name"] == "stdout_normalized_sha256" else c["replayed"]}
            for c in _AGREEING["checks"]
        ],
    }
    from novafabric.evidence.reperformance import _fidelity_facet

    facet = _fidelity_facet(_result(fidelity=fidelity))
    assert facet is not None
    row = next(r for r in facet["checks"] if r[0] == "stdout_normalized_sha256")
    assert isinstance(row[2], dict) and set(row[2]) == {"sha256", "chars"}
    assert verdict_for(_result(fidelity=fidelity)) == "semantic-match"


@pytest.mark.parametrize("name", ["file_effects", "observation", "outcome_evidence"])
def test_a_required_check_that_was_not_computed_follows_the_replays_own_rule(name: str) -> None:
    from novafabric.evidence.comparison_support import _MAY_BE_UNCOMPUTED
    from novafabric.replay._fidelity import REQUIRED_CHECKS

    if name not in REQUIRED_CHECKS:
        pytest.skip(f"{name} is not a required check of this replay module")
    checks = [
        {"name": c.name, "equal": None if c.name == name else c.equal,
         "recorded": c.recorded, "replayed": c.replayed}
        for c in required_checks()
    ]
    expected = "semantic-match" if name in _MAY_BE_UNCOMPUTED else "not-compared"
    assert verdict_for(_result(fidelity={"verdict": "faithful", "checks": checks})) == expected
