"""ADR-0095 slice C1 — verifier: re-verify artifact hashes, recompute case_hash, I1.

The verifier re-checks each Evidence ``artifact_ref`` digest against the capsule,
recomputes the ``case_hash``, and asserts invariant I1 (no naked claims). A tampered
artifact or a mutated case body yields a non-zero exit code; an honest case yields 0.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from novafabric.safetycase.compiler import SafetyCaseCompiler
from novafabric.safetycase.models import (
    ArtifactRef,
    BackingState,
    Claim,
    ClaimKind,
    Evidence,
    EvidenceKind,
)
from novafabric.safetycase.templates import KNOWN_TEMPLATE_IDS
from novafabric.safetycase.verifier import verify_exit_code, verify_safety_case

from ._replay import write_replay


def _write(path: Path, payload: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2))


def _capsule(tmp_path: Path) -> Path:
    cap = tmp_path / "01HXAY7M5JZ8R7K4P9DPBYK2WX"
    cap.mkdir()
    (cap / "capsule.yaml").write_text("run_id: 01HXAY7M5JZ8R7K4P9DPBYK2WX\n")
    _write(
        cap / "attestations" / "reperformance.json",
        {"run_id": cap.name, "match": "exact", "replay_mode": "exact"},
    )
    _write(cap / "completeness.json", {"run_id": cap.name, "event_counts": {"x": 1}})
    return cap


class TestHonestCase:
    def test_clean_case_verifies(self, tmp_path: Path) -> None:
        cap = _capsule(tmp_path)
        case = SafetyCaseCompiler().build(cap, "clymer-generic-v0")
        verdict = verify_safety_case(case, cap)
        assert verdict.ok
        assert verdict.artifact_failures == []
        assert verdict.case_hash_ok
        assert verdict.i1_ok
        assert verify_exit_code(verdict) == 0


class TestTamper:
    def test_tampered_artifact_hash_fails(self, tmp_path: Path) -> None:
        cap = _capsule(tmp_path)
        case = SafetyCaseCompiler().build(cap, "clymer-generic-v0")
        # tamper with the bound replay artifact after compilation
        (cap / "attestations" / "reperformance.json").write_text('{"match": "exact"}')
        verdict = verify_safety_case(case, cap)
        assert not verdict.ok
        assert verdict.artifact_failures
        assert verify_exit_code(verdict) != 0

    def test_missing_artifact_fails(self, tmp_path: Path) -> None:
        cap = _capsule(tmp_path)
        case = SafetyCaseCompiler().build(cap, "clymer-generic-v0")
        (cap / "completeness.json").unlink()
        verdict = verify_safety_case(case, cap)
        assert not verdict.ok
        assert any("completeness" in f for f in verdict.artifact_failures)

    def test_mutated_case_hash_fails(self, tmp_path: Path) -> None:
        cap = _capsule(tmp_path)
        case = SafetyCaseCompiler().build(cap, "clymer-generic-v0")
        # mutate the body without recomputing the hash
        tampered = case.model_copy(update={"top_claim_id": "C-evil"})
        verdict = verify_safety_case(tampered, cap)
        assert not verdict.case_hash_ok
        assert not verdict.ok


class TestI1Gauntlet:
    def test_naked_claim_detected(self, tmp_path: Path) -> None:
        # construct a case whose claim references no evidence and no children but is
        # not flagged UNSUPPORTED — the verifier must catch this naked claim.
        cap = _capsule(tmp_path)
        case = SafetyCaseCompiler().build(cap, "clymer-generic-v0")
        leaf = case.get_claim("C-logging")
        assert leaf is not None
        # forge a SUPPORTED naked claim
        forged = leaf.model_copy(
            update={
                "backing_state": BackingState.SUPPORTED,
                "children": [],
                "evidence_ids": [],
            }
        )
        nodes = [forged if getattr(n, "id", None) == "C-logging" else n for n in case.nodes]
        tampered = case.model_copy(update={"nodes": nodes}).with_case_hash()
        verdict = verify_safety_case(tampered, cap)
        assert not verdict.i1_ok
        assert not verdict.ok

    def test_external_evidence_skipped(self, tmp_path: Path) -> None:
        # an evidence node with path_in_bundle=None (external) is not hash-checked
        cap = _capsule(tmp_path)
        ev = Evidence(
            id="E-ext",
            evidence_kind=EvidenceKind.SEAL,
            artifact_ref=ArtifactRef(
                kind="seal", path_in_bundle=None, external_id="rekor:1", sha256="sha256:" + "a" * 64
            ),
        )
        claim = Claim(
            id="C-root",
            statement="x",
            claim_kind=ClaimKind.PROCESS,
            backing_state=BackingState.SUPPORTED,
            evidence_ids=["E-ext"],
        )
        from novafabric.safetycase.models import (
            ProducerInfo,
            SafetyCase,
            Subject,
            SubjectKind,
        )

        case = SafetyCase(
            case_id="01HXAY7M5JZ8R7K4P9DPBYK2WX",
            created_at="2026-06-19T12:00:00Z",
            created_by=ProducerInfo(name="novafabric", version="0.1.0"),
            template_id="clymer-generic-v0",
            subject=Subject(
                kind=SubjectKind.RUN_CAPSULE,
                run_ids=["01HXAY7M5JZ8R7K4P9DPBYK2WX"],
                # The verifier binds the case to the capsule it is given (misc-1-03).
                capsule_hash="sha256:"
                + hashlib.sha256((cap / "capsule.yaml").read_bytes()).hexdigest(),
            ),
            top_claim_id="C-root",
            nodes=[claim, ev],
        ).with_case_hash()
        verdict = verify_safety_case(case, cap)
        assert verdict.ok


def _restate(case, states: dict[str, BackingState]):
    """The case with those claims' states replaced and ``case_hash`` recomputed."""
    nodes = [
        n.model_copy(update={"backing_state": states[n.id]})
        if isinstance(n, Claim) and n.id in states
        else n
        for n in case.nodes
    ]
    return case.model_copy(update={"nodes": nodes}).with_case_hash()


