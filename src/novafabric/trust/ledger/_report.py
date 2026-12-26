"""The verdict of ``nova ledger verify``, as its ``--json`` and the console read it."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

from novafabric.trust.ledger._verify import LedgerExit, LedgerVerdict


class LedgerStream(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stream: str
    status: str


class LedgerVerification(BaseModel):
    """Only ``verified`` says that a key confirmed the ledger.

    ``structure_only``: the chains agree with a checkpoint that no key was compared
    with. ``no_records``: nothing failed and no record was there to check.
    """

    model_config = ConfigDict(extra="forbid")

    verdict: Literal["verified", "structure_only", "no_records", "no_checkpoint", "failed"]
    exit_code: int
    exit: str
    signature_checked: bool
    #: Whether the key in force had to be a given one (a root and a public key).
    current_key_pinned: bool
    #: What was established of Merkle inclusion; None when the verdict is not OK.
    merkle_inclusion: str | None
    current_keyid: str | None
    rotations: int
    records_checked: int
    streams: list[LedgerStream]
    #: ``.jsonl`` files the checkpoint signs no head for: not verified.
    unanchored_streams: list[str]
    reasons: list[str]


def verification_record(verdict: LedgerVerdict, *, pinned: bool) -> LedgerVerification:
    """*verdict* with no path and no exception text."""
    found: Literal["verified", "structure_only", "no_records", "no_checkpoint", "failed"]
    if verdict.exit is LedgerExit.NO_CHECKPOINT:
        # One that is there and cannot be read is a failed check, not an unanchored run.
        found = "failed" if verdict.checkpoint_unreadable else "no_checkpoint"
    elif not verdict.ok:
        found = "failed"
    elif not verdict.records_checked:
        found = "no_records"
    else:
        found = "verified" if verdict.signature_checked else "structure_only"
    reasons = verdict.reasons if verdict.shown_reasons is None else verdict.shown_reasons
    return LedgerVerification(
        verdict=found,
        exit_code=int(verdict.exit),
        # ``exit`` is read alone too: it must not call a checkpoint that is there absent.
        exit="CHECKPOINT_UNREADABLE" if verdict.checkpoint_unreadable else verdict.exit.name,
        signature_checked=verdict.signature_checked,
        current_key_pinned=pinned,
        merkle_inclusion=verdict.merkle_inclusion if verdict.ok else None,
        current_keyid=verdict.current_keyid,
        rotations=verdict.rotations,
        records_checked=verdict.records_checked,
        streams=[
            LedgerStream(stream=name, status=status)
            for name, status in verdict.stream_verdicts.items()
        ],
        unanchored_streams=list(verdict.unanchored_streams),
        reasons=list(reasons),
    )
