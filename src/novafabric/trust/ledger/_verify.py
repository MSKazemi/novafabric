"""Ledger verifier + exit-code taxonomy (ADR-0094 A, ``trust/ledger/_verify.py``).

``verify_ledger`` walks each per-stream sidecar chain, recomputes its head, and
compares it to the signed :class:`CheckpointRecord` head — so an adversary who
edits a ``.jsonl`` record *and* recomputes the sidecar chain still fails,
because the checkpoint pinned the original head. It then (optionally) verifies
the checkpoint DSSE signature, checks epoch monotonicity, Merkle inclusion, and
the external anchor.

**Key rotation.** With an operator-held root (``root_public_pem=`` /
``--root-pubkey``) the ``attestations.jsonl`` lines are checked (exit 3) and the
checkpoint must be signed by the key in force after the last rotation (exit 6). The
root alone cannot see a rotation that the outgoing key removed together with all that
followed; only a pinned current key (``pinned_public_pem=`` / ``--pubkey``) does.

Exit-code taxonomy (ADR-0094 §A):

==== ===================================================
exit  meaning
==== ===================================================
0     pass
3     content edit (chain cascade mismatch)
4     sequence reorder
5     truncation versus signed ``seq_high``
6     bad checkpoint signature
7     epoch rollback
8     Merkle inclusion failure
9     external-anchor mismatch
10    no checkpoint present
==== ===================================================

Degrade-safe: a damaged file gives a verdict, never a crash. A missing checkpoint,
or one that is not a JSON object, is exit 10. A checkpoint with no usable
``streams`` list or ``identity`` epoch, or an unreadable sidecar chain, is exit 3.

Merkle inclusion (exit 8) is checked when the checkpoint carries a ``merkle``
block (``sign_checkpoint(..., merkle_log=...)``): the leaf must be the hash of
this checkpoint's signed body, the root is verified only together with its
``tree_size`` (ADR-0313 D4) and under its ``root_version``, and the inclusion
proof must recompute the root. A checkpoint without a ``merkle`` block — the
``nova ledger anchor`` local-finalize path never appends to a log — makes no
inclusion claim, and exit 0 then does not speak to inclusion.

**What that proves without a log — and what it does not.** The block is checked
only against itself, and it sits outside the checkpoint signature (it is written
after signing). Anyone can therefore replace it with a self-consistent tree no log
ever held — a one-leaf tree whose root is the leaf passes — or remove it. Without
a log, exit 0 means the block is *self-consistent* (``merkle_inclusion:
"self-consistent"``), not that the checkpoint is in any log.

**With the log** (``merkle_log=`` / ``nova ledger verify --merkle-db``) the block
is checked against it: the log must hold this checkpoint's leaf at ``log_index``
and reproduce the recorded ``(tree_size, root)`` from its own leaves under the
recorded root version — recomputed, never read from a stored head. A checkpoint
without a block must then be found in the log by its leaf hash, so a removed
block no longer hides anything. Either failure is exit 8 (``merkle_inclusion:
"log"`` on success). This proves inclusion in *the log you supplied*; whether that
log is the one others see is a witness/anchor question (ADR-0097).
"""

from __future__ import annotations

import base64
import functools
import hashlib
import json
import os
from dataclasses import dataclass, field
from enum import IntEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any, Callable, TypeGuard

import yaml

from novafabric._capsule_fs import (
    CapsuleEntryError,
    capsule_root_is_pinned,
    list_capsule_dir_files,
    read_capsule_file,
)
from novafabric._oneline import visible
from novafabric._safe_path import require_path_segment
from novafabric.evidence.intoto import (
    DSSE_PAYLOAD_TYPE,
    dsse_pae,
    make_intoto_statement,
)
from novafabric.evidence.signing import verify_with_pem
from novafabric.trust.ledger._anchor import (
    ATTESTATION_STREAM,
    KeyHistory,
    UnsignedAttestationLineError,
    attestation_stream_bytes,
    discover_jsonl_streams,
    require_public_key,
    same_key,
    verify_attestation_lines,
)
from novafabric.trust.ledger._chain import (
    LEDGER_DIRNAME,
    ChainTamperClass,
    verify_chain,
)
from novafabric.trust.ledger._checkpoint import (
    CHECKPOINT_FILENAME,
    CHECKPOINT_PREDICATE_TYPE,
    checkpoint_path,
)
from novafabric.trust.novaseal.merkle import (
    ROOT_VERSION_V1,
    UnsupportedRootVersionError,
    _leaf_hash,
    inclusion_proof_length,
    root_version_of,
    verify_inclusion_proof,
)

