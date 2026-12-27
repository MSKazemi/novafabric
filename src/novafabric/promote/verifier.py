"""Five-check SoD verifier for capsule promote bundles."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from novafabric.promote.bundle_store import PromoteBundleStore, audit_log_damage
from novafabric.promote.capsule_digest import (
    CapsuleDigestError,
    check_evidence_files,
    id_stand_in_digest,
    read_signed_manifest,
)
from novafabric.promote.exceptions import (
    BundleNotFoundError,
    DamagedBundleError,
    PolicyNotFoundError,
)
from novafabric.promote.policy_store import PolicyStore
from novafabric.promote.predicates import (
    APPROVAL_PAYLOAD_TYPE,
    BYPASS_PAYLOAD_TYPE,
    POLICY_PAYLOAD_TYPE,
    PROPOSAL_PAYLOAD_TYPE,
    EnvelopeError,
    PromoteTrust,
    bypass_limit,
    envelope_digest,
    envelope_signer_key,
    verify_promote_envelope,
)

log = logging.getLogger(__name__)

#: ``=1`` waives the bypass audit-entry check (review r8), for verifying a bundle
#: store copied without the audit log it was written to. Never the default.
PROMOTE_BYPASS_AUDIT_OPTIONAL_ENV = "NOVAFABRIC_PROMOTE_BYPASS_AUDIT_OPTIONAL"


@dataclass
class VerifyResult:
    passed: bool
    # 0=pass; 3-7 per check; 8=missing approval; 9=missing proposal;
    # 10=the capsule is absent, or not the one that was proposed (cli-b-01), or its
    # evidence files are not those its capsule.yaml lists;
    # 11=the proposal or approval bundle file is damaged
    exit_code: int
    message: str
    bypass_used: bool = field(default=False)
    #: True when the signed capsule digest was recomputed from the capsule itself.
    #: False means the caller passed no ``capsule_dir``: nothing bound the approval
    #: to the capsule's content, and a caller must say so.
    content_checked: bool = field(default=False)
    #: The approver identity the five checks accepted. None on any failure and on
    #: a bypass, where nobody approved.
    approver_subject: str | None = None
    #: On a pass, the ``target_environment`` the proposal (or the bypass) was signed
    #: for. It is reported, not checked: the caller knows where it promotes to.
    target_environment: str | None = None
    #: Set when ``message`` names a path on this host, or quotes a library or stored
    #: content nobody has vouched for yet: what a server answers instead.
    #: ``message`` stays complete, for the operator and the CLI.
    public_message: str | None = None
    #: True when every file listed in the capsule's ``evidence_digests`` was read again
    #: and matches.
    evidence_checked: bool = field(default=False)
    #: On a pass where it is False, why no file was compared; ``message`` says it too.
    evidence_not_checked: str | None = None


def _with_evidence(
    result: VerifyResult, capsule_dir: Path | None, manifest: bytes | None
) -> VerifyResult:
    """The pass *result*, as far as the capsule's evidence files bear it out.

    Run last, so the file names a failure gives come from a manifest whose digest a
    trusted, authorised signer signed.
    """
    if capsule_dir is None or manifest is None:
        not_checked: str | None = "no capsule directory was given"
    else:
        check = check_evidence_files(capsule_dir, manifest)
        if check.failure is not None:
            log.warning(check.failure)
            return VerifyResult(passed=False, exit_code=10, message=check.failure)
        not_checked = check.not_checked
    if not_checked is None:
        return replace(result, evidence_checked=True)
    return replace(
        result,
        message=f"{result.message}; evidence files not checked: {not_checked}",
        evidence_not_checked=not_checked,
    )


def _refused(exit_code: int, prefix: str, exc: Exception) -> VerifyResult:
    """Log and return the refusal *prefix*: *exc*, with its public text if it needs one."""
    message = f"{prefix}: {exc}"
    log.warning(message)
    public = exc.public_message if isinstance(exc, EnvelopeError) else None
    return VerifyResult(
        passed=False,
        exit_code=exit_code,
        message=message,
        public_message=None if public is None else f"{prefix}: {public}",
    )


def verify_sod(
    capsule_id: str,
    policy_store: PolicyStore,
    bundle_store: PromoteBundleStore,
    offline: bool = False,
    *,
    trust: PromoteTrust | None = None,
    require_bypass_audit: bool | None = None,
    capsule_dir: Path | None = None,
) -> VerifyResult:
    """Run the five-check SoD verification for a capsule's promote bundles.

    Checks (stop at first failure):
      1. Proposal signature valid; proposer_subject in policy.proposer_key_ids  → exit 3
      2. Approval signature valid; approver_subject in policy.approver_key_ids  → exit 4
      3. proposal_digest in approval == SHA-256(JCS(proposal_envelope))         → exit 5
      4. approver_subject != proposer_subject, and the two signing keys differ
         (no self-approval)                                                     → exit 6
      5. approval.timestamp > proposal.timestamp                                → exit 7

    Missing approval, or a signed decision other than ``approved`` → exit 8
    Missing proposal → exit 9
    A proposal or approval bundle file that cannot be read → exit 11

    With several stored proposals, :func:`governing_proposal` picks the one the
    checks run on.

    A bypass skips the checks only under the conditions of :func:`_active_bypass`.
    ``require_bypass_audit`` (default: on, unless
    ``NOVAFABRIC_PROMOTE_BYPASS_AUDIT_OPTIONAL=1``) also requires its
    ``seal.bypass.create`` audit entry.

    With *capsule_dir* (review cli-b-01) the proposal's — and any bypass's — signed
    ``capsule_digest`` must equal the SHA-256 of that capsule's ``capsule.yaml``
    now; an absent capsule, a changed one, or a digest of the id string (what
    releases up to v0.107.0 signed) exits 10. Without it the result carries
    ``content_checked=False``, and the signed ``capsule_id`` is all that ties the
    proposal to this capsule. That id must always match (exit 10): the directory a
    bundle is stored under is not signed.

    Before a pass, or a bypass, the files listed in that ``capsule.yaml``'s
    ``evidence_digests`` are hashed again; a changed, removed or added-after one exits
    10 and is named. Without *capsule_dir*, or for a manifest that lists no files, the
    result has ``evidence_checked=False`` and its message says ``not checked``.
    """
    # ------------------------------------------------------------------
    # Trust root (ADR-0315): every envelope below is signed by a certificate the
    # envelope itself carries, so its identity means nothing until it chains to a
    # pinned root. Unresolvable configuration fails closed.
    # ------------------------------------------------------------------
    try:
        if trust is None:
            trust = PromoteTrust.resolve()
        trust.require()
    except EnvelopeError as exc:
        return VerifyResult(
            passed=False, exit_code=3, message=str(exc), public_message=exc.public_message
        )

    # ------------------------------------------------------------------
    # Bypass check — a valid, trusted, authorised, unexpired bypass skips SoD
    # ------------------------------------------------------------------
    content_digest: str | None = None
    manifest: bytes | None = None
    if capsule_dir is not None:
        try:
            manifest = read_signed_manifest(capsule_dir)
            content_digest = hashlib.sha256(manifest).hexdigest()
        except CapsuleDigestError as exc:
            return VerifyResult(
                passed=False, exit_code=10, message=str(exc), public_message=exc.public_message
            )
    checked = content_digest is not None

    if require_bypass_audit is None:
        require_bypass_audit = os.environ.get(PROMOTE_BYPASS_AUDIT_OPTIONAL_ENV) != "1"
    bypass = _active_bypass(
        capsule_id, policy_store, bundle_store, trust, require_audit=require_bypass_audit,
        content_digest=content_digest,
    )
    if bypass is not None:
        bypass_msg, bypass_environment = bypass
        return _with_evidence(
            VerifyResult(
                passed=True, exit_code=0, message=bypass_msg, bypass_used=True,
                content_checked=checked, target_environment=bypass_environment,
            ),
            capsule_dir,
            manifest,
        )

    # ------------------------------------------------------------------
    # Load proposal
    # ------------------------------------------------------------------
    proposal_uuids = bundle_store.list_proposals(capsule_id)
    if not proposal_uuids:
        msg = f"No proposal found for capsule {capsule_id!r}"
        log.warning(msg)
        return VerifyResult(passed=False, exit_code=9, message=msg)

    proposal_uuid = governing_proposal(capsule_id, proposal_uuids, bundle_store, trust=trust)

    try:
        proposal_envelope_bytes = bundle_store.get_proposal(capsule_id, proposal_uuid)
    except DamagedBundleError as exc:
        log.warning("%s", exc)
        return VerifyResult(passed=False, exit_code=11, message=str(exc))
    except BundleNotFoundError as exc:  # pragma: no cover — TOCTOU: list succeeded but get failed
        msg = str(exc)
        log.warning(msg)
        return VerifyResult(passed=False, exit_code=9, message=msg)

    # ------------------------------------------------------------------
    # Check 1: Verify proposal envelope + proposer in policy
    # ------------------------------------------------------------------
    try:
        proposal_payload, proposer_subject = verify_promote_envelope(
            proposal_envelope_bytes, PROPOSAL_PAYLOAD_TYPE, trust=trust
        )
    except EnvelopeError as exc:
        return _refused(3, "proposal signature invalid", exc)

    proposal_predicate = signed_object(proposal_payload)
    if proposal_predicate is None:
        msg = f"the signed proposal is not a JSON object: proposal {proposal_uuid!r}"
        log.warning(msg)
        return VerifyResult(passed=False, exit_code=3, message=msg)
    if content_digest is not None:
        problem = _digest_problem(proposal_predicate, capsule_id, content_digest)
        if problem is not None:
            log.warning("proposal for %s: %s", capsule_id, problem)
            return VerifyResult(passed=False, exit_code=10, message=problem)
    signed_id = proposal_predicate.get("capsule_id")
    if signed_id != capsule_id:
        msg = (
            f"the proposal stored for capsule {capsule_id!r} was signed for capsule "
            f"{signed_id!r}"
        )
        log.warning(msg)
        return VerifyResult(passed=False, exit_code=10, message=msg)
    policy_version = _signed_policy_version(proposal_predicate)
    if policy_version is None:
        msg = "the proposal's signed policy_version is not a policy version number"
        log.warning(msg)
        return VerifyResult(passed=False, exit_code=3, message=msg)
    policy_version_str = str(policy_version)

    try:
        policy = _load_policy(policy_store.get_by_version(policy_version), trust)
    except _PolicyShapeError as exc:
        msg = f"policy not usable (version={policy_version_str!r}): {exc}"
        log.warning(msg)
        return VerifyResult(passed=False, exit_code=3, message=msg)
    except (ValueError, PolicyNotFoundError, RecursionError) as exc:
        msg = f"policy not found (version={policy_version_str!r}): {exc}"
        log.warning(msg)
        return VerifyResult(passed=False, exit_code=3, message=msg)
    except EnvelopeError as exc:
        return _refused(3, f"policy signature invalid (version={policy_version_str!r})", exc)

    # Revocation takes effect at once (review replay-lineage-registry-01): the
    # cited policy decides who was entitled when the proposal was made (ADR-0059
    # Proposal-time policy: later GRANTS never apply retroactively), but a signer
    # the policy in force now no longer lists has been revoked and cannot carry a
    # proposal or approval through, however old the policy it cites.
    try:
        current_policy = _load_policy(policy_store.get_latest(), trust)
    except (ValueError, PolicyNotFoundError, EnvelopeError, RecursionError) as exc:
        return _refused(3, "current policy could not be loaded", exc)

    proposer_key_ids: list[str] = policy.get("proposer_key_ids", [])
    if proposer_subject not in proposer_key_ids:
        msg = f"proposer key {proposer_subject!r} not in policy proposer_key_ids"
        log.warning(msg)
        return VerifyResult(passed=False, exit_code=3, message=msg)
    if proposer_subject not in current_policy.get("proposer_key_ids", []):
        msg = (
            f"proposer key {proposer_subject!r} is no longer in the current policy's "
            "proposer_key_ids (revoked since the proposal was made)"
        )
        log.warning(msg)
        return VerifyResult(passed=False, exit_code=3, message=msg)

    # ------------------------------------------------------------------
    # Load approval
    # ------------------------------------------------------------------
    try:
        approval_envelope_bytes = bundle_store.get_approval(capsule_id, proposal_uuid)
    except DamagedBundleError as exc:
        log.warning("%s", exc)
        return VerifyResult(passed=False, exit_code=11, message=str(exc))
    except BundleNotFoundError as exc:
        msg = str(exc)
        log.warning(msg)
        return VerifyResult(passed=False, exit_code=8, message=msg)

    # ------------------------------------------------------------------
    # Check 2: Verify approval envelope + approver in policy
    # ------------------------------------------------------------------
    try:
        approval_payload, approver_subject = verify_promote_envelope(
            approval_envelope_bytes, APPROVAL_PAYLOAD_TYPE, trust=trust
        )
    except EnvelopeError as exc:
        return _refused(4, "approval signature invalid", exc)

    approval_predicate = signed_object(approval_payload)
    if approval_predicate is None:
        msg = "the signed approval is not a JSON object, so it holds no decision"
        log.warning(msg)
        return VerifyResult(passed=False, exit_code=8, message=msg)
    # Review replay-lineage-registry-07: the approver signs a decision; a signed
    # "rejected" is the checker saying no, not an approval of any kind.
    decision = approval_predicate.get("decision")
    if decision != "approved":
        msg = f"the approver did not approve: the signed decision is {decision!r}"
        log.warning(msg)
        return VerifyResult(passed=False, exit_code=8, message=msg)

    approver_key_ids: list[str] = policy.get("approver_key_ids", [])
    if approver_subject not in approver_key_ids:
        msg = f"approver key {approver_subject!r} not in policy approver_key_ids"
        log.warning(msg)
        return VerifyResult(passed=False, exit_code=4, message=msg)
    if approver_subject not in current_policy.get("approver_key_ids", []):
        msg = (
            f"approver key {approver_subject!r} is no longer in the current policy's "
            "approver_key_ids (revoked since the proposal was made)"
        )
        log.warning(msg)
        return VerifyResult(passed=False, exit_code=4, message=msg)

    # ------------------------------------------------------------------
    # Check 3: proposal_digest match
    # ------------------------------------------------------------------
    try:
        expected_digest = envelope_digest(proposal_envelope_bytes)
    except (ValueError, RecursionError) as exc:
        # RFC 8785 cannot represent every JSON number (jcs refuses an integer above
        # 2**53), and jcs gives up on deep nesting that json still reads. An envelope
        # that cannot be canonicalized cannot match any digest, so it fails the digest
        # check; it must not raise out of the verifier.
        public = "proposal envelope is not canonicalizable (RFC 8785)"
        msg = f"{public}: {exc}"  # names the number, which no signature covers
        log.warning(msg)
        return VerifyResult(passed=False, exit_code=5, message=msg, public_message=public)
    signed_digest = approval_predicate.get("proposal_digest")
    actual_digest = signed_digest.get("sha256") if isinstance(signed_digest, dict) else None

    if actual_digest != expected_digest:
        msg = "proposal_digest mismatch"
        log.warning(msg)
        return VerifyResult(passed=False, exit_code=5, message=msg)

    # ------------------------------------------------------------------
    # Check 4: No self-approval
    # ------------------------------------------------------------------
    if approver_subject == proposer_subject:
        msg = "self-approval prohibited"
        log.warning(msg)
        return VerifyResult(passed=False, exit_code=6, message=msg)
    if envelope_signer_key(approval_envelope_bytes) == envelope_signer_key(
        proposal_envelope_bytes
    ):
        msg = (
            f"self-approval prohibited: {proposer_subject!r} and {approver_subject!r} "
            "signed with the same key"
        )
        log.warning(msg)
        return VerifyResult(passed=False, exit_code=6, message=msg)

    # ------------------------------------------------------------------
    # Check 5: Timestamp ordering
    # ------------------------------------------------------------------
    proposal_ts = _parse_utc(proposal_predicate.get("timestamp"))
    approval_ts = _parse_utc(approval_predicate.get("timestamp"))

    if proposal_ts is None or approval_ts is None:
        # Names the record: an unreadable proposal blocks the capsule until it is removed.
        record = "proposal" if proposal_ts is None else "the approval of proposal"
        msg = f"timestamp missing or unparseable in {record} {proposal_uuid!r}"
        log.warning(msg)
        return VerifyResult(passed=False, exit_code=7, message=msg)

    if approval_ts <= proposal_ts:
        msg = "timestamp ordering violation"
        log.warning(msg)
        return VerifyResult(passed=False, exit_code=7, message=msg)

    passed = VerifyResult(
        passed=True,
        exit_code=0,
        message="SoD verification passed",
        content_checked=checked,
        approver_subject=approver_subject,
        target_environment=_signed_environment(proposal_predicate),
    )
    return _with_evidence(passed, capsule_dir, manifest)


def signed_object(payload: bytes) -> dict[str, Any] | None:
    """The JSON object that was signed, or None: a signature vouches for bytes, not a shape."""
    try:
        value = json.loads(payload)
    except (ValueError, RecursionError):
        return None
    return value if isinstance(value, dict) else None


def _signed_text(value: object) -> str | None:
    """*value* when it is text, else None.

    JSON text can hold a lone surrogate, which no HTTP answer can carry: it becomes ``?``.
    """
    if not isinstance(value, str):
        return None
    return value.encode("utf-8", "replace").decode("utf-8")


def _signed_policy_version(predicate: dict[str, Any]) -> int | None:
    """The ``policy_version`` a proposal cites, or None when it can name no stored policy.

    The schema says text; a whole number was always read as well.
    """
    value = predicate.get("policy_version")
    if isinstance(value, bool) or not isinstance(value, str | int):
        return None
    try:
        version = int(value)
    except ValueError:
        return None
    return version if 0 <= version < 2**63 else None  # the store's integer range


def _signed_environment(predicate: dict[str, Any]) -> str | None:
    return _signed_text(predicate.get("target_environment"))


def governing_proposal(
    capsule_id: str,
    proposal_uuids: list[str],
    bundle_store: PromoteBundleStore,
    *,
    trust: PromoteTrust | None = None,
) -> str:
    """Which of *capsule_id*'s stored proposals decides its verification.

    ``list_proposals`` orders by random UUID, so its first entry says nothing about
    which proposal is current. A proposal that cannot be read outranks all others:
    it may be the newest one, so verification fails on it and does not fall back to
    an older approval. That is a damaged file (exit 11), and a proposal whose
    signature verifies but whose payload or ``timestamp`` cannot be read. Next, a
    proposal whose signature verifies outranks one that does not; among those, the
    latest signed ``timestamp`` wins, approved or not: a re-proposal needs its own
    approval. Of those with the same time, one without a signed ``approved`` wins, so
    that the random UUID never decides between a pass and a missing approval.
    *proposal_uuids* must not be empty.
    """
    if len(proposal_uuids) == 1:
        return proposal_uuids[0]

    def rank(proposal_uuid: str) -> tuple[bool, bool, datetime]:
        damaged = False
        verified = False
        signed_at: datetime | None = None
        try:
            payload, _ = verify_promote_envelope(
                bundle_store.get_proposal(capsule_id, proposal_uuid),
                PROPOSAL_PAYLOAD_TYPE,
                trust=trust,
            )
            verified = True
            signed = signed_object(payload)
            signed_at = None if signed is None else _parse_utc(signed.get("timestamp"))
            damaged = signed_at is None
        except DamagedBundleError as exc:
            damaged = True
            log.warning("%s", exc)
        except (
            BundleNotFoundError, EnvelopeError, OSError,
            ValueError, KeyError, TypeError, AttributeError, RecursionError,
        ) as exc:
            log.warning("proposal %s for %s is unusable: %s", proposal_uuid, capsule_id, exc)
        oldest = datetime.min.replace(tzinfo=UTC)
        return damaged, verified, signed_at or oldest

    ranks = {proposal_uuid: rank(proposal_uuid) for proposal_uuid in proposal_uuids}
    highest = max(ranks.values())
    tied = [proposal_uuid for proposal_uuid, ranked in ranks.items() if ranked == highest]
    if len(tied) == 1:
        return tied[0]
    unapproved = [
        proposal_uuid
        for proposal_uuid in tied
        if stored_decision(capsule_id, proposal_uuid, bundle_store, trust=trust).decision
        != "approved"
    ]
    return max(unapproved or tied)


@dataclass(frozen=True)
class StoredProposal:
    """What a stored proposal says, for a listing (see :func:`stored_proposal`).

    A field is empty when the proposal does not verify or signed something else than text.
    """

    proposer_subject: str = ""
    justification: str = ""
    timestamp: str = ""
    policy_version: str = ""


def stored_proposal(
    capsule_id: str,
    proposal_uuid: str,
    bundle_store: PromoteBundleStore,
    *,
    trust: PromoteTrust | None = None,
) -> StoredProposal:
    """The signed fields of a proposal; it does not run the checks of :func:`verify_sod`."""
    try:
        payload, subject = verify_promote_envelope(
            bundle_store.get_proposal(capsule_id, proposal_uuid),
            PROPOSAL_PAYLOAD_TYPE,
            trust=trust,
        )
    except (BundleNotFoundError, EnvelopeError, ValueError) as exc:
        log.warning("proposal %s for %s is unreadable: %s", proposal_uuid, capsule_id, exc)
        return StoredProposal()
    signed = signed_object(payload) or {}
    version = signed.get("policy_version")
    if isinstance(version, int) and not isinstance(version, bool):
        version = str(version)
    return StoredProposal(
        proposer_subject=subject,
        justification=_signed_text(signed.get("justification")) or "",
        timestamp=_signed_text(signed.get("timestamp")) or "",
        policy_version=_signed_text(version) or "",
    )


@dataclass(frozen=True)
class StoredDecision:
    """What the approver decided about a proposal, for a listing (see :func:`stored_decision`)."""

    #: ``approved``, ``rejected``, ``unreadable``, or None when nothing is stored.
    decision: str | None
    #: Set for ``approved`` only.
    approver_subject: str | None = None
    timestamp: str | None = None


def stored_decision(
    capsule_id: str,
    proposal_uuid: str,
    bundle_store: PromoteBundleStore,
    *,
    trust: PromoteTrust | None = None,
) -> StoredDecision:
    """The decision stored for a proposal; it does not run the checks of :func:`verify_sod`.

    ``unreadable`` means that an approval file exists and no decision can be taken from
    it: the file is damaged, its signature or signer is not accepted, or it holds no
    known decision. Reporting that as "no approval" would hide a damaged record.
    """
    try:
        payload, subject = verify_promote_envelope(
            bundle_store.get_approval(capsule_id, proposal_uuid),
            APPROVAL_PAYLOAD_TYPE,
            trust=trust,
        )
        predicate = json.loads(payload)
    except DamagedBundleError as exc:
        log.warning("%s", exc)
        return StoredDecision("unreadable")
    except BundleNotFoundError:
        return StoredDecision(None)
    except (EnvelopeError, ValueError, RecursionError) as exc:
        log.warning("approval of %s for %s is unreadable: %s", proposal_uuid, capsule_id, exc)
        return StoredDecision("unreadable")
    decision = predicate.get("decision") if isinstance(predicate, dict) else None
    if decision == "approved":
        return StoredDecision("approved", subject, _signed_text(predicate.get("timestamp")))
    return StoredDecision("rejected" if decision == "rejected" else "unreadable")


@dataclass(frozen=True)
class ReplacedDecision:
    """An approval that a later one replaced, for a listing (see :func:`replaced_decisions`)."""

    proposal_uuid: str
    #: None when the file names no approval.
    approval_uuid: str | None
    #: ``approved``, ``rejected``, or None when the file proves no decision.
    decision: str | None
    #: Who signed the decision and when; None without a decision.
    approver_subject: str | None = None
    timestamp: str | None = None


def replaced_decisions(
    capsule_id: str,
    bundle_store: PromoteBundleStore,
    *,
    trust: PromoteTrust | None = None,
) -> list[ReplacedDecision]:
    """The approvals of *capsule_id* that a later approval replaced, oldest first.

    History only: :func:`verify_sod` never reads them. A decision is given when its
    signature is accepted under *trust* and it was signed for the proposal it is stored
    for. Whether the approver is in the policy is not checked.
    """
    decisions: list[ReplacedDecision] = []
    for kept in bundle_store.replaced_approvals(capsule_id):
        found = ReplacedDecision(kept.proposal_uuid, kept.approval_uuid, None)
        try:
            if kept.envelope is None:
                raise DamagedBundleError(f"{kept.path.name} holds no readable envelope")
            payload, subject = verify_promote_envelope(
                kept.envelope, APPROVAL_PAYLOAD_TYPE, trust=trust
            )
            predicate = json.loads(payload)
            proposal = bundle_store.get_proposal(capsule_id, kept.proposal_uuid)
            signed_at = _parse_utc(predicate["timestamp"])
            if (
                predicate["proposal_digest"]["sha256"] == envelope_digest(proposal)
                and predicate["decision"] in ("approved", "rejected")
                and signed_at is not None
            ):
                found = replace(
                    found,
                    decision=predicate["decision"],
                    approver_subject=subject,
                    timestamp=predicate["timestamp"],
                )
        except (BundleNotFoundError, EnvelopeError, ValueError, KeyError, TypeError,
                RecursionError) as exc:
            log.warning("replaced approval %s proves no decision: %s", kept.path.name, exc)
        decisions.append(found)
    return sorted(decisions, key=lambda d: (d.proposal_uuid, d.timestamp or ""))


class _PolicyShapeError(ValueError):
    """A stored policy asks for something ``verify_sod`` would not enforce."""


#: The fields of ``promote_policy_v1.json``.
_POLICY_KEYS = frozenset(
    {
        "proposer_key_ids",
        "approver_key_ids",
        "self_approval",
        "approval_threshold",
        "bypass_valid_duration_hours",
    }
)


def _check_policy_shape(policy: object) -> None:
    """Refuse a policy that cannot be honoured in full.

    A missing key id list denies everyone, so it needs no check. A string in its place
    matched signers by substring; a mistyped key or a threshold above the one approval
    a bundle can hold was silently ignored.

    Raises:
        _PolicyShapeError: the policy is refused.
    """
    if not isinstance(policy, dict):
        raise _PolicyShapeError("the policy is not a JSON object")
    unknown = sorted(set(policy) - _POLICY_KEYS)
    if unknown:
        raise _PolicyShapeError(f"unknown policy key(s): {', '.join(map(repr, unknown))}")
    for name in ("proposer_key_ids", "approver_key_ids"):
        ids = policy.get(name, [])
        if not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            raise _PolicyShapeError(f"{name} must be a list of names")
    threshold = policy.get("approval_threshold", 1)
    if isinstance(threshold, bool) or threshold != 1:
        raise _PolicyShapeError(
            f"approval_threshold={threshold!r} is not supported: only one approval "
            "is collected and checked"
        )


def _load_policy(policy_json: str, trust: PromoteTrust) -> dict[str, Any]:
    """Parse a stored policy; a signed (DSSE) policy must verify under ``trust``.

    Before ADR-0315 a signed policy was base64-unwrapped without checking its
    signature, so the signature added nothing. A raw (unsigned) predicate is still
    accepted: it is the operator's own local policy-store entry.

    Raises:
        EnvelopeError: a signed policy whose signature or signer does not verify.
        _PolicyShapeError: see :func:`_check_policy_shape`.
    """
    policy: dict[str, Any] = json.loads(policy_json)
    if isinstance(policy, dict) and "payloadType" in policy and "payload" in policy:
        payload, _ = verify_promote_envelope(
            policy_json.encode("utf-8"), POLICY_PAYLOAD_TYPE, trust=trust
        )
        policy = json.loads(payload)
    _check_policy_shape(policy)
    return policy


def _parse_utc(value: object) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _bypass_audit_record(
    capsule_id: str, bypass_uuid: str, envelope: bytes
) -> tuple[str | None, datetime | None]:
    """What the audit log says about this bypass: ``(problem, created_at)``.

    ``problem`` says why the log does not vouch for it, or is ``None`` when it does;
    ``created_at`` is then the time of its first ``seal.bypass.create`` entry.

    It vouches when it holds a self-consistent ``seal.bypass.create`` entry for this
    capsule, ``bypass_uuid`` and envelope SHA-256, and no ``seal.bypass.abort`` for
    the same ``bypass_uuid``. An unreadable log vouches for nothing (fail closed), and
    neither does one that does not verify: a damaged or missing line may have been the
    ``seal.bypass.abort`` entry. Entries cut off the end of the log leave no such trace.
    """
    from novafabric.audit import AuditLog, resolve_audit_log_path  # noqa: PLC0415

    digest = hashlib.sha256(envelope).hexdigest()
    audit_log = AuditLog(resolve_audit_log_path())
    try:
        entries = audit_log.select(("seal.bypass.create", "seal.bypass.abort"))
        damage = audit_log_damage(audit_log)
    except (OSError, ValueError, RecursionError) as exc:
        return f"audit log unreadable ({type(exc).__name__})", None
    if damage is not None:
        return damage, None
    created = False
    created_at: datetime | None = None
    for entry in entries:
        details = entry.get("details")
        if not isinstance(details, dict) or details.get("bypass_uuid") != bypass_uuid:
            continue
        if entry.get("event_type") == "seal.bypass.abort":
            return "withdrawn by a seal.bypass.abort entry", None
        if entry.get("resource_id") == capsule_id and details.get("envelope_sha256") == digest:
            created = True
            created_at = created_at or _parse_utc(entry.get("timestamp"))
    if not created:
        return "no matching seal.bypass.create audit entry", None
    return None, created_at


#: From this release a bypass without a signed ``issued_at`` is refused. Releases
#: before 0.111.0 signed none, so 0.111 still honours such a bypass, with a warning.
_UNDATED_BYPASS_REFUSED_FROM = (0, 112)

#: How far ahead of this host's clock a signed ``issued_at`` may be: the bypass may
#: have been created on another host.
_ISSUED_AT_CLOCK_SKEW = timedelta(minutes=5)


def _undated_bypass_honoured() -> bool:
    """Whether this release still accepts a bypass without ``issued_at``."""
    from novafabric import __version__  # noqa: PLC0415

    release = re.match(r"(\d+)\.(\d+)", __version__)
    if release is None:
        return False
    return (int(release[1]), int(release[2])) < _UNDATED_BYPASS_REFUSED_FROM


def _digest_problem(predicate: dict[str, Any], capsule_id: str, content_digest: str) -> str | None:
    """Why *predicate*'s signed ``capsule_digest`` does not name this capsule, or None."""
    signed = predicate.get("capsule_digest")
    signed_hex = signed.get("sha256") if isinstance(signed, dict) else None
    if signed_hex == content_digest:
        return None
    if signed_hex == id_stand_in_digest(capsule_id):
        return (
            "it signed a hash of the capsule id, not of the capsule (releases up to "
            "v0.107.0): nothing binds it to this capsule's content — re-propose"
        )
    return (
        "its signed capsule_digest is not this capsule's capsule.yaml: the capsule "
        "changed since it was signed, or it was signed for another capsule"
    )


