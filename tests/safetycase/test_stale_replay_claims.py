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
from rich.errors import MarkupError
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


def _export_json(path: Path, *flags: str, out: Path | None = None) -> dict[str, Any]:
    args = ["safety-case", "export", str(path), "--format", "json", *flags]
    if out is not None:
        args += ["-o", str(out)]
    result = runner.invoke(app, args)
    assert result.exit_code == 0, result.output
    if out is not None:
        return json.loads(out.read_text())
    return json.loads(result.stdout)


def _state_in(record: dict[str, Any], claim_id: str) -> str:
    return next(n["backing_state"] for n in record["nodes"] if n.get("id") == claim_id)


def test_the_json_export_of_a_stale_case_withdraws_the_claim_and_says_so(tmp_path: Path) -> None:
    # Changed from "the JSON export is the stored record": a file that reads as SUPPORTED with
    # the notice only on stderr is what a downstream reader would take as support.
    _, case = _compile(tmp_path, ANNEX, match="exact", mode="exact")
    path = _write(tmp_path, _as_compiled_before(case, ANNEX[1]))
    out = tmp_path / "exported.json"
    record = _export_json(path, out=out)
    assert _state_in(record, ANNEX[1]) == "UNKNOWN"
    assert record["stale_replay_claims"] == [ANNEX[1]]
    assert record["presentation"] == "stale-replay-claims-withdrawn"


def test_the_json_export_of_a_stale_case_prints_the_stale_notice_on_stderr(tmp_path: Path) -> None:
    _, case = _compile(tmp_path, ANNEX, match="exact", mode="exact")
    path = _write(tmp_path, _as_compiled_before(case, ANNEX[1]))
    result = runner.invoke(app, ["safety-case", "export", str(path), "--format", "json"])
    assert result.exit_code == 0 and "stale replay claim" in result.stderr.lower(), result.output
    assert "stale replay claim" not in result.stdout.lower()


def test_the_stale_notice_shows_a_claim_id_containing_markup_literally(tmp_path: Path) -> None:
    _, case = _compile(tmp_path, ANNEX, match="exact", mode="exact")
    text = json.dumps(_as_compiled_before(case, ANNEX[1]).to_record())
    path = tmp_path / "case.json"
    path.write_text(text.replace(ANNEX[1], "C-x[bold]y[/x]"))
    result = runner.invoke(app, ["safety-case", "export", str(path), "--format", "json"])
    assert not isinstance(result.exception, MarkupError), result.output
    assert "C-x[bold]y[/x]" in result.stderr.replace("\n", "")


def test_the_exported_json_of_a_stale_case_is_a_valid_case_that_verifies(tmp_path: Path) -> None:
    cap, case = _compile(tmp_path, ANNEX, match="exact", mode="exact")
    path = _write(tmp_path, _as_compiled_before(case, ANNEX[1]))
    out = tmp_path / "exported.json"
    _export_json(path, out=out)
    reread = SafetyCase.model_validate(json.loads(out.read_text()))
    verdict = verify_safety_case(reread, cap)
    assert verdict.case_hash_ok and verdict.ok, verdict.summary()
    assert reread.get_claim(ANNEX[1]).backing_state is BackingState.UNKNOWN  # type: ignore[union-attr]


def test_the_stored_flag_gives_the_record_as_compiled_with_a_marker(tmp_path: Path) -> None:
    _, case = _compile(tmp_path, ANNEX, match="exact", mode="exact")
    old = _as_compiled_before(case, ANNEX[1])
    record = _export_json(_write(tmp_path, old), "--stored")
    assert record["presentation"] == "stored-not-a-statement-of-support"
    assert record["stale_replay_claims"] == [ANNEX[1]]
    assert _state_in(record, ANNEX[1]) == "SUPPORTED"
    assert record["case_hash"] == old.case_hash


def test_the_stored_flag_is_for_json_only(tmp_path: Path) -> None:
    _, case = _compile(tmp_path, ANNEX)
    path = _write(tmp_path, case)
    result = runner.invoke(app, ["safety-case", "export", str(path), "--stored"])
    assert result.exit_code == 2, result.output