if TYPE_CHECKING:  # pragma: no cover — typing only
    from novafabric.trust.novaseal.merkle import MerkleLog, PostgresMerkleLog

VerifyFn = Callable[[bytes, bytes], bool]

#: ``LedgerVerdict.merkle_inclusion``: the checkpoint's leaf was found in the
#: supplied log and the recorded tree head was reproduced from that log's leaves.
MERKLE_INCLUSION_LOG = "log"
#: The ``merkle`` block verified against itself only — no log was supplied. It is
#: unsigned, so this is not evidence that any log holds the checkpoint.
MERKLE_INCLUSION_SELF_CONSISTENT = "self-consistent"
#: No ``merkle`` block and no log: the checkpoint makes no inclusion claim.
MERKLE_INCLUSION_NONE = "none"


class LedgerExit(IntEnum):
    """ADR-0094 ledger verifier exit-code taxonomy."""

    OK = 0
    TAMPER = 3
    REORDER = 4
    TRUNCATION = 5
    BAD_SIGNATURE = 6
    EPOCH_ROLLBACK = 7
    MERKLE_FAILURE = 8
    ANCHOR_MISMATCH = 9
    NO_CHECKPOINT = 10


@dataclass
class LedgerVerdict:
    """Structured ledger verification result."""

    ok: bool
    exit: LedgerExit
    reasons: list[str] = field(default_factory=list)
    stream_verdicts: dict[str, str] = field(default_factory=dict)
    # What Merkle inclusion was established — one of the ``MERKLE_INCLUSION_*``
    # values. Meaningful when ``ok``; see the module docstring.
    merkle_inclusion: str = MERKLE_INCLUSION_NONE
    # Set when a root was given and the verdict is OK: the key that signed the
    # checkpoint and how many rotations led to it.
    current_keyid: str | None = None
    rotations: int = 0
    # Set when the verdict is OK: ``.jsonl`` files the checkpoint signs no head for.
    # Nothing about them was verified.
    unanchored_streams: tuple[str, ...] = ()
    #: :attr:`reasons` without paths and exception text, where they differ.
    shown_reasons: list[str] | None = None
    #: With ``NO_CHECKPOINT``: the file is there, and cannot be read as a checkpoint.
    checkpoint_unreadable: bool = False
    #: The records of the streams whose chain was read.
    records_checked: int = 0
    #: Whether a key was compared with the checkpoint's signature.
    signature_checked: bool = False


@dataclass
class _Progress:
    """What has been checked so far, whatever the verdict."""

    streams: dict[str, str] = field(default_factory=dict)
    records: dict[str, int] = field(default_factory=dict)
    signature_checked: bool = False


#: Most uncovered streams named one by one; the count is always given.
_MAX_UNANCHORED_NAMED = 20


def unanchored_note(verdict: LedgerVerdict) -> str | None:
    """One line naming the streams an OK verdict says nothing about, or None."""
    names = verdict.unanchored_streams
    if not names:
        return None
    shown = ", ".join(visible(n) for n in names[:_MAX_UNANCHORED_NAMED])
    if len(names) > _MAX_UNANCHORED_NAMED:
        shown += f" (+{len(names) - _MAX_UNANCHORED_NAMED} more)"
    return f"not covered by the checkpoint ({len(names)}), so not verified: {shown}"


def exit_code_for(verdict: LedgerVerdict) -> int:
    """Map a :class:`LedgerVerdict` to its process exit code."""
    return int(verdict.exit)


_TAMPER_TO_EXIT = {
    ChainTamperClass.TAMPER: LedgerExit.TAMPER,
    ChainTamperClass.REORDER: LedgerExit.REORDER,
    ChainTamperClass.TRUNCATION: LedgerExit.TRUNCATION,
}


class _UnreadableCheckpointError(Exception):
    """There is a checkpoint file, and it cannot be read as one."""