def _active_bypass(
    capsule_id: str,
    policy_store: PolicyStore,
    bundle_store: PromoteBundleStore,
    trust: PromoteTrust,
    *,
    require_audit: bool = True,
    content_digest: str | None = None,
) -> tuple[str, str | None] | None:
    """Message and signed environment of the first bypass that may skip SoD, else ``None``.

    With *content_digest*, a bypass counts only if it signed that capsule digest.

    A bypass counts only when (ADR-0315): its signature verifies and its signer chains
    to the promote trust root; the signed predicate names this ``capsule_id``; it is
    unexpired by **both** the signed ``valid_until`` and the store's copy (the store
    file is unsigned, so it may shorten a bypass but never extend it); and its signer
    is in the latest policy's ``approver_key_ids``; its signed ``issued_at`` is not in
    the future; and its window, ``issued_at`` to ``valid_until``, is no longer than
    that policy's ``bypass_valid_duration_hours``. A bypass signed without
    ``issued_at`` counts only before :data:`_UNDATED_BYPASS_REFUSED_FROM`, with its
    window measured from the audit entry that recorded it (from now, when there is
    no audit entry to read). With *require_audit* (the
    default, review r8) the hash-chained audit log must also hold its
    ``seal.bypass.create`` entry and no ``seal.bypass.abort``
    (:func:`_bypass_audit_record`), so a file planted in the store without
    ``put_bypass`` — no audit entry, no notification — does not count. Anything
    else is skipped.
    """
    now = datetime.now(UTC)
    policy: dict[str, Any] | None = None
    for bypass_uuid in bundle_store.list_bypasses(capsule_id):
        try:
            stored_until = _parse_utc(bundle_store.get_bypass_valid_until(capsule_id, bypass_uuid))
            envelope = bundle_store.get_bypass(capsule_id, bypass_uuid)
            payload, subject = verify_promote_envelope(envelope, BYPASS_PAYLOAD_TYPE, trust=trust)
            predicate = json.loads(payload)
        except (BundleNotFoundError, EnvelopeError, ValueError, RecursionError) as exc:
            log.warning("bypass %s for %s rejected: %s", bypass_uuid, capsule_id, exc)
            continue
        if not isinstance(predicate, dict) or predicate.get("capsule_id") != capsule_id:
            log.warning("bypass %s names a different capsule; ignored", bypass_uuid)
            continue
        if content_digest is not None:
            problem = _digest_problem(predicate, capsule_id, content_digest)
            if problem is not None:
                log.warning("bypass %s ignored: %s", bypass_uuid, problem)
                continue
        signed_until = _parse_utc(predicate.get("valid_until"))
        if signed_until is None or stored_until is None or min(signed_until, stored_until) <= now:
            continue
        issued_at: datetime | None = None
        if "issued_at" in predicate:
            issued_at = _parse_utc(predicate["issued_at"])
            if issued_at is None or issued_at > now + _ISSUED_AT_CLOCK_SKEW:
                log.warning(
                    "bypass %s for %s ignored: its signed issued_at is unreadable or in "
                    "the future",
                    bypass_uuid, capsule_id,
                )
                continue
        elif not _undated_bypass_honoured():
            log.warning(
                "bypass %s for %s ignored: it has no signed issued_at; create a new one",
                bypass_uuid, capsule_id,
            )
            continue
        if policy is None:
            try:
                policy = _load_policy(policy_store.get_latest(), trust)
            except (PolicyNotFoundError, EnvelopeError, ValueError, RecursionError) as exc:
                log.warning("bypass refused: no usable promote policy: %s", exc)
                return None
        if subject not in list(policy.get("approver_key_ids", [])):
            log.warning("bypass %s signer %r is not a policy approver", bypass_uuid, subject)
            continue
        created_at: datetime | None = None
        if require_audit:
            problem, created_at = _bypass_audit_record(capsule_id, bypass_uuid, envelope)
            if problem is not None:
                log.warning("bypass %s for %s ignored: %s", bypass_uuid, capsule_id, problem)
                continue
        max_hours = policy.get("bypass_valid_duration_hours")
        # No limit to hold the window to is no permission to bypass for ever.
        limit = bypass_limit(max_hours)
        if limit is None:
            log.warning(
                "bypass %s for %s ignored: the latest policy has no usable "
                "bypass_valid_duration_hours",
                bypass_uuid, capsule_id,
            )
            continue
        starts = issued_at or created_at or now
        if signed_until - starts > limit:
            log.warning(
                "bypass %s for %s ignored: its window is longer than the %sh the "
                "latest policy allows",
                bypass_uuid, capsule_id, max_hours,
            )
            continue
        until = min(signed_until, stored_until).isoformat()
        note = "" if require_audit else "; audit entry not checked"
        if issued_at is None:
            refused_from = ".".join(map(str, (*_UNDATED_BYPASS_REFUSED_FROM, 0)))
            log.warning(
                "bypass %s for %s has no signed issued_at; releases from %s refuse it",
                bypass_uuid, capsule_id, refused_from,
            )
            note += f"; no signed issued_at, refused from {refused_from}: create a new one"
        message = f"bypass active until {until} (authorized by {subject}{note})"
        return message, _signed_environment(predicate)
    return None
