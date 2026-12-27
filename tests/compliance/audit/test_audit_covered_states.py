# Copyright 2024 NovaFabric Contributors
# Apache-2.0 License
"""A status claims no more than the evidence shows.

A run whose only model call failed to connect had accuracy, evaluation and
continual-improvement controls "covered", and a PII redaction manifest alone gave
GDPR accuracy, erasure and minimisation 100%.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from novafabric.capture.record_roles import (
    sdk_call_scope,
    stamp_logical_record,
    stamp_wire_record,
)
from novafabric.cli.audit import app as audit_app
from novafabric.compliance.audit import AuditEngine, load_profile
from novafabric.compliance.audit import engine as engine_mod
from novafabric.compliance.audit.loader import BUILT_IN_PROFILES
from novafabric.compliance.audit.models import COVERED_MEANING, AuditReport, ControlCoverage
from novafabric.compliance.pii.manifest import RedactionManifest
from novafabric.eval.scores import Score
from novafabric.evidence.binding import build_bindings

runner = CliRunner()

_FAILED = {"model_call_id": "1", "status": "error", "error": {"type": "ConnectError"}}
_ANSWERED = {"model_call_id": "2", "status": "success"}

_EVALUATION = {
    "nist-ai-rmf": [
        "MAP-2.1", "MAP-3.1", "MEASURE-1.1", "MEASURE-2.1", "MEASURE-2.5", "MANAGE-3.1",
    ],
    "eu-ai-act-high-risk": ["AIA-ART15-ACCURACY"],
    "iso42001": ["ISO42-9.1-MONITORING-EVAL", "ISO42-10.1-CONTINUAL-IMPROVEMENT"],
}
_DATA_OUTCOME = {
    "gdpr": ["GDPR-ART5-DATA-MIN", "GDPR-ART5-ACCURACY", "GDPR-ART17-ERASURE"],
}


def _score(**fields: Any) -> Score:
    values: dict[str, Any] = {
        "subject": "sha256:" + "a" * 64,
        "subject_kind": "capsule",
        "name": "accuracy",
        "value": 1.0,
        "value_type": "numeric",
        "source": "code",
        "evaluator_id": "test",
        "eval_card_digest": "sha256:" + "b" * 64,
    }
    values.update(fields)
    return Score(**values)


def _capsule(
    root: Path,
    *,
    calls: tuple[dict[str, Any], ...] = (),
    scores: tuple[Score, ...] = (),
    eval_result: str | None = None,
    pii: bool = False,
) -> Path:
    capsule = root / "capsules" / "c1"
    capsule.mkdir(parents=True)
    (capsule / "capsule.yaml").write_text("run_id: c1\n")
    if calls:
        (capsule / "model-calls.jsonl").write_text(
            "".join(json.dumps(c) + "\n" for c in calls)
        )
    if scores:
        (capsule / "scores.jsonl").write_text(
            "".join(s.model_dump_json(exclude_none=True) + "\n" for s in scores)
        )
    if eval_result is not None:
        (capsule / "eval-results").mkdir()
        (capsule / "eval-results" / "result.json").write_text(eval_result)
    if pii:
        (capsule / "redaction_manifest.json").write_text(
            RedactionManifest(capsule_id="c1", entries=[]).model_dump_json()
        )
    return capsule


def _controls(root: Path, profile: str) -> dict[str, ControlCoverage]:
    report = AuditEngine(root, load_profile(profile)).scan()
    return {c.control_id: c for c in report.coverages}


def test_the_built_in_profiles_mark_exactly_these_controls() -> None:
    marked = {
        (profile, control.id, control.asks_about)
        for profile in BUILT_IN_PROFILES
        for control in load_profile(profile).controls
        if control.asks_about
    }
    assert marked == {
        (p, c, "evaluation") for p, ids in _EVALUATION.items() for c in ids
    } | {(p, c, "data_outcome") for p, ids in _DATA_OUTCOME.items() for c in ids}


@pytest.mark.parametrize("profile", sorted(_EVALUATION))
def test_a_failed_call_is_no_evidence_of_an_evaluation(tmp_path: Path, profile: str) -> None:
    _capsule(tmp_path, calls=(_FAILED,))
    controls = _controls(tmp_path, profile)
    for control_id in _EVALUATION[profile]:
        coverage = controls[control_id]
        assert (coverage.status, coverage.coverage_score) == ("missing", 0.0), control_id
        assert coverage.capsule_ids == []
        assert any("every recorded model call failed" in m for m in coverage.evidence_missing)


@pytest.mark.parametrize("profile", sorted(_EVALUATION))
def test_an_answered_call_alone_is_partial(tmp_path: Path, profile: str) -> None:
    _capsule(tmp_path, calls=(_FAILED, _ANSWERED))
    controls = _controls(tmp_path, profile)
    for control_id in _EVALUATION[profile]:
        assert controls[control_id].status == "partial", control_id
        assert controls[control_id].coverage_score == 0.5, control_id


@pytest.mark.parametrize("evidence", ["score", "eval_result"])
def test_evaluation_evidence_still_counts(tmp_path: Path, evidence: str) -> None:
    _capsule(
        tmp_path,
        calls=(_ANSWERED,),
        scores=(_score(),) if evidence == "score" else (),
        eval_result='{"successes": 3}' if evidence == "eval_result" else None,
    )
    for profile, ids in _EVALUATION.items():
        controls = _controls(tmp_path, profile)
        assert {controls[c].status for c in ids} == {"covered"}, profile


def test_a_score_without_an_answered_call_is_partial(tmp_path: Path) -> None:
    _capsule(tmp_path, calls=(_FAILED,), scores=(_score(),))
    coverage = _controls(tmp_path, "eu-ai-act-high-risk")["AIA-ART15-ACCURACY"]
    assert (coverage.status, coverage.coverage_score) == ("partial", 0.5)
    assert coverage.capsule_ids == ["c1"]


@pytest.mark.parametrize("what", ["withdrawn", "garbage_result", "empty_result"])
def test_what_is_not_an_evaluation(tmp_path: Path, what: str) -> None:
    first = _score()
    _capsule(
        tmp_path,
        calls=(_ANSWERED,),
        scores=(first, _score(supersedes=first.score_id, withdrawn=True))
        if what == "withdrawn"
        else (),
        eval_result={"garbage_result": "nope", "empty_result": "{}"}.get(what),
    )
    coverage = _controls(tmp_path, "eu-ai-act-high-risk")["AIA-ART15-ACCURACY"]
    assert coverage.status == "partial"


def test_a_call_that_failed_under_an_http_200_is_not_answered(tmp_path: Path) -> None:
    logical = stamp_logical_record(dict(_FAILED, model_call_id="L"))
    with sdk_call_scope("L"):
        transport = stamp_wire_record({"model_call_id": "W", "status": "success"})
    _capsule(tmp_path, calls=(transport, logical))
    controls = _controls(tmp_path, "eu-ai-act-high-risk")
    assert controls["AIA-ART15-ACCURACY"].status == "missing"
    # record-keeping and transparency ask for records; a failed call is one
    assert controls["AIA-ART13-TRANSPARENCY"].status == "covered"


def test_a_redaction_manifest_alone_is_partial(tmp_path: Path) -> None:
    _capsule(tmp_path, pii=True)
    controls = _controls(tmp_path, "gdpr")
    for control_id in _DATA_OUTCOME["gdpr"]:
        coverage = controls[control_id]
        assert (coverage.status, coverage.coverage_score) == ("partial", 0.5), control_id
        assert coverage.capsule_ids == ["c1"]


def test_every_output_says_what_covered_means(tmp_path: Path) -> None:
    _capsule(tmp_path, calls=(_ANSWERED,))
    base = ["--data-dir", str(tmp_path), "--profile", "nist-ai-rmf"]
    report = AuditEngine(tmp_path, load_profile("nist-ai-rmf")).scan()
    assert report.status_meaning == COVERED_MEANING
    saved = tmp_path / "report.json"
    saved.write_text(report.model_dump_json(by_alias=True))
    for command in (
        ["map", *base],
        ["map", *base, "--json"],
        ["report", *base],
        ["report", *base, "--format", "text"],
        ["coverage", *base, "--threshold", "0"],
        ["verify", str(saved)],
    ):
        output = runner.invoke(audit_app, command).output
        flat = " ".join(output.replace('\\"', '"').split())
        assert COVERED_MEANING in flat, command


def test_a_report_written_before_the_field_still_verifies(tmp_path: Path) -> None:
    _capsule(tmp_path, calls=(_ANSWERED,))
    data = json.loads(
        AuditEngine(tmp_path, load_profile("nist-ai-rmf")).scan().model_dump_json(by_alias=True)
    )
    del data["status_meaning"]
    assert AuditReport.model_validate(data).status_meaning == COVERED_MEANING


def test_bindings_follow_the_audit(tmp_path: Path) -> None:
    def binding(root: Path, profile: str, control: str) -> tuple[str, list[str]]:
        for b in build_bindings(root / "capsules" / "c1", profile):
            if b.criterion_id == control:
                return b.binding_status, [r.path for r in b.evidence_refs]
        raise AssertionError(control)

    failed, scored, manifest = tmp_path / "f", tmp_path / "s", tmp_path / "p"
    _capsule(failed, calls=(_FAILED,))
    _capsule(scored, calls=(_ANSWERED,), scores=(_score(),))
    _capsule(manifest, pii=True)
    accuracy = ("eu-ai-act-high-risk", "AIA-ART15-ACCURACY")
    assert binding(failed, *accuracy) == ("unsatisfied", [])
    assert binding(scored, *accuracy) == ("satisfied", ["model-calls.jsonl", "scores.jsonl"])
    assert binding(manifest, "gdpr", "GDPR-ART17-ERASURE") == (
        "partial", ["redaction_manifest.json"],
    )


@pytest.mark.parametrize("profile", sorted(BUILT_IN_PROFILES))
def test_a_scan_asks_each_capsule_for_each_evidence_type_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, profile: str
) -> None:
    _capsule(tmp_path, calls=(_FAILED, _ANSWERED), pii=True)
    asked: list[str] = []
    real = engine_mod._has_evidence

    def counting(capsule_dir: Path, evidence_type: str, *args: Any) -> bool:
        asked.append(evidence_type)
        return real(capsule_dir, evidence_type, *args)

    monkeypatch.setattr(engine_mod, "_has_evidence", counting)
    engine = AuditEngine(tmp_path, load_profile(profile))
    engine.scan()

    assert sorted(asked) == sorted(set(asked))
    first = len(asked)
    engine.scan()  # nothing is kept for the next scan
    assert len(asked) == 2 * first
