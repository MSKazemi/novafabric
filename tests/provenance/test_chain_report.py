"""Checkpoint-chain report (ADR-0152 D2 / NF-202, NF-206) behind ``nova model chain``."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml

from novafabric.provenance.chain_report import (
    BOUNDARY_LINE,
    NOT_CHECKED,
    chain_report,
)
from novafabric.provenance.model_provenance import (
    MAX_CHAIN_HOPS,
    CheckpointHop,
    CheckpointStage,
    FingerprintCheck,
    ModelProvenanceFacet,
    VerificationFlags,
    WeightFingerprint,
    chain_head,
    facet_from_capsule,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "model-chain"

A, B, C, D, E = ("sha256:" + ch * 64 for ch in "abcde")


def _hop(
    stage: CheckpointStage, cid: str, digest: str, parent: Any = None, **extra: Any
) -> CheckpointHop:
    return CheckpointHop(
        stage=stage, checkpoint_id=cid, checkpoint_digest=digest, parent=parent, **extra
    )


def _line() -> list[CheckpointHop]:
    return [
        _hop("base", "base-8b", A),
        _hop("sft", "sft-v3", B, A),
        _hop("rlhf", "rlhf-v3", C, B),
    ]


def _facet(hops: list[CheckpointHop] | None, **extra: Any) -> ModelProvenanceFacet:
    return ModelProvenanceFacet(model_id="example-org/chat-8b", checkpoint_chain=hops, **extra)


def _codes(facet: ModelProvenanceFacet) -> list[str]:
    return [f.code for f in chain_report(facet).findings]


def _fixture_facet(name: str) -> ModelProvenanceFacet | None:
    manifest = yaml.safe_load((FIXTURES / name / "capsule.yaml").read_text(encoding="utf-8"))
    return facet_from_capsule(manifest)


# ------------------------------------------------------------------- golden fixtures


class TestGoldenFixtures:
    def test_valid_fixture_is_unbound(self) -> None:
        report = chain_report(_fixture_facet("valid"))
        assert report.findings == []
        assert report.status == "unbound"
        assert report.hops == 3
        assert report.head_recorded is None
        assert report.head_checked is False
        assert report.head_computed is not None
        assert report.fingerprint_pinned is True
        assert report.flags.chain_walk_ok is True
        assert report.flags.acyclic is True
        assert report.flags.no_broken_parent is True
        assert report.flags.fingerprint_pinned is True

    def test_broken_parent_fixture_names_the_hop(self) -> None:
        report = chain_report(_fixture_facet("broken-parent"))
        assert report.status == "broken"
        assert [(f.code, f.checkpoint_id) for f in report.findings] == [
            ("broken_parent", "rlhf-v3")
        ]
        assert E in report.findings[0].detail
        assert report.flags.no_broken_parent is False
        assert report.flags.chain_walk_ok is False

    def test_head_mismatch_fixture(self) -> None:
        report = chain_report(_fixture_facet("head-mismatch"))
        assert report.status == "broken"
        assert [f.code for f in report.findings] == ["head_mismatch"]
        assert report.head_recorded == "sha256:" + "0" * 64
        assert report.head_checked is True

    def test_malformed_fixture_does_not_parse(self) -> None:
        with pytest.raises(ValueError):
            _fixture_facet("malformed")


# ------------------------------------------------------------------- statuses


class TestStatus:
    def test_no_facet_is_absent(self) -> None:
        report = chain_report(None)
        assert report.status == "absent"
        assert report.model_id is None
        assert report.flags == VerificationFlags()

    def test_facet_without_a_chain_is_absent(self) -> None:
        report = chain_report(_facet(None, model_signing_ref=D))
        assert report.status == "absent"
        assert report.hops == 0
        assert report.head_computed is None
        assert report.flags.chain_walk_ok is None

    def test_chain_with_its_head_is_intact(self) -> None:
        hops = _line()
        report = chain_report(_facet(hops, checkpoint_chain_head=chain_head(hops)))
        assert report.findings == []
        assert report.status == "intact"
        assert report.head_checked is True
        assert report.head_computed == report.head_recorded

    def test_chain_without_a_head_is_unbound_not_intact(self) -> None:
        report = chain_report(_facet(_line()))
        assert report.status == "unbound"

    def test_merge_hop_with_two_parents_is_intact(self) -> None:
        hops = [
            _hop("base", "base-a", A),
            _hop("base", "base-b", B),
            _hop("merged", "merge-1", C, [A, B]),
        ]
        report = chain_report(_facet(hops, checkpoint_chain_head=chain_head(hops)))
        assert report.status == "intact"
        assert report.chain[2].parents == [A, B]


# ----------------------------------------------------------------------- walk


class TestWalk:
    def test_cycle(self) -> None:
        hops = [_hop("sft", "x", A, B), _hop("rlhf", "y", B, A)]
        report = chain_report(_facet(hops))
        assert [f.code for f in report.findings] == ["cycle"]
        assert report.flags.acyclic is False
        assert report.flags.no_broken_parent is True

    def test_self_parent_is_a_cycle(self) -> None:
        assert _codes(_facet([_hop("sft", "x", A, A)])) == ["cycle"]

    def test_duplicate_checkpoint_digest(self) -> None:
        hops = [_hop("base", "base-8b", A), _hop("sft", "sft-v3", A, A)]
        report = chain_report(_facet(hops))
        assert [f.code for f in report.findings] == ["duplicate_checkpoint"]
        assert report.flags.chain_walk_ok is False
        assert report.flags.acyclic is None

    def test_parent_stored_after_its_child(self) -> None:
        hops = [_hop("sft", "sft-v3", B, A), _hop("base", "base-8b", A)]
        report = chain_report(_facet(hops))
        assert [(f.code, f.checkpoint_id) for f in report.findings] == [
            ("parent_not_earlier", "sft-v3")
        ]
        assert report.status == "broken"
        # The library's walk reorders and passes; the stored order is what fails.
        assert report.flags.chain_walk_ok is True

    def test_chain_too_large(self) -> None:
        hops = [
            _hop("base", f"h{i}", f"sha256:{i:064x}") for i in range(MAX_CHAIN_HOPS + 1)
        ]
        report = chain_report(_facet(hops, checkpoint_chain_head=A))
        assert [f.code for f in report.findings] == ["chain_too_large"]
        assert report.head_computed is None
        assert report.head_checked is False


# ----------------------------------------------------------------------- head


class TestHead:
    def test_dropped_tail_hop_is_caught_by_the_head(self) -> None:
        full = _line()
        truncated = full[:2]
        report = chain_report(_facet(truncated, checkpoint_chain_head=chain_head(full)))
        assert [f.code for f in report.findings] == ["head_mismatch"]

    def test_edited_hop_is_caught_by_the_head(self) -> None:
        hops = _line()
        head = chain_head(hops)
        hops[2] = _hop("rlhf", "rlhf-v3", C, B, attestation_ref="oci://registry.example/x")
        assert _codes(_facet(hops, checkpoint_chain_head=head)) == ["head_mismatch"]

    def test_head_kept_with_the_chain_removed(self) -> None:
        report = chain_report(_facet(None, checkpoint_chain_head=chain_head(_line())))
        assert [f.code for f in report.findings] == ["head_mismatch"]
        assert report.status == "broken"


# --------------------------------------------------------------- fingerprint


class TestFingerprint:
    def test_replay_mismatch_is_a_finding(self) -> None:
        facet = _facet(
            _line(),
            weight_fingerprint=WeightFingerprint(
                fingerprint_scheme="model_signing_manifest", fingerprint_digest=D
            ),
            fingerprint_check=FingerprintCheck(
                status="mismatch", pinned_digest=D, observed_digest=E
            ),
        )
        report = chain_report(facet)
        assert [f.code for f in report.findings] == ["fingerprint_mismatch"]
        assert D in report.findings[0].detail and E in report.findings[0].detail
        assert report.fingerprint_status == "mismatch"

    def test_unpinned_replay_is_not_a_mismatch(self) -> None:
        facet = _facet(_line(), fingerprint_check=FingerprintCheck(status="unpinned"))
        report = chain_report(facet)
        assert report.findings == []
        assert report.fingerprint_pinned is False
        assert report.flags.fingerprint_pinned is False


# ------------------------------------------------------------- recorded flags


class TestRecordedFlags:
    def test_recorded_true_contradicted_by_the_walk(self) -> None:
        hops = [_hop("base", "base-8b", A), _hop("sft", "sft-v3", B, E)]
        facet = _facet(hops, verified=VerificationFlags(chain_walk_ok=True, no_broken_parent=True))
        codes = _codes(facet)
        assert codes.count("recorded_flag_contradicted") == 2
        assert "broken_parent" in codes

    def test_recorded_fingerprint_pinned_without_a_pin(self) -> None:
        facet = _facet(_line(), verified=VerificationFlags(fingerprint_pinned=True))
        assert _codes(facet) == ["recorded_flag_contradicted"]

    def test_recorded_flags_that_hold_are_not_findings(self) -> None:
        hops = _line()
        facet = _facet(
            hops,
            checkpoint_chain_head=chain_head(hops),
            verified=VerificationFlags(chain_walk_ok=True, acyclic=True, no_broken_parent=True),
        )
        assert chain_report(facet).status == "intact"


def test_report_carries_boundary_line_and_not_checked() -> None:
    dumped = chain_report(_facet(_line())).model_dump(mode="json")
    assert dumped["boundary_line"] == BOUNDARY_LINE
    assert dumped["not_checked"] == list(NOT_CHECKED)
    assert dumped["flags"]["signature_ok"] is None