def test_the_json_export_of_a_current_case_is_unchanged(tmp_path: Path) -> None:
    _, case = _compile(tmp_path, ANNEX)
    record = _export_json(_write(tmp_path, case))
    assert record == case.to_record()
    assert "presentation" not in record and "stale_replay_claims" not in record


def test_the_residual_risk_of_a_withdrawn_root_says_so(tmp_path: Path) -> None:
    _, case = _compile(tmp_path, CLYMER, match="exact", mode="exact")
    nodes = [
        n.model_copy(update={"backing_state": BackingState.SUPPORTED}) if isinstance(n, Claim) else n
        for n in case.nodes
    ]
    producer = case.created_by.model_copy(update={"replay_rules": None})
    risk = case.residual_risk.model_copy(update={"caveat": ""})  # type: ignore[union-attr]
    old = case.model_copy(
        update={"nodes": nodes, "created_by": producer, "residual_risk": risk}
    ).with_case_hash()
    record = _export_json(_write(tmp_path, old))
    assert _state_in(record, old.top_claim_id) == "UNKNOWN"
    assert "Top claim backing_state is UNKNOWN" in record["residual_risk"]["caveat"]


# --- limits of the stamp: documented, not fixed -----------------------------------------------


def test_exports_never_check_the_case_hash_so_a_stamp_added_to_an_old_case_is_believed(
    tmp_path: Path,
) -> None:
    """An export reads the stamp as stored. ``verify`` is the check."""
    from novafabric.safetycase.compiler import REPLAY_RULES

    _, case = _compile(tmp_path, ANNEX, match="exact", mode="exact")
    old = _as_compiled_before(case, ANNEX[1])
    forged = old.model_copy(
        update={"created_by": old.created_by.model_copy(update={"replay_rules": REPLAY_RULES})}
    )  # hash not recomputed
    text = render_safety_case(forged, "markdown")
    assert "SUPPORTED" in _claim_line(text, ANNEX[1])


@pytest.mark.parametrize("recompute", [True, False], ids=["hash-recomputed", "hash-stale"])
def test_verify_catches_a_stamp_added_to_an_old_case(tmp_path: Path, recompute: bool) -> None:
    from novafabric.safetycase.compiler import REPLAY_RULES

    cap, case = _compile(tmp_path, ANNEX, match="exact", mode="exact")
    old = _as_compiled_before(case, ANNEX[1])
    forged = old.model_copy(
        update={"created_by": old.created_by.model_copy(update={"replay_rules": REPLAY_RULES})}
    )
    if recompute:
        forged = forged.with_case_hash()
    verdict = verify_safety_case(forged, cap)
    assert verify_exit_code(verdict) == (7 if recompute else 3)


def test_verify_does_not_check_the_attestation_signature(tmp_path: Path) -> None:
    """Stated limit: a case that names an attestation with a valid bound comparison passes
    ``verify`` whether or not that attestation is signed by anyone. The signature is checked
    when the case is compiled (``--replay-pubkey``), not when it is verified."""
    cap = _capsule(tmp_path)
    write_replay(cap, tmp_path / "keys")  # signed, but the compiler is given no key
    case = SafetyCaseCompiler().build(cap, ANNEX[0])
    assert case.get_claim(ANNEX[1]).backing_state is BackingState.UNKNOWN  # type: ignore[union-attr]
    nodes = [
        n.model_copy(update={"backing_state": BackingState.SUPPORTED})
        if isinstance(n, Claim) and n.id == ANNEX[1]
        else n
        for n in case.nodes
    ]
    verdict = verify_safety_case(case.model_copy(update={"nodes": nodes}).with_case_hash(), cap)
    assert verdict.ok, verdict.summary()


def test_the_stamp_does_not_change_the_hash_of_a_case_that_has_none(tmp_path: Path) -> None:
    _, case = _compile(tmp_path, ANNEX)
    old = case.model_copy(update={"created_by": case.created_by.model_copy(update={"replay_rules": None})})
    assert set(old._body_record()["created_by"]) == {"name", "version"}
    assert old.compute_case_hash() != case.compute_case_hash()
    assert case.created_by.replay_rules