def _load_checkpoint(capsule_dir: Path) -> dict[str, Any] | None:
    """The checkpoint, or None when there is no file."""
    rel = f"{LEDGER_DIRNAME}/{CHECKPOINT_FILENAME}"
    try:
        data = json.loads(read_capsule_file(capsule_dir, rel, operation="ledger verify"))
    except FileNotFoundError:
        ledger = capsule_dir / LEDGER_DIRNAME
        # A link that leads nowhere is there: it is not "never anchored".
        if os.path.lexists(capsule_dir / rel) or (os.path.lexists(ledger) and not ledger.is_dir()):
            raise _UnreadableCheckpointError from None
        return None
    except (OSError, ValueError, CapsuleEntryError) as exc:
        raise _UnreadableCheckpointError from exc
    if not isinstance(data, dict):
        raise _UnreadableCheckpointError
    return data


def _streams_present(capsule_dir: Path) -> list[str]:
    """:func:`discover_jsonl_streams`, listed from the pinned directory when there is a pin."""
    if not capsule_root_is_pinned(capsule_dir):
        return discover_jsonl_streams(capsule_dir)
    listed = list_capsule_dir_files(capsule_dir, ".", operation="ledger verify")
    return [name.removesuffix(".jsonl") for name, _ in listed if name.endswith(".jsonl")]


def _verify_streams(
    capsule_dir: Path,
    checkpoint: dict[str, Any],
    progress: _Progress,
    before_stream: Callable[[str], None],
) -> LedgerVerdict | None:
    """Return a failing verdict on the first stream issue, else None.

    Compares each recomputed head to the signed checkpoint head so a re-chained
    edit (locally consistent chain, head changed) is still caught.
    """
    stream_verdicts = progress.streams
    streams = checkpoint.get("streams")
    if not isinstance(streams, list) or not streams:
        return LedgerVerdict(
            ok=False,
            exit=LedgerExit.TAMPER,
            reasons=["checkpoint has no list of stream heads"],
        )
    for head in streams:
        try:
            # A name that is a path would read a file outside the capsule.
            stream = require_path_segment(str(head["stream"]), "stream")
            signed_head = str(head["head_link_hash"])
            signed_count = int(head["record_count"])
        except (KeyError, TypeError, ValueError, OverflowError):
            return LedgerVerdict(
                ok=False,
                exit=LedgerExit.TAMPER,
                reasons=["checkpoint holds a malformed stream head"],
                stream_verdicts=stream_verdicts,
            )
        before_stream(stream)
        try:
            verdict = verify_chain(capsule_dir, stream)
        except FileNotFoundError as exc:
            absent = "evidence stream" if "no evidence stream" in str(exc) else "sidecar chain"
            return LedgerVerdict(
                ok=False,
                exit=LedgerExit.TRUNCATION,
                reasons=[f"stream {stream}: {exc}"],
                shown_reasons=[f"stream {stream}: no {absent}"],
                stream_verdicts=stream_verdicts,
            )
        except TimeoutError:  # the caller's limit, an OSError: not a finding
            raise
        # also a link or special file, and no permission or a name too long for a file
        except (OSError, CapsuleEntryError) as exc:
            # An unreadable chain is already a verdict of verify_chain.
            return LedgerVerdict(
                ok=False,
                exit=LedgerExit.TAMPER,
                reasons=[f"stream {stream}: {exc}"],
                shown_reasons=[f"stream {stream}: the evidence stream cannot be read"],
                stream_verdicts=stream_verdicts,
            )
        stream_verdicts[stream] = verdict.tamper_class.value
        progress.records[stream] = verdict.record_count

        # Local chain reports a tamper class directly.
        if verdict.tamper_class is not ChainTamperClass.NONE:
            return LedgerVerdict(
                ok=False,
                exit=_TAMPER_TO_EXIT[verdict.tamper_class],
                reasons=[f"stream {stream}: {'; '.join(verdict.reasons)}"],
                shown_reasons=None
                if verdict.shown_reasons is None
                else [f"stream {stream}: {'; '.join(verdict.shown_reasons)}"],
                stream_verdicts=stream_verdicts,
            )

        # Local chain is self-consistent but may have been re-chained after an
        # edit/truncation: compare against the signed head.
        current_head = "sha256:" + verdict.head_link_hash if verdict.head_link_hash else (
            "sha256:" + "0" * 64
        )
        if current_head != signed_head:
            if verdict.record_count != signed_count:
                exit_class = LedgerExit.TRUNCATION
                reason = (
                    f"stream {stream}: record_count {verdict.record_count} "
                    f"!= signed {signed_count} (re-chained truncation)"
                )
            else:
                exit_class = LedgerExit.TAMPER
                reason = (
                    f"stream {stream}: head {current_head} != signed "
                    f"{signed_head} (re-chained content edit)"
                )
            return LedgerVerdict(
                ok=False,
                exit=exit_class,
                reasons=[reason],
                stream_verdicts=stream_verdicts,
            )
    return None


