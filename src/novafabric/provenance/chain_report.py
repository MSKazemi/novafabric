"""Checkpoint-chain report for ``nova model chain show|verify`` (ADR-0152 D2 / NF-202, NF-206).

A read-only verifier over the ``facets.model_provenance`` block a capsule already carries. The
P2 library in :mod:`novafabric.provenance.model_provenance` builds and walks the chain; this
module turns one walk into a report that names every defect instead of stopping at the first
flag, so a CLI can print it and choose an exit code.

Checks, each reported as a named finding:

- ``duplicate_checkpoint`` / ``broken_parent`` / ``cycle`` / ``chain_too_large`` — the
  ancestry cannot be resolved (:func:`~novafabric.provenance.model_provenance.build_chain`'s
  errors, with the hop or cycle they name).
- ``parent_not_earlier`` — the chain resolves, but a hop is stored before one of its parents.
  Spec requirement 6 asks every ``parent`` to resolve to an *earlier* hop, and the recorded
  ``checkpoint_chain_head`` is folded over the stored order.
- ``head_mismatch`` — the recorded ``checkpoint_chain_head`` does not match the chain: hops were
  dropped from the end, added, reordered or edited after the head was computed. This is the
  only tail-truncation detector (see ``verify_chain_binding``).
- ``fingerprint_mismatch`` — a recorded replay comparison bound a model other than the pinned one.
- ``recorded_flag_contradicted`` — the facet's own ``verified`` block claims a check passed that
  the walk here shows failed.

The status never claims more than was checked. A clean walk with no recorded head is
``unbound``, not ``intact``: without the head a truncated chain looks complete. Hop attestation
signatures and producer references are listed under ``not_checked``; this slice resolves no
reference and verifies no signature.
"""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field

from novafabric.provenance.model_provenance import (
    MAX_CHAIN_HOPS,
    ChainTooLargeError,
    CyclicCheckpointChainError,
    DuplicateCheckpointError,
    ModelProvenanceFacet,
    UnresolvedParentError,
    VerificationFlags,
    build_chain,
    chain_head,
    verify_chain,
)

#: The NF-201-210 in-mission-boundary line every ``nova model`` output carries (spec §2,
#: requirement 3). A model field, not a CLI-only print, so ``--json`` carries it too.
BOUNDARY_LINE: str = (
    "NovaFabric records and verifies a model's declared training provenance by reference and "
    "digest. It does not train, fine-tune, distill, align or serve models, and it does not "
    "certify that any training was safe, lawful or unpoisoned."
)

#: What this slice never checks, stated in every report so a clean status is not read as more.
NOT_CHECKED: tuple[str, ...] = (
    "hop attestation signatures (attestation_ref is neither fetched nor verified)",
    "producer references (model_signing_ref, slsa_provenance_ref, data cards)",
    "that a checkpoint_digest matches any weights (NovaFabric never reads weights)",
)

ChainStatus = Literal["intact", "unbound", "broken", "absent"]
ChainFindingCode = Literal[
    "duplicate_checkpoint",
    "broken_parent",
    "cycle",
    "chain_too_large",
    "parent_not_earlier",
    "head_mismatch",
    "fingerprint_mismatch",
    "recorded_flag_contradicted",
]

#: Flags whose recorded ``True`` the walk can contradict.
_WALK_FLAGS: tuple[str, ...] = ("chain_walk_ok", "acyclic", "no_broken_parent")


class ChainFinding(BaseModel):
    code: ChainFindingCode
    checkpoint_id: str | None = None
    detail: str


class ChainHopView(BaseModel):
    """One hop as stored, for ``show``: references and digests only (I-2)."""

    position: int = Field(ge=0)
    checkpoint_id: str
    stage: str
    checkpoint_digest: str
    parents: list[str]
    attestation_ref: str | None = None


class ModelChainReport(BaseModel):
    """Outcome of one checkpoint-chain walk over a model-provenance facet."""

    status: ChainStatus
    model_id: str | None
    hops: int = Field(ge=0)
    chain: list[ChainHopView]
    #: Recomputed here; ``None`` means not checked (the library's tri-state).
    flags: VerificationFlags
    head_recorded: str | None
    head_computed: str | None
    head_checked: bool
    fingerprint_pinned: bool
    fingerprint_status: str | None
    findings: list[ChainFinding]
    not_checked: list[str] = Field(default_factory=lambda: list(NOT_CHECKED))
    boundary_line: str = BOUNDARY_LINE


