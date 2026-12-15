"""``verify`` and the exports re-check replay claims against the comparison evidence.

A case compiled before replay claims were checked against a comparison can hold a SUPPORTED
replay claim that the attestation file no longer backs. Such a case stays cryptographically
intact (case_hash, artifacts, I1, subject), so it is reported as *stale* and not as tampered:
``nova safety-case verify`` exits 7, and the renderers do not show the claim as SUPPORTED.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.compliance.export.safety_case import render_safety_case
from novafabric.safetycase.compiler import SafetyCaseCompiler
from novafabric.safetycase.models import BackingState, Claim, SafetyCase
from novafabric.safetycase.verifier import verify_exit_code, verify_safety_case

from ._replay import write_replay
from .test_compiler import _capsule

runner = CliRunner()
ANNEX = ("eu-ai-act-annex-iv-v0", "C-annex-iv-13")
CLYMER = ("clymer-generic-v0", "C-record-integrity")


def _compile(tmp_path: Path, which: tuple[str, str], **record: Any) -> tuple[Path, SafetyCase]:
    cap = _capsule(tmp_path)
    pub = write_replay(cap, tmp_path / "keys", **record)
    return cap, SafetyCaseCompiler(replay_public_keys=[pub]).build(cap, which[0])


def _as_compiled_before(case: SafetyCase, claim_id: str) -> SafetyCase:
    """What a compiler that counted the record as support wrote: SUPPORTED, no rules stamp."""
    nodes = [
        n.model_copy(update={"backing_state": BackingState.SUPPORTED})
        if isinstance(n, Claim) and n.id == claim_id
        else n
        for n in case.nodes
    ]
    producer = case.created_by.model_copy(update={"replay_rules": None})
    return case.model_copy(update={"nodes": nodes, "created_by": producer}).with_case_hash()


def _write(tmp_path: Path, case: SafetyCase) -> Path:
    path = tmp_path / "case.json"
    path.write_text(json.dumps(case.to_record()))
    return path


def _claim_line(text: str, claim_id: str) -> str:
    return next(line for line in text.splitlines() if claim_id in line)


# --- verify ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "record",
    [
        pytest.param({"match": "exact", "mode": "exact"}, id="legacy-exact"),
        pytest.param({"fidelity": None}, id="semantic-match-with-no-comparison"),
        pytest.param({"bind": False}, id="comparison-with-no-binding"),
    ],
)
def test_a_stored_supported_equivalence_claim_that_is_not_backed_is_stale(
    tmp_path: Path, record: dict[str, Any]
) -> None:
    cap, case = _compile(tmp_path, ANNEX, **record)
    assert case.get_claim(ANNEX[1]).backing_state is BackingState.UNKNOWN  # type: ignore[union-attr]
    old = _as_compiled_before(case, ANNEX[1])
    verdict = verify_safety_case(old, cap)
    assert verdict.case_hash_ok and verdict.i1_ok
    assert not verdict.artifact_failures and not verdict.subject_failures
    assert not verdict.ok
    assert [f.split(" ")[0] for f in verdict.stale_failures] == [ANNEX[1]]
    assert verify_exit_code(verdict) == 7
    summary = verdict.summary().lower()
    assert "stale" in summary and "tampered" not in summary and "failed" not in summary


def test_a_stale_case_makes_the_cli_exit_7(tmp_path: Path) -> None:
    cap, case = _compile(tmp_path, ANNEX, match="exact", mode="exact")
    path = _write(tmp_path, _as_compiled_before(case, ANNEX[1]))
    result = runner.invoke(app, ["safety-case", "verify", str(path), "--capsule", str(cap)])
    assert result.exit_code == 7, result.output
    assert "stale" in result.output.lower() and "tampered" not in result.output.lower()


def test_a_case_that_still_backs_its_replay_claim_verifies(tmp_path: Path) -> None:
    cap, case = _compile(tmp_path, ANNEX)
    assert case.get_claim(ANNEX[1]).backing_state is BackingState.SUPPORTED  # type: ignore[union-attr]
    verdict = verify_safety_case(case, cap)
    assert verdict.ok and not verdict.stale_failures and verify_exit_code(verdict) == 0


def test_a_case_without_replay_claims_is_unchanged(tmp_path: Path) -> None:
    cap = _capsule(tmp_path)
    case = SafetyCaseCompiler().build(cap, ANNEX[0])
    verdict = verify_safety_case(case, cap)
    assert verdict.ok and not verdict.stale_failures


def test_an_eligibility_claim_that_is_still_backed_is_not_stale(tmp_path: Path) -> None:
    cap, case = _compile(tmp_path, CLYMER, match="exact", mode="exact")
    old = _as_compiled_before(case, CLYMER[1])
    assert case.get_claim(CLYMER[1]).backing_state is BackingState.SUPPORTED  # type: ignore[union-attr]
    verdict = verify_safety_case(old, cap)
    assert verdict.ok and not verdict.stale_failures


def test_an_eligibility_claim_from_another_mode_is_stale(tmp_path: Path) -> None:
    cap, case = _compile(tmp_path, CLYMER, match="exact", mode="forensic")
    verdict = verify_safety_case(_as_compiled_before(case, CLYMER[1]), cap)
    assert [f.split(" ")[0] for f in verdict.stale_failures] == [CLYMER[1]]


def test_a_tampered_case_still_fails_as_before(tmp_path: Path) -> None:
    cap, case = _compile(tmp_path, ANNEX, match="exact", mode="exact")
    old = _as_compiled_before(case, ANNEX[1]).model_copy(update={"case_hash": "sha256:" + "0" * 64})
    verdict = verify_safety_case(old, cap)
    assert not verdict.case_hash_ok and verify_exit_code(verdict) == 3
    assert "tampered" in verdict.summary()


def test_a_contested_or_unknown_stored_state_is_not_reported_stale(tmp_path: Path) -> None:
    cap, case = _compile(tmp_path, ANNEX, match="exact", mode="exact")
    verdict = verify_safety_case(case, cap)  # stored UNKNOWN, still UNKNOWN
    assert verdict.ok and not verdict.stale_failures


# --- the exports ---------------------------------------------------------------------------------


@pytest.mark.parametrize("fmt", ["markdown", "annex-iv"])
def test_an_export_does_not_present_a_stale_replay_claim_as_supported(
    tmp_path: Path, fmt: str
) -> None:
    _, case = _compile(tmp_path, ANNEX, match="exact", mode="exact")
    text = render_safety_case(_as_compiled_before(case, ANNEX[1]), fmt)  # type: ignore[arg-type]
    assert "SUPPORTED" not in _claim_line(text, ANNEX[1])
    assert "UNKNOWN" in _claim_line(text, ANNEX[1]) and "stale" in text.lower()


def test_an_export_of_the_nist_template_with_a_replay_claim_marks_it_stale(
    tmp_path: Path,
) -> None:
    _, case = _compile(tmp_path, CLYMER, match="exact", mode="exact")
    text = render_safety_case(_as_compiled_before(case, CLYMER[1]), "nist-rmf")
    assert "SUPPORTED" not in _claim_line(text, CLYMER[1])
    assert "stale" in text.lower()


def test_a_stale_claim_also_withdraws_the_claims_that_rest_on_it(tmp_path: Path) -> None:
    _, case = _compile(tmp_path, CLYMER, match="exact", mode="exact")
    root = case.top_claim_id
    nodes = [
        n.model_copy(update={"backing_state": BackingState.SUPPORTED}) if isinstance(n, Claim) else n
        for n in case.nodes
    ]
    producer = case.created_by.model_copy(update={"replay_rules": None})
    old = case.model_copy(update={"nodes": nodes, "created_by": producer}).with_case_hash()
    text = render_safety_case(old, "markdown")
    assert "SUPPORTED" not in _claim_line(text, f"**{CLYMER[1]}**")
    assert "SUPPORTED" not in _claim_line(text, f"**{root}**")


def test_a_current_case_exports_its_stored_states(tmp_path: Path) -> None:
    _, case = _compile(tmp_path, ANNEX)
    text = render_safety_case(case, "markdown")
    assert "SUPPORTED" in _claim_line(text, ANNEX[1]) and "stale" not in text.lower()


def test_a_case_without_replay_claims_exports_unchanged(tmp_path: Path) -> None:
    case = SafetyCaseCompiler().build(_capsule(tmp_path), ANNEX[0])
    assert "stale" not in render_safety_case(case, "markdown").lower()


def test_the_json_export_is_the_stored_record_and_the_cli_says_it_is_stale(
    tmp_path: Path,
) -> None:
    _, case = _compile(tmp_path, ANNEX, match="exact", mode="exact")
    old = _as_compiled_before(case, ANNEX[1])
    path = _write(tmp_path, old)
    result = runner.invoke(app, ["safety-case", "export", str(path), "--format", "json"])
    assert result.exit_code == 0, result.output
    assert "stale" in result.output.lower()
    assert "case_hash" in result.output


def test_the_stamp_does_not_change_the_hash_of_a_case_that_has_none(tmp_path: Path) -> None:
    _, case = _compile(tmp_path, ANNEX)
    old = case.model_copy(update={"created_by": case.created_by.model_copy(update={"replay_rules": None})})
    assert set(old._body_record()["created_by"]) == {"name", "version"}
    assert old.compute_case_hash() != case.compute_case_hash()
    assert case.created_by.replay_rules
