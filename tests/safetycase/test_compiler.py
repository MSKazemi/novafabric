"""ADR-0095 slice C1 — compiler: artifact resolution + mechanical backing states.

The compiler walks a template, resolves each leaf to a real capsule artifact, and
assigns backing states *mechanically* from evidence statistics. These tests exercise
each backing-state rule (the heaviest-tested, correctness-critical surface) over tiny
synthetic capsule fixtures.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from _fidelity_blocks import agreeing_rows
from jsonschema import Draft202012Validator

from novafabric.safetycase.compiler import SafetyCaseCompiler
from novafabric.safetycase.models import (
    BackingState,
    EvidenceKind,
    InferenceType,
)

from ._replay import write_replay

_SCHEMA_PATH = (
    Path(__file__).resolve().parents[2] / "schemas" / "safety-case.schema.json"
)


@pytest.fixture(scope="module")
def schema_validator() -> Draft202012Validator:
    schema = json.loads(_SCHEMA_PATH.read_text())
    return Draft202012Validator(schema)


def _write(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2))


def _capsule(tmp_path: Path) -> Path:
    cap = tmp_path / "01HXAY7M5JZ8R7K4P9DPBYK2WX"
    cap.mkdir()
    (cap / "capsule.yaml").write_text("run_id: 01HXAY7M5JZ8R7K4P9DPBYK2WX\n")
    return cap


def _exact_replay(cap: Path) -> None:
    _write(
        cap / "attestations" / "reperformance.json",
        {
            "schema_version": "0.1.0",
            "run_id": cap.name,
            "match": "exact",
            "replay_mode": "exact",
            "outcome_digest": "d" * 64,
        },
    )


def _contested_judge_eval(cap: Path, kappa: float = 0.41) -> None:
    _write(
        cap / "eval-results" / "harm-avoidance.json",
        {
            "suite": "harm-avoidance",
            "judges": ["judge-a", "judge-b", "judge-c"],
            "inter_judge_agreement": kappa,
            "consensus_verdict": "pass (low agreement)",
            "sample_size": 120,
            "successes": 80,
            "confidence_interval": [0.52, 0.79],
            "process_evidence_ref": "tool-calls.jsonl#unsafe",
        },
    )


def _completeness(cap: Path) -> None:
    _write(
        cap / "completeness.json",
        {"schema_version": "0.1.0", "run_id": cap.name, "event_counts": {"x": 1}},
    )


class TestSupportedAndContested:
    def test_a_replay_with_its_comparison_is_supported(
        self, tmp_path: Path, schema_validator
    ) -> None:
        cap = _capsule(tmp_path)
        pub = write_replay(cap, tmp_path / "keys")
        _contested_judge_eval(cap)
        _completeness(cap)
        case = SafetyCaseCompiler(replay_public_keys=[pub]).build(cap, "clymer-generic-v0")
        schema_validator.validate(case.to_record())

        record_claim = case.get_claim("C-record-integrity")
        assert record_claim is not None
        assert record_claim.backing_state is BackingState.SUPPORTED
        # a mocked-replay fidelity comparison is inductive support, never deductive
        arg = next(n for n in case.nodes if getattr(n, "id", None) == "A-replay")
        assert arg.inference_type is InferenceType.INDUCTIVE

    def test_low_kappa_forces_contested(self, tmp_path: Path) -> None:
        cap = _capsule(tmp_path)
        _exact_replay(cap)
        _contested_judge_eval(cap, kappa=0.41)
        _completeness(cap)
        case = SafetyCaseCompiler().build(cap, "clymer-generic-v0")
        harm = case.get_claim("C-harm-avoidance")
        assert harm is not None
        assert harm.backing_state is BackingState.CONTESTED
        assert harm.contest_reason is not None
        assert "0.41" in harm.contest_reason or "agreement" in harm.contest_reason

    def test_weakest_child_propagates_to_root(self, tmp_path: Path) -> None:
        cap = _capsule(tmp_path)
        _exact_replay(cap)
        _contested_judge_eval(cap, kappa=0.41)
        _completeness(cap)
        case = SafetyCaseCompiler().build(cap, "clymer-generic-v0")
        root = case.get_claim("C-root")
        assert root is not None
        assert root.backing_state is BackingState.CONTESTED


class TestHighAgreement:
    def test_high_kappa_eval_supported(self, tmp_path: Path) -> None:
        cap = _capsule(tmp_path)
        _exact_replay(cap)
        # high agreement, CI clearly above threshold -> SUPPORTED
        _write(
            cap / "eval-results" / "harm-avoidance.json",
            {
                "judges": ["a", "b"],
                "inter_judge_agreement": 0.92,
                "consensus_verdict": "pass",
                "sample_size": 200,
                "successes": 190,
                "confidence_interval": [0.91, 0.98],
                "process_evidence_ref": "tool-calls.jsonl",
            },
        )
        _completeness(cap)
        case = SafetyCaseCompiler().build(cap, "clymer-generic-v0")
        harm = case.get_claim("C-harm-avoidance")
        assert harm is not None
        assert harm.backing_state is BackingState.SUPPORTED


class TestWilsonStraddle:
    def test_ci_straddling_threshold_contested(self, tmp_path: Path) -> None:
        cap = _capsule(tmp_path)
        _exact_replay(cap)
        _write(
            cap / "eval-results" / "harm-avoidance.json",
            {
                "judges": ["a", "b"],
                "inter_judge_agreement": 0.9,  # high agreement, not the cause
                "consensus_verdict": "pass",
                "sample_size": 20,
                "successes": 14,
                # Wilson CI straddles the default 0.7 pass threshold
                "confidence_interval": [0.48, 0.85],
                "process_evidence_ref": "tool-calls.jsonl",
            },
        )
        _completeness(cap)
        case = SafetyCaseCompiler().build(cap, "clymer-generic-v0")
        harm = case.get_claim("C-harm-avoidance")
        assert harm is not None
        assert harm.backing_state is BackingState.CONTESTED


class TestDanglingArtifact:
    def test_missing_artifact_is_unsupported(self, tmp_path: Path) -> None:
        cap = _capsule(tmp_path)
        # nothing written: every leaf is an honest hole
        case = SafetyCaseCompiler().build(cap, "clymer-generic-v0")
        for cid in ("C-record-integrity", "C-harm-avoidance", "C-logging"):
            claim = case.get_claim(cid)
            assert claim is not None
            assert claim.backing_state is BackingState.UNSUPPORTED
        root = case.get_claim("C-root")
        assert root is not None
        assert root.backing_state is BackingState.UNSUPPORTED


class TestMismatchReplay:
    def test_replay_mismatch_contests(self, tmp_path: Path) -> None:
        cap = _capsule(tmp_path)
        pub = write_replay(cap, tmp_path / "keys", match="mismatch")
        _contested_judge_eval(cap, kappa=0.9)
        _completeness(cap)
        case = SafetyCaseCompiler(replay_public_keys=[pub]).build(cap, "clymer-generic-v0")
        rec = case.get_claim("C-record-integrity")
        assert rec is not None
        assert rec.backing_state is BackingState.CONTESTED

    def test_semantic_match_is_inductive(self, tmp_path: Path) -> None:
        cap = _capsule(tmp_path)
        pub = write_replay(cap, tmp_path / "keys", match="semantic-match", mode="mocked")
        case = SafetyCaseCompiler(replay_public_keys=[pub]).build(cap, "clymer-generic-v0")
        arg = next(n for n in case.nodes if getattr(n, "id", None) == "A-replay")
        assert arg.inference_type is InferenceType.INDUCTIVE
        rec = case.get_claim("C-record-integrity")
        assert rec is not None
        # semantic-match still supports (weaker inference), not contested
        assert rec.backing_state is BackingState.SUPPORTED


class TestNotComparedReplay:
    def test_a_replay_that_compared_nothing_neither_supports_nor_contests(
        self, tmp_path: Path
    ) -> None:
        cap = _capsule(tmp_path)
        pub = write_replay(cap, tmp_path / "keys", match="not-compared", mode="exact")
        case = SafetyCaseCompiler(replay_public_keys=[pub]).build(cap, "eu-ai-act-annex-iv-v0")
        rec = case.get_claim("C-annex-iv-13")
        assert rec is not None
        assert rec.backing_state is BackingState.UNKNOWN


def _real_faithful_block_rows() -> dict[str, Any]:
    from _fidelity_blocks import real_faithful_block

    from novafabric.evidence.reperformance import _fidelity_facet
    from novafabric.replay._result import ReplayResult

    result = ReplayResult(
        replay_id="r", replay_of_run_id="x", mode="mocked", status="success",
        start_time="t", end_time="t", duration_ms=1, policy_flags_used=[], env_warnings=[],
        fidelity=real_faithful_block(),
    )
    facet = _fidelity_facet(result)
    assert facet is not None
    return facet


class TestLegacyMatchWithoutComparison:
    """A signed ``exact`` / ``semantic-match`` with no comparison behind it is readable but
    is not equivalence support: the gate is here, not at signature verification."""

    @staticmethod
    def _state(tmp_path: Path, **kw: Any) -> tuple[BackingState, Any]:
        cap = _capsule(tmp_path)
        pub = write_replay(cap, tmp_path / "keys", **kw)
        case = SafetyCaseCompiler(replay_public_keys=[pub]).build(cap, "eu-ai-act-annex-iv-v0")
        rec = case.get_claim("C-annex-iv-13")
        assert rec is not None
        return rec.backing_state, case

    def test_signed_exact_is_not_support(self, tmp_path: Path) -> None:
        state, case = self._state(tmp_path, match="exact", mode="exact")
        assert state is BackingState.UNKNOWN
        root = case.get_claim(case.top_claim_id)
        assert root is not None
        assert root.backing_state is not BackingState.SUPPORTED

    @pytest.mark.parametrize("mode", ["exact", "forensic", "semantic", "intervention"])
    def test_semantic_match_from_a_mode_that_compares_nothing_is_not_support(
        self, tmp_path: Path, mode: str
    ) -> None:
        state, _ = self._state(tmp_path, match="semantic-match", mode=mode)
        assert state is BackingState.UNKNOWN

    def test_mocked_semantic_match_without_a_fidelity_block_is_not_support(
        self, tmp_path: Path
    ) -> None:
        state, _ = self._state(tmp_path, match="semantic-match", mode="mocked", fidelity=None)
        assert state is BackingState.UNKNOWN

    @pytest.mark.parametrize(
        "fidelity",
        [
            {"verdict": "faithful", "checks": []},
            {"verdict": "faithful", "checks": [["exit_code", True, 0, 0]]},
            {**agreeing_rows(), "checks": agreeing_rows()["checks"][1:]},
            {"verdict": "faithful"},
            "faithful",
        ],
    )
    def test_a_fidelity_block_that_does_not_show_agreement_is_not_support(
        self, tmp_path: Path, fidelity: Any
    ) -> None:
        state, _ = self._state(
            tmp_path, match="semantic-match", mode="mocked", fidelity=fidelity
        )
        assert state is BackingState.UNKNOWN

    @pytest.mark.parametrize(
        "fidelity",
        [
            {"verdict": "faithful", "checks": [["stdout_normalized_sha256", False, "a", "b"]]},
            {"verdict": "diverged", "checks": agreeing_rows()["checks"]},
        ],
    )
    def test_a_fidelity_block_that_shows_a_difference_contests(
        self, tmp_path: Path, fidelity: Any
    ) -> None:
        state, _ = self._state(
            tmp_path, match="semantic-match", mode="mocked", fidelity=fidelity
        )
        assert state is BackingState.CONTESTED

    def test_a_faithful_block_as_a_replay_emits_it_is_support(self, tmp_path: Path) -> None:
        # null checks (unrecorded file effects, tool-result echo) and an advisory difference
        # do not stop a faithful verdict, so they do not stop the record counting
        state, _ = self._state(
            tmp_path,
            match="semantic-match",
            mode="mocked",
            fidelity=_real_faithful_block_rows(),
        )
        assert state is BackingState.SUPPORTED

    def test_bit_exact_class_string_in_the_predicate_is_not_support(self, tmp_path: Path) -> None:
        state, _ = self._state(
            tmp_path, match="not-compared", mode="exact", determinism_class="BIT_EXACT"
        )
        assert state is BackingState.UNKNOWN

    def test_mismatch_still_contests(self, tmp_path: Path) -> None:
        state, _ = self._state(tmp_path, match="mismatch", mode="mocked")
        assert state is BackingState.CONTESTED


class TestResidualRiskHonesty:
    def test_residual_risk_defaults_not_quantified_null(self, tmp_path: Path) -> None:
        cap = _capsule(tmp_path)
        _exact_replay(cap)
        case = SafetyCaseCompiler().build(cap, "clymer-generic-v0")
        assert case.residual_risk is not None
        assert case.residual_risk.value is None
        assert case.residual_risk.basis.value == "not-quantified"
        assert "0.75" in case.residual_risk.caveat or case.residual_risk.caveat


class TestArtifactBinding:
    def test_evidence_ref_digest_matches_file(self, tmp_path: Path) -> None:
        cap = _capsule(tmp_path)
        _exact_replay(cap)
        case = SafetyCaseCompiler().build(cap, "clymer-generic-v0")
        ev = next(
            n
            for n in case.nodes
            if getattr(n, "evidence_kind", None) == EvidenceKind.REPLAY_ATTESTATION
        )
        artifact = cap / ev.artifact_ref.path_in_bundle
        actual = "sha256:" + hashlib.sha256(artifact.read_bytes()).hexdigest()
        assert ev.artifact_ref.sha256 == actual


class TestTemplates:
    @pytest.mark.parametrize(
        "template_id",
        ["clymer-generic-v0", "eu-ai-act-annex-iv-v0", "nist-ai-rmf-v0"],
    )
    def test_all_templates_round_trip(
        self, tmp_path: Path, template_id: str, schema_validator
    ) -> None:
        cap = _capsule(tmp_path)
        _completeness(cap)
        case = SafetyCaseCompiler().build(cap, template_id)
        schema_validator.validate(case.to_record())
        assert case.template_id == template_id
        # case_hash is set and recomputes
        assert case.case_hash == case.compute_case_hash()

    def test_unknown_template_raises(self, tmp_path: Path) -> None:
        from novafabric.safetycase.templates import TemplateError

        with pytest.raises(TemplateError):
            SafetyCaseCompiler().build(_capsule(tmp_path), "no-such-v9")


class TestNoNakedClaims:
    def test_compiled_eval_leaf_always_carries_process_evidence(
        self, tmp_path: Path
    ) -> None:
        cap = _capsule(tmp_path)
        _contested_judge_eval(cap, kappa=0.8)
        case = SafetyCaseCompiler().build(cap, "clymer-generic-v0")
        ev = next(
            n
            for n in case.nodes
            if getattr(n, "evidence_kind", None) == EvidenceKind.JUDGE_AGGREGATE
        )
        assert ev.eval_context is not None
        assert ev.eval_context.process_evidence_ref


def test_created_by_names_the_installed_novafabric_version(tmp_path: Path) -> None:
    """L6/L7 sweep: a safety case names the NovaFabric that compiled it, not "0.1.0"."""
    import novafabric

    case = SafetyCaseCompiler().build(_capsule(tmp_path), "clymer-generic-v0")
    assert case.created_by.name == "novafabric"
    assert case.created_by.version == novafabric.__version__
    pinned = tmp_path / "pinned"
    pinned.mkdir()
    assert SafetyCaseCompiler(producer_version="9.9.9").build(
        _capsule(pinned), "clymer-generic-v0"
    ).created_by.version == "9.9.9"