def _signing_body(checkpoint: dict[str, Any]) -> dict[str, Any]:
    return {
        k: v
        for k, v in checkpoint.items()
        if k not in ("signature", "merkle", "anchor")
    }


def _verify_signature(checkpoint: dict[str, Any], verify_fn: VerifyFn) -> bool:
    signature = checkpoint.get("signature")
    if not isinstance(signature, dict) or "value" not in signature:
        return False
    if "capsule_id" not in checkpoint:
        return False
    statement = make_intoto_statement(
        predicate_type=CHECKPOINT_PREDICATE_TYPE,
        subject_name=f"run-capsule/{checkpoint['capsule_id']}",
        subject_sha256="sha256:" + "0" * 64,
        predicate=_signing_body(checkpoint),
    )
    payload = json.dumps(statement, sort_keys=True, separators=(",", ":")).encode()
    pae = dsse_pae(DSSE_PAYLOAD_TYPE, payload)
    try:
        sig = base64.b64decode(signature["value"])
    except (ValueError, TypeError):
        return False
    return verify_fn(pae, sig)


_SHA256_PREFIX = "sha256:"


def _sha256_hex(value: object) -> str | None:
    """``"sha256:<64 hex>"`` → the hex digest; anything else → None."""
    if not isinstance(value, str) or not value.startswith(_SHA256_PREFIX):
        return None
    digest = value[len(_SHA256_PREFIX) :]
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        return None
    return digest


def _is_int(value: object) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _merkle_failure(checkpoint: dict[str, Any]) -> str | None:
    """Why the checkpoint's ``merkle`` block does not verify, or None when it does.

    None as well when the block is absent: such a checkpoint was never appended
    to a log and claims no inclusion. See the module docstring for the rules.
    """
    if "merkle" not in checkpoint or checkpoint["merkle"] is None:
        return None
    merkle = checkpoint["merkle"]
    if not isinstance(merkle, dict):
        return "merkle block is not an object"
    root = _sha256_hex(merkle.get("root"))
    leaf_hash = _sha256_hex(merkle.get("leaf_hash"))
    if root is None or leaf_hash is None:
        return "merkle block has no well-formed sha256 root and leaf_hash"
    body = json.dumps(_signing_body(checkpoint), sort_keys=True, separators=(",", ":"))
    if _leaf_hash(body.encode("utf-8")) != leaf_hash:
        return (
            "merkle leaf_hash is not the hash of this checkpoint's signed body "
            "(the block names another log entry, or the body changed after logging)"
        )
    try:
        root_version = root_version_of(merkle)
    except UnsupportedRootVersionError as exc:
        return f"merkle block: {exc}"
    tree_size = merkle.get("tree_size")
    if not _is_int(tree_size) or tree_size < 1:
        return (
            "merkle root recorded without its tree_size; a Merkle root is verified only "
            "together with its tree size (ADR-0313) — checkpoints logged before v0.106.0 "
            "lack it"
        )
    log_index = merkle.get("log_index")
    if not _is_int(log_index) or not 0 <= log_index < tree_size:
        return "merkle log_index is missing or outside the recorded tree"
    proof_field = merkle.get("inclusion_proof")
    if not isinstance(proof_field, list):
        return "merkle block carries no inclusion_proof, so inclusion cannot be verified"
    proof = [_sha256_hex(h) for h in proof_field]
    siblings = [h for h in proof if h is not None]
    if len(siblings) != len(proof) or (
        root_version == ROOT_VERSION_V1 and len(siblings) != inclusion_proof_length(tree_size)
    ):
        return "merkle inclusion_proof is malformed"
    if not verify_inclusion_proof(
        leaf_hash, log_index, siblings, root, tree_size, root_version=root_version
    ):
        return (
            f"Merkle inclusion proof for log_index={log_index} does not recompute root "
            f"{root[:16]}… at tree_size={tree_size} (root v{root_version})"
        )
    return None