class TestStatesFollowTheTree:
    def test_leaf_state_is_read_against_its_evidence(self, tmp_path: Path) -> None:
        cap = _capsule(tmp_path)
        case = SafetyCaseCompiler().build(cap, "clymer-generic-v0")
        # no eval results in this capsule
        edited = _restate(case, {"C-harm-avoidance": BackingState.SUPPORTED})
        verdict = verify_safety_case(edited, cap)
        assert any(f.startswith("C-harm-avoidance") and "naked" in f for f in verdict.i1_failures)
        assert verify_exit_code(verdict) == 5

    def test_parent_state_is_read_against_its_children(self, tmp_path: Path) -> None:
        cap = _capsule(tmp_path)
        case = SafetyCaseCompiler().build(cap, "clymer-generic-v0")
        edited = _restate(case, {"C-root": BackingState.SUPPORTED})
        verdict = verify_safety_case(edited, cap)
        assert any(f.startswith("C-root") and "stronger" in f for f in verdict.i1_failures)
        assert verify_exit_code(verdict) == 5


def _evaluated(tmp_path: Path, *, kappa: float = 0.9, signed: bool = True):
    """A capsule whose three leaves all resolve, and the compiler that trusts it."""
    cap = _capsule(tmp_path)
    keys: tuple[bytes, ...] = (write_replay(cap, tmp_path / "keys"),) if signed else ()
    _write(
        cap / "eval-results" / "unsafe-actions.json",
        {
            "judges": ["a", "b"],
            "inter_judge_agreement": kappa,
            "consensus_verdict": "pass",
            "sample_size": 100,
            "successes": 100,
        },
    )
    _write(
        cap / "completeness.json",
        {"run_id": cap.name, "event_counts": {"x": 1}, "generated_at": "2026-01-01"},
    )
    return cap, SafetyCaseCompiler(replay_public_keys=keys)