def _walk_findings(facet: ModelProvenanceFacet) -> list[ChainFinding]:
    hops = facet.checkpoint_chain or []
    try:
        build_chain(hops)
    except UnresolvedParentError as exc:
        return [
            ChainFinding(
                code="broken_parent",
                checkpoint_id=exc.checkpoint_id,
                detail=f"hop {exc.checkpoint_id!r} names parent {exc.parent}, which is not a "
                "hop in this chain",
            )
        ]
    except CyclicCheckpointChainError as exc:
        return [
            ChainFinding(
                code="cycle",
                detail="the ancestry is cyclic: " + " -> ".join(exc.cycle),
            )
        ]
    except DuplicateCheckpointError as exc:
        return [ChainFinding(code="duplicate_checkpoint", detail=str(exc))]
    except ChainTooLargeError:
        return [
            ChainFinding(
                code="chain_too_large",
                detail=f"the chain has {len(hops)} hops; at most {MAX_CHAIN_HOPS} are walked",
            )
        ]

    findings: list[ChainFinding] = []
    position = {hop.checkpoint_digest: i for i, hop in enumerate(hops)}
    for i, hop in enumerate(hops):
        late = [p for p in hop.parent_digests if position[p] >= i]
        if late:
            findings.append(
                ChainFinding(
                    code="parent_not_earlier",
                    checkpoint_id=hop.checkpoint_id,
                    detail=f"hop {hop.checkpoint_id!r} (position {i}) is stored before its "
                    f"parent {late[0]} (position {position[late[0]]})",
                )
            )
    return findings


def _recorded_flag_findings(
    facet: ModelProvenanceFacet, flags: VerificationFlags
) -> list[ChainFinding]:
    recorded = facet.verified
    if recorded is None:
        return []
    findings: list[ChainFinding] = []
    for name in _WALK_FLAGS:
        if getattr(recorded, name) is True and getattr(flags, name) is False:
            findings.append(
                ChainFinding(
                    code="recorded_flag_contradicted",
                    detail=f"the facet records {name}: true, but the walk here fails it",
                )
            )
    if recorded.fingerprint_pinned is True and facet.weight_fingerprint is None:
        findings.append(
            ChainFinding(
                code="recorded_flag_contradicted",
                detail="the facet records fingerprint_pinned: true, but carries no "
                "weight_fingerprint",
            )
        )
    return findings


def chain_report(facet: ModelProvenanceFacet | None) -> ModelChainReport:
    """Walk *facet*'s checkpoint chain and report every finding; never raises on content."""
    if facet is None:
        return ModelChainReport(
            status="absent",
            model_id=None,
            hops=0,
            chain=[],
            flags=VerificationFlags(),
            head_recorded=None,
            head_computed=None,
            head_checked=False,
            fingerprint_pinned=False,
            fingerprint_status=None,
            findings=[],
        )

    hops = facet.checkpoint_chain or []
    findings: list[ChainFinding] = []
    flags = verify_chain(hops).model_copy(
        update={"fingerprint_pinned": facet.weight_fingerprint is not None}
    )
    if hops:
        findings.extend(_walk_findings(facet))

    head_computed = chain_head(hops) if 0 < len(hops) <= MAX_CHAIN_HOPS else None
    head_recorded = facet.checkpoint_chain_head
    head_checked = head_recorded is not None and head_computed is not None
    if (
        head_recorded is not None
        and len(hops) <= MAX_CHAIN_HOPS
        and head_recorded != head_computed
    ):
        findings.append(
            ChainFinding(
                code="head_mismatch",
                detail=f"recorded checkpoint_chain_head {head_recorded} does not match the "
                f"chain ({head_computed or 'no head computed'}): hops were dropped, added, "
                "reordered or edited after the head was recorded",
            )
        )

    check = facet.fingerprint_check
    if check is not None and check.mismatch:
        findings.append(
            ChainFinding(
                code="fingerprint_mismatch",
                detail=f"a replay bound {check.observed_digest}, not the pinned "
                f"{check.pinned_digest}",
            )
        )
    findings.extend(_recorded_flag_findings(facet, flags))

    status: ChainStatus
    if findings:
        status = "broken"
    elif not hops:
        status = "absent"
    elif not head_checked:
        status = "unbound"
    else:
        status = "intact"

    return ModelChainReport(
        status=status,
        model_id=facet.model_id,
        hops=len(hops),
        chain=[
            ChainHopView(
                position=i,
                checkpoint_id=hop.checkpoint_id,
                stage=hop.stage,
                checkpoint_digest=hop.checkpoint_digest,
                parents=list(hop.parent_digests),
                attestation_ref=hop.attestation_ref,
            )
            for i, hop in enumerate(hops)
        ],
        flags=flags,
        head_recorded=head_recorded,
        head_computed=head_computed,
        head_checked=head_checked,
        fingerprint_pinned=facet.weight_fingerprint is not None,
        fingerprint_status=check.status if check is not None else None,
        findings=findings,
    )