def _body_leaf_hash(checkpoint: dict[str, Any]) -> str:
    """The log leaf this checkpoint's signed body hashes to (what ``sign_checkpoint`` appends)."""
    body = json.dumps(_signing_body(checkpoint), sort_keys=True, separators=(",", ":"))
    return _leaf_hash(body.encode("utf-8"))


def _merkle_log_failure(
    checkpoint: dict[str, Any], merkle_log: "MerkleLog | PostgresMerkleLog"
) -> str | None:
    """Why the checkpoint is not included in *merkle_log*, or None when it is.

    Runs after :func:`_merkle_failure`, so a present block is already well formed
    and self-consistent. A block's tree head must be reproduced from the log's own
    leaves; a checkpoint without a block must be in the log by its leaf hash.
    """
    from novafabric.trust.novaseal.merkle import MerkleError  # noqa: PLC0415

    leaf_hash = _body_leaf_hash(checkpoint)
    merkle = checkpoint.get("merkle")
    try:
        if not isinstance(merkle, dict):
            if merkle_log.find_leaf_index(leaf_hash) is None:
                return (
                    "the checkpoint carries no merkle block and its signed body is not a "
                    "leaf of the supplied Merkle log"
                )
            return None
        log_index = merkle["log_index"]
        tree_size = merkle["tree_size"]
        root = str(merkle["root"])[len(_SHA256_PREFIX) :]
        root_version = root_version_of(merkle)
        try:
            held = merkle_log.get_leaf_hash(log_index)
        except MerkleError:
            held = None
        if held != leaf_hash:
            return (
                f"the supplied Merkle log does not hold this checkpoint at "
                f"log_index={log_index} — the merkle block describes a tree that is not "
                "this log"
            )
        reproduced = merkle_log.compute_root_at_size(tree_size, root_version=root_version)
    except MerkleError as exc:
        return f"Merkle log error: {exc}"
    if reproduced != root:
        return (
            f"the supplied Merkle log's leaves do not reproduce the recorded tree head "
            f"(tree_size={tree_size}, root {root[:16]}…, root v{root_version})"
        )
    return None


def _verify_anchor(checkpoint: dict[str, Any]) -> bool:
    """Check the external anchor's ``anchored_value`` against the checkpoint.

    The anchored value is the checkpoint signature digest for a local finalize
    (``method: none``), otherwise the Merkle root (when present) or that digest.
    A mismatch is anchor tampering. The block is unsigned: this finds a value
    that disagrees with the checkpoint, not a removed block.
    """
    anchor = checkpoint.get("anchor")
    if not anchor:
        return True  # no anchor present (offline / deferred) — not a mismatch
    if not isinstance(anchor, dict):
        return False
    anchored = str(anchor.get("anchored_value", ""))
    merkle = checkpoint.get("merkle")
    if anchor.get("method") != "none" and isinstance(merkle, dict) and merkle.get("root"):
        return anchored == str(merkle["root"])
    # local finalize: anchored_value == sha256 of the signature value
    signature = checkpoint.get("signature") or {}
    if not isinstance(signature, dict):
        return False
    value = str(signature.get("value", ""))
    expected = "sha256:" + hashlib.sha256(value.encode()).hexdigest()
    return anchored == expected


def _key_history_or_failure(
    capsule_dir: Path, root: bytes, pinned: bytes | None, check: Callable[[], None]
) -> KeyHistory | LedgerVerdict:
    try:
        history = verify_attestation_lines(capsule_dir, root, check=check)
    except UnsignedAttestationLineError as exc:
        return LedgerVerdict(ok=False, exit=LedgerExit.TAMPER, reasons=[exc.reason])
    except TimeoutError:  # the caller's limit, an OSError: not a finding about the lines
        raise
    except (CapsuleEntryError, OSError, UnicodeError, yaml.YAMLError) as exc:
        return LedgerVerdict(
            ok=False,
            exit=LedgerExit.TAMPER,
            reasons=[f"attestations.jsonl or capsule.yaml cannot be read: {exc}"],
            shown_reasons=["attestations.jsonl or capsule.yaml cannot be read"],
        )
    if pinned is not None and not same_key(history.current, pinned):
        return LedgerVerdict(
            ok=False,
            exit=LedgerExit.BAD_SIGNATURE,
            reasons=[
                f"the current key (keyid {history.current_keyid}, after "
                f"{history.rotations} rotation(s) from the root) is not the pinned key"
            ],
        )
    return history