class TestCompiledCasesVerify:
    @pytest.mark.parametrize(
        ("kwargs", "root"),
        [
            ({}, BackingState.SUPPORTED),
            ({"signed": False}, BackingState.UNKNOWN),
            ({"kappa": 0.1}, BackingState.CONTESTED),
        ],
    )
    def test_compiled_case_verifies(self, tmp_path: Path, kwargs, root) -> None:
        cap, compiler = _evaluated(tmp_path, **kwargs)
        case = compiler.build(cap, "clymer-generic-v0")
        assert case.get_claim("C-root").backing_state is root
        verdict = verify_safety_case(case, cap)
        assert verdict.i1_failures == []
        assert verify_exit_code(verdict) == 0

    @pytest.mark.parametrize("template_id", KNOWN_TEMPLATE_IDS)
    def test_every_template_verifies(self, tmp_path: Path, template_id: str) -> None:
        cap, compiler = _evaluated(tmp_path)
        verdict = verify_safety_case(compiler.build(cap, template_id), cap)
        assert verdict.i1_failures == []
        assert verify_exit_code(verdict) == 0


class TestTreeComesFromTheTemplate:
    def _assert_i1(self, case, cap: Path, text: str) -> None:
        verdict = verify_safety_case(case.with_case_hash(), cap)
        assert any(text in f for f in verdict.i1_failures), verdict.i1_failures
        assert verify_exit_code(verdict) == 5

    def _built(self, tmp_path: Path):
        cap = _capsule(tmp_path)
        return cap, SafetyCaseCompiler().build(cap, "clymer-generic-v0")

    def test_root_with_evidence_in_place_of_its_strategy(self, tmp_path: Path) -> None:
        cap, case = self._built(tmp_path)
        evidence_id = next(n.id for n in case.nodes if isinstance(n, Evidence))
        update = {
            "backing_state": BackingState.SUPPORTED,
            "children": [],
            "evidence_ids": [evidence_id],
        }
        nodes = [n.model_copy(update=update) if n.id == "C-root" else n for n in case.nodes]
        self._assert_i1(case.model_copy(update={"nodes": nodes}), cap, "stronger than")

    def test_child_claim_removed(self, tmp_path: Path) -> None:
        cap, case = self._built(tmp_path)
        nodes = [n for n in case.nodes if n.id != "C-harm-avoidance"]
        self._assert_i1(case.model_copy(update={"nodes": nodes}), cap, "C-harm-avoidance")

    def test_repeated_claim_id_counts_at_its_weakest(self, tmp_path: Path) -> None:
        cap, case = self._built(tmp_path)
        evidence_id = next(n.id for n in case.nodes if isinstance(n, Evidence))
        stronger = case.get_claim("C-harm-avoidance").model_copy(
            update={"backing_state": BackingState.SUPPORTED, "evidence_ids": [evidence_id]}
        )
        edited = _restate(
            case.model_copy(update={"nodes": [*case.nodes, stronger]}),
            {"C-root": BackingState.UNKNOWN},
        )
        # _restate must not touch the repeated claim
        self._assert_i1(edited, cap, "stronger than")

    def test_unknown_template(self, tmp_path: Path) -> None:
        cap, case = self._built(tmp_path)
        self._assert_i1(case.model_copy(update={"template_id": "other-v0"}), cap, "other-v0")


def test_a_case_that_names_no_artifact_does_not_claim_to_have_verified_any(
    tmp_path: Path,
) -> None:
    cap = tmp_path / "01HXAY7M5JZ8R7K4P9DPBYK2WX"
    cap.mkdir()
    (cap / "capsule.yaml").write_text("run_id: 01HXAY7M5JZ8R7K4P9DPBYK2WX\n")
    case = SafetyCaseCompiler().build(cap, "clymer-generic-v0")
    assert not [n for n in case.nodes if isinstance(n, Evidence)]
    verdict = verify_safety_case(case, cap)
    assert verdict.ok and verdict.checked_artifacts == 0
    assert "artifacts verified" not in verdict.summary()
    assert "none was checked" in verdict.summary()
