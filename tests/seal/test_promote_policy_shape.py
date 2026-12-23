"""A stored promotion policy the verifier cannot honour in full passes nothing.

``verify_sod`` read the policy's keys with ``.get``: a string instead of a list matched
signers by substring, ``approval_threshold: 2`` passed on one approval, a mistyped key
was ignored, and a policy without ``bypass_valid_duration_hours`` let a bypass run for
any length of time.
"""

from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from novafabric.promote.bundle_store import PromoteBundleStore
from novafabric.promote.policy_store import PolicyStore
from novafabric.promote.predicates import (
    APPROVAL_PAYLOAD_TYPE,
    BYPASS_PAYLOAD_TYPE,
    PROPOSAL_PAYLOAD_TYPE,
    build_approval_predicate,
    build_bypass_predicate,
    build_policy_predicate,
    build_proposal_predicate,
)
from novafabric.promote.verifier import VerifyResult, verify_sod

from .test_promote_trust_root import CAPSULE, REASON, Pki, _trust


@pytest.fixture()
def pki(tmp_path: Path) -> Pki:
    return Pki(tmp_path)


def _verify_chain(pki: Pki, policy: dict[str, Any]) -> VerifyResult:
    """Alice proposes, bob approves, under *policy*."""
    policies = PolicyStore(pki.tmp / "policy.db")
    version = policies.put(json.dumps(policy))
    bundles = PromoteBundleStore(pki.tmp)
    proposal = pki.sign(
        pki.identity("alice"),
        build_proposal_predicate(CAPSULE, "a" * 64, "production", REASON, "alice", str(version)),
        PROPOSAL_PAYLOAD_TYPE,
    )
    proposal_uuid = bundles.put_proposal(CAPSULE, proposal)
    time.sleep(0.01)
    approval = pki.sign(
        pki.identity("bob"),
        build_approval_predicate(proposal, "approved", "bob"),
        APPROVAL_PAYLOAD_TYPE,
    )
    bundles.put_approval(CAPSULE, approval, proposal_uuid)
    return verify_sod(CAPSULE, policies, bundles, trust=_trust(pki))


def test_a_whole_policy_passes(pki: Pki) -> None:
    result = _verify_chain(pki, build_policy_predicate(["alice"], ["bob"]))
    assert result.passed, result.message


@pytest.mark.parametrize(
    ("change", "says"),
    [
        ({"approver_key_ids": "bobby"}, "approver_key_ids"),
        ({"proposer_key_ids": "malice"}, "proposer_key_ids"),
        ({"approval_threshold": 2}, "approval_threshold"),
        ({"aproval_threshold": 2}, "aproval_threshold"),
    ],
    ids=["approvers-string", "proposers-string", "two-approvals", "mistyped-key"],
)
def test_a_policy_that_cannot_be_honoured_is_refused(
    pki: Pki, change: dict[str, Any], says: str
) -> None:
    result = _verify_chain(pki, build_policy_predicate(["alice"], ["bob"]) | change)
    assert not result.passed
    assert result.exit_code == 3
    assert says in result.message


@pytest.mark.parametrize("hours", [None, "24", True], ids=["absent", "text", "boolean"])
def test_no_bypass_is_honoured_without_a_window_limit(pki: Pki, hours: object) -> None:
    policy = build_policy_predicate(["alice"], ["bob"])
    del policy["bypass_valid_duration_hours"]
    if hours is not None:
        policy["bypass_valid_duration_hours"] = hours
    policies = PolicyStore(pki.tmp / "policy.db")
    policies.put(json.dumps(policy))
    bundles = PromoteBundleStore(pki.tmp)
    until = (datetime.now(UTC) + timedelta(days=365)).isoformat()
    predicate = build_bypass_predicate(CAPSULE, "a" * 64, "production", REASON, "bob", until, [])
    bundles.put_bypass(
        CAPSULE, pki.sign(pki.identity("bob"), predicate, BYPASS_PAYLOAD_TYPE), until
    )
    result = verify_sod(CAPSULE, policies, bundles, trust=_trust(pki), require_bypass_audit=False)
    assert not result.passed
    assert not result.bypass_used