def _lines_without_a_head(capsule_dir: Path, checkpoint: dict[str, Any]) -> bool:
    """Whether ``attestations.jsonl`` holds lines the checkpoint says nothing about.

    The rotations are read from that file, so lines nothing signed could be written by
    any earlier key, together with a rotation to the key that signed the checkpoint.
    """
    if not attestation_stream_bytes(capsule_dir).strip():
        return False
    stream = Path(ATTESTATION_STREAM).stem
    return all(str(head["stream"]) != stream for head in checkpoint["streams"])


def verify_ledger(
    capsule_dir: Path,
    checkpoint_envelope: dict[str, Any] | None = None,
    verify_fn: VerifyFn | None = None,
    *,
    observed_epoch: int | None = None,
    merkle_log: "MerkleLog | PostgresMerkleLog | None" = None,
    root_public_pem: bytes | None = None,
    pinned_public_pem: bytes | None = None,
    before_stream: Callable[[str], None] = lambda _stream: None,
    check: Callable[[], None] = lambda: None,
) -> LedgerVerdict:
    """Verify the Adversary-Anchored Accountability Ledger for *capsule_dir*.

    *checkpoint_envelope* is accepted for API symmetry with the DSSE envelope
    returned by :func:`sign_checkpoint`; the verification reads the persisted
    ``.ledger/checkpoint.json`` for the signed body. *verify_fn* (when given)
    performs the cryptographic signature check; without it the verification is
    structural (chains + epoch + anchor) only. *merkle_log* (when given) is the
    log the checkpoint was appended to: inclusion is then checked against it
    rather than only against the checkpoint's own (unsigned) ``merkle`` block —
    see the module docstring for what each ``merkle_inclusion`` result proves.

    *root_public_pem*, instead of *verify_fn*, checks the signature with the key the
    capsule's rotations lead to from that root; *pinned_public_pem* additionally
    requires that key to be this one.

    *before_stream* is called with each stream the checkpoint names, before it is read,
    and *check* before each attestation line: a caller with limits raises there.

    Raises:
        ValueError: a key holds no Ed25519 public key, a pin has no root, or both
            *verify_fn* and a root are given.
    """
    if root_public_pem is None:
        if pinned_public_pem is not None:
            raise ValueError("a pinned key is checked against a root: pass root_public_pem")
    else:
        if verify_fn is not None:
            raise ValueError("pass verify_fn or root_public_pem, not both")
        require_public_key(root_public_pem, "the root")
        if pinned_public_pem is not None:
            require_public_key(pinned_public_pem, "the pinned key")

    try:
        checkpoint = _load_checkpoint(capsule_dir)
    except _UnreadableCheckpointError:
        rel = f"{LEDGER_DIRNAME}/{CHECKPOINT_FILENAME}"
        return LedgerVerdict(
            ok=False,
            exit=LedgerExit.NO_CHECKPOINT,  # the command's exit codes stay as they are
            checkpoint_unreadable=True,
            reasons=[f"the checkpoint at {checkpoint_path(capsule_dir)} cannot be read"],
            shown_reasons=[f"the checkpoint at {rel} cannot be read"],
        )
    if checkpoint is None:
        return LedgerVerdict(
            ok=False,
            exit=LedgerExit.NO_CHECKPOINT,
            reasons=[f"no checkpoint at {checkpoint_path(capsule_dir)}"],
            shown_reasons=[f"no checkpoint at {LEDGER_DIRNAME}/{CHECKPOINT_FILENAME}"],
        )

    progress = _Progress()
    verdict = _judge(
        capsule_dir,
        checkpoint,
        progress,
        verify_fn,
        observed_epoch=observed_epoch,
        merkle_log=merkle_log,
        root_public_pem=root_public_pem,
        pinned_public_pem=pinned_public_pem,
        before_stream=before_stream,
        check=check,
    )
    verdict.stream_verdicts = progress.streams
    verdict.records_checked = sum(progress.records.values())
    verdict.signature_checked = progress.signature_checked
    return verdict


