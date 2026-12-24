"""The promotion dossier lists what is missing or unverified and changes nothing."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import yaml

from novafabric.capture.finalize import evidence_digests
from novafabric.promote.bundle_store import PromoteBundleStore
from novafabric.promote.capsule_digest import capsule_content_digest
from novafabric.promote.dossier import NOT_ASSESSED, build_dossier
from novafabric.promote.policy_store import PolicyStore
from novafabric.promote.predicates import (
    APPROVAL_PAYLOAD_TYPE,
    PROPOSAL_PAYLOAD_TYPE,
    PromoteTrust,
    build_approval_predicate,
    build_policy_predicate,
    build_proposal_predicate,
    sign_promote_envelope,
)
from novafabric.trust.novaseal import KeyConfig, NovaSeal

FIXTURE_KEYS = Path(__file__).parent.parent / "fixtures" / "promote" / "keys"
TRUST = PromoteTrust((), insecure_self_signed=True)


def _sealed(tmp_path: Path, run_id: str, model: str) -> Path:
    capsule = tmp_path / run_id
    capsule.mkdir()
    (capsule / "model-calls.jsonl").write_text(json.dumps({"gen_ai.request.model": model}) + "\n")
    manifest: dict[str, Any] = {
        "run_id": run_id,
        "status": "success",
        "evidence_digests": evidence_digests(capsule),
    }
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    config = KeyConfig(
        profile="local",
        key_path=str(FIXTURE_KEYS / "proposer.pem"),
        cert_path=str(FIXTURE_KEYS / "proposer_cert.pem"),
    )
    with NovaSeal(config=config, tsa_url="", db_path=str(tmp_path / "log.db")) as sealer:
        bundle = sealer.seal(manifest)
    seal_dir = capsule / ".seal"
    seal_dir.mkdir()
    (seal_dir / "manifest.dsse").write_bytes(bundle.dsse_envelope)
    (seal_dir / "manifest.dsse.tsr").write_bytes(bundle.tsr)
    (seal_dir / "log-entry.json").write_text(json.dumps(bundle.log_entry))
    return capsule


def _approve(tmp_path: Path, capsule: Path) -> tuple[PolicyStore, PromoteBundleStore]:
    policy_store = PolicyStore(tmp_path / "policy.db")
    bundle_store = PromoteBundleStore(tmp_path / "data")
    version = str(policy_store.put(json.dumps(build_policy_predicate(["proposer"], ["approver"]))))
    proposal = sign_promote_envelope(
        json.dumps(
            build_proposal_predicate(
                capsule_id=capsule.name,
                capsule_digest_hex=capsule_content_digest(capsule),
                target_env="staging",
                justification="Ready after the full review cycle.",
                proposer_subject="proposer",
                policy_version=version,
            )
        ).encode(),
        PROPOSAL_PAYLOAD_TYPE,
        FIXTURE_KEYS / "proposer.pem",
        FIXTURE_KEYS / "proposer_cert.pem",
    )
    proposal_uuid = bundle_store.put_proposal(capsule.name, proposal)
    time.sleep(0.05)
    approval = sign_promote_envelope(
        json.dumps(build_approval_predicate(proposal, "approved", "approver")).encode(),
        APPROVAL_PAYLOAD_TYPE,
        FIXTURE_KEYS / "approver.pem",
        FIXTURE_KEYS / "approver_cert.pem",
    )
    bundle_store.put_approval(capsule.name, approval, proposal_uuid)
    return policy_store, bundle_store


def _files(*roots: Path) -> dict[str, bytes]:
    return {str(p): p.read_bytes() for root in roots for p in root.rglob("*") if p.is_file()}


def test_a_sealed_approved_candidate_is_reported_and_nothing_changes(tmp_path: Path) -> None:
    baseline = _sealed(tmp_path, "run-base", "m1")
    candidate = _sealed(tmp_path, "run-cand", "m2")
    policy, bundles = _approve(tmp_path, candidate)
    before = _files(baseline, candidate, tmp_path / "data")

    dossier = build_dossier(
        candidate, baseline, policy_store=policy, bundle_store=bundles, trust=TRUST
    )

    assert dossier.candidate.verification == "verified", dossier.candidate.errors
    assert dossier.baseline is not None and dossier.baseline.verification == "verified"
    assert (dossier.approval.status, dossier.approval.approver) == ("approved", "approver")
    assert dossier.diff.status == "compared"
    assert dossier.diff.summary["changed"] == 1
    # Self-signed signers are reported, never silently accepted.
    assert "candidate: not anchored: identity-self-asserted" in dossier.gaps
    assert any("self-asserted (no trust root)" in gap for gap in dossier.gaps)
    assert dossier.not_assessed == NOT_ASSESSED
    json.dumps(dossier.as_dict())
    assert _files(baseline, candidate, tmp_path / "data") == before


def test_missing_and_tampered_evidence_is_listed_and_nothing_passes(tmp_path: Path) -> None:
    candidate = _sealed(tmp_path, "run-cand", "m2")
    policy, bundles = _approve(tmp_path, candidate)
    (candidate / "model-calls.jsonl").write_text('{"model": "swapped"}\n')

    dossier = build_dossier(candidate, policy_store=policy, bundle_store=bundles, trust=TRUST)

    assert dossier.candidate.verification == "failed"
    assert dossier.baseline is None
    assert dossier.diff.status == "not_compared"
    assert any(gap.startswith("candidate: failed") for gap in dossier.gaps)
    assert any(gap.startswith("baseline: none") for gap in dossier.gaps)

    baseline = _sealed(tmp_path, "run-base", "m1")
    against = build_dossier(candidate, baseline, trust=TRUST)
    assert against.diff.status == "not_compared" and against.diff.summary == {}
    assert any(gap.startswith("diff: a capsule is missing or failed") for gap in against.gaps)

    absent = build_dossier(tmp_path / "nowhere", tmp_path / "also-nowhere")
    assert absent.candidate.verification == "missing"
    assert absent.approval.status == "not_checked"
    assert absent.approval.approver is None
    assert absent.diff.status == "not_compared"


def test_an_unsealed_candidate_without_approval_is_listed(tmp_path: Path) -> None:
    candidate = tmp_path / "run-plain"
    candidate.mkdir()
    (candidate / "capsule.yaml").write_text("run_id: run-plain\n")

    dossier = build_dossier(
        candidate,
        policy_store=PolicyStore(tmp_path / "policy.db"),
        bundle_store=PromoteBundleStore(tmp_path / "data"),
        trust=TRUST,
    )

    assert dossier.candidate.verification == "unsealed"
    assert dossier.approval.status == "failed"
    assert dossier.approval.approver is None