def _judge(
    capsule_dir: Path,
    checkpoint: dict[str, Any],
    progress: _Progress,
    verify_fn: VerifyFn | None,
    *,
    observed_epoch: int | None,
    merkle_log: "MerkleLog | PostgresMerkleLog | None",
    root_public_pem: bytes | None,
    pinned_public_pem: bytes | None,
    before_stream: Callable[[str], None],
    check: Callable[[], None],
) -> LedgerVerdict:
    """:func:`verify_ledger` on a checkpoint that was read."""
    stream_failure = _verify_streams(capsule_dir, checkpoint, progress, before_stream)
    if stream_failure is not None:
        return stream_failure

    history: KeyHistory | None = None
    failed_signature = "checkpoint DSSE signature did not verify"
    if root_public_pem is not None:
        judged = _key_history_or_failure(capsule_dir, root_public_pem, pinned_public_pem, check)
        if isinstance(judged, LedgerVerdict):
            return judged
        history = judged
        verify_fn = functools.partial(verify_with_pem, history.current)
        failed_signature += f" with the current key (keyid {history.current_keyid})"

    progress.signature_checked = verify_fn is not None
    if verify_fn is not None and not _verify_signature(checkpoint, verify_fn):
        return LedgerVerdict(
            ok=False,
            exit=LedgerExit.BAD_SIGNATURE,
            reasons=[failed_signature],
        )

    # After the signature: a rotation that was appended but never anchored reads as
    # the old key's signature, and running the rotation again completes it.
    if history is not None and _lines_without_a_head(capsule_dir, checkpoint):
        return LedgerVerdict(
            ok=False,
            exit=LedgerExit.TAMPER,
            reasons=[
                f"{ATTESTATION_STREAM} has lines, but the checkpoint signs no head for it"
            ],
        )

    from novafabric.trust.ledger._seal_binding import binding_failure  # noqa: PLC0415

    unbound = binding_failure(capsule_dir, checkpoint)
    if unbound is not None:
        return LedgerVerdict(ok=False, exit=LedgerExit.TAMPER, reasons=[unbound])

    try:
        epoch = int(checkpoint.get("identity", {}).get("epoch", 0))
    except (AttributeError, TypeError, ValueError, OverflowError):
        return LedgerVerdict(
            ok=False,
            exit=LedgerExit.TAMPER,
            reasons=["checkpoint identity has no integer epoch"],
        )
    if observed_epoch is not None and epoch < observed_epoch:
        return LedgerVerdict(
            ok=False,
            exit=LedgerExit.EPOCH_ROLLBACK,
            reasons=[
                f"checkpoint epoch {epoch} below observed epoch {observed_epoch}"
            ],
        )

    merkle_failure = _merkle_failure(checkpoint)
    if merkle_failure is None and merkle_log is not None:
        merkle_failure = _merkle_log_failure(checkpoint, merkle_log)
    if merkle_failure is not None:
        return LedgerVerdict(
            ok=False,
            exit=LedgerExit.MERKLE_FAILURE,
            reasons=[merkle_failure],
            shown_reasons=["Merkle log error"]
            if merkle_failure.startswith("Merkle log error:")
            else None,
        )
    if merkle_log is not None:
        merkle_inclusion = MERKLE_INCLUSION_LOG
    elif isinstance(checkpoint.get("merkle"), dict):
        merkle_inclusion = MERKLE_INCLUSION_SELF_CONSISTENT
    else:
        merkle_inclusion = MERKLE_INCLUSION_NONE

    if not _verify_anchor(checkpoint):
        return LedgerVerdict(
            ok=False,
            exit=LedgerExit.ANCHOR_MISMATCH,
            reasons=["external anchor value does not match checkpoint"],
        )

    signed_streams = {str(head["stream"]) for head in checkpoint["streams"]}
    return LedgerVerdict(
        ok=True,
        exit=LedgerExit.OK,
        unanchored_streams=tuple(
            f"{name}.jsonl"
            for name in _streams_present(capsule_dir)
            if name not in signed_streams
        ),
        merkle_inclusion=merkle_inclusion,
        current_keyid=None if history is None else history.current_keyid,
        rotations=0 if history is None else history.rotations,
    )
