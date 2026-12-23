"""Local finalize anchor (ADR-0094 A) — shared by ``nova ledger`` and ``nova evidence``.

One function, :func:`anchor_capsule`, performs the offline-safe local anchor
path: build a per-stream sidecar chain for every ``.jsonl`` evidence stream,
build + DSSE-sign a multi-stream checkpoint, and bind the signature digest as
a local finalize anchor (``method: none`` — no TSA required). The ``.jsonl``
evidence streams are never modified (additive invariant).
"""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

from novafabric._bounded_yaml import safe_load
from novafabric._capsule_fs import CapsuleEntryError, read_capsule_file
from novafabric.trust.ledger._chain import LEDGER_DIRNAME, refuse_linked_ledger, write_chain
from novafabric.trust.ledger._checkpoint import (
    CHECKPOINT_FILENAME,
    CheckpointRecord,
    build_checkpoint,
    checkpoint_path,
    sign_checkpoint,
    write_checkpoint,
)


class _PemSigner(Protocol):
    """A DSSE signer that also exposes its public key PEM (e.g. ``LocalSigner``)."""

    keyid: str

    @property
    def public_pem(self) -> bytes: ...

    def sign(self, data: bytes) -> bytes: ...


def discover_jsonl_streams(capsule_dir: Path) -> list[str]:
    """Names of every ``.jsonl`` evidence stream in the capsule (sorted)."""
    return sorted(p.name[: -len(".jsonl")] for p in capsule_dir.glob("*.jsonl"))


#: The stream ``nova evidence attest-replay --anchor`` appends attestation digests to.
ATTESTATION_STREAM = "attestations.jsonl"
#: DSSE payload type a line's signature is bound to, so it vouches for nothing else.
ATTESTATION_LINE_TYPE = "application/vnd.novafabric.attestation-line+json"
_OPERATION = "ledger anchor"


class UnsignedAttestationLineError(ValueError):
    """A line of ``attestations.jsonl`` is not one this key signed for this capsule."""

    def __init__(self, number: int, why: str, remedy: str) -> None:
        super().__init__(
            f"{ATTESTATION_STREAM} line {number} {why}; the ledger chains only lines that "
            f"the anchoring key signed for this capsule. {remedy} Nothing was written: an "
            "existing checkpoint still verifies the lines it was made over "
            "(`nova ledger verify`)."
        )


_UNSIGNED_REMEDY = "Lines written before lines were signed cannot be re-anchored."
_OTHER_KEY_REMEDY = (
    "Anchor with the key that signed the lines; if this is that key, the line was edited."
)


class SealedLedgerError(ValueError):
    """Anchoring would rewrite a file the capsule's seal covers, breaking the seal."""

    def __init__(self, files: str, remedy: str) -> None:
        super().__init__(
            f"the seal covers {files}, which anchoring would rewrite, breaking the seal. "
            "Nothing was written: an existing checkpoint still verifies (`nova ledger "
            f"verify`). {remedy}"
        )


_NO_REANCHOR_REMEDY = "This capsule cannot be anchored again: no command re-seals a capsule."
_LEDGER_ONLY_REMEDY = (
    "Attest without --anchor, or anchor with `nova ledger anchor`, which appends no line."
)


def refuse_rewriting_sealed_files(capsule_dir: Path, *, appending: bool = False) -> None:
    """Refuse an anchor that would write over a file the seal covers.

    *appending* also counts ``attestations.jsonl``, which ``attest-replay --anchor``
    appends to before anchoring. A seal without per-file digests covers no file.

    Raises:
        SealedLedgerError: nothing may be written.
    """
    from novafabric.trust.novaseal.capsule_verify import (  # noqa: PLC0415
        capsule_digest_binding,
        files_not_covered,
        named_files,
    )

    binding = capsule_digest_binding(capsule_dir)
    if binding is None or not binding.digests_present:
        return
    written = anchor_output_names(capsule_dir)
    if not appending:
        written = written - {ATTESTATION_STREAM}
    covered = sorted(
        name
        for name in written - files_not_covered(binding)
        if (capsule_dir / name).is_file()
    )
    if covered:
        # Only the appended stream: an anchor that appends nothing is still possible.
        stream_only = covered == [ATTESTATION_STREAM]
        remedy = _LEDGER_ONLY_REMEDY if stream_only else _NO_REANCHOR_REMEDY
        raise SealedLedgerError(named_files(covered), remedy)


def _line_bytes(record: dict[str, Any]) -> bytes:
    # Lazy, here and below: the evidence package imports this one back.
    from novafabric.evidence.intoto import dsse_pae  # noqa: PLC0415

    body = {key: value for key, value in record.items() if key != "signature"}
    return dsse_pae(
        ATTESTATION_LINE_TYPE,
        json.dumps(body, sort_keys=True, separators=(",", ":")).encode(),
    )


def sign_attestation_line(record: dict[str, Any], signer: _PemSigner) -> dict[str, Any]:
    """*record* with the signature that lets an anchor chain it."""
    signature = base64.b64encode(signer.sign(_line_bytes(record))).decode("ascii")
    return {**record, "signature": {"keyid": signer.keyid, "sig": signature}}


#: Record type of a key-rotation line: its ``incoming_public_pem`` becomes trusted once the
#: line verifies under a key already trusted. Covered by the signature, like every field.
KEY_ROTATION_TYPE = "key_rotation"


def sign_key_rotation(
    outgoing: _PemSigner, incoming_public_pem: bytes, *, run_id: str
) -> dict[str, Any]:
    """A rotation line, signed by *outgoing*, that vouches for *incoming_public_pem*."""
    record = {
        "run_id": run_id,
        "type": KEY_ROTATION_TYPE,
        "incoming_public_pem": incoming_public_pem.decode("ascii"),
    }
    return sign_attestation_line(record, outgoing)


def _run_ids(capsule_dir: Path) -> set[str]:
    """The names a line of this capsule may carry: its directory and its ``run_id``."""
    names = {capsule_dir.resolve().name}
    try:
        manifest = safe_load(
            read_capsule_file(capsule_dir, "capsule.yaml", operation=_OPERATION)
        )
    except (OSError, ValueError, CapsuleEntryError):
        return names
    if isinstance(manifest, dict) and isinstance(manifest.get("run_id"), str):
        names.add(manifest["run_id"])
    return names


def operator_root(root_public_pem: bytes | None, signer: _PemSigner) -> bytes:
    """The root the attestation lines are checked against.

    An explicit root is used as given. None means the anchoring key is the root (the old
    behaviour, which accepts a self-made chain). An empty explicit root is refused: it
    must not fall back to the anchoring key.

    Raises:
        ValueError: the explicit root holds no key.
    """
    if root_public_pem is None:
        return signer.public_pem
    if not root_public_pem.strip():
        raise ValueError("the operator root is empty: --root-pubkey names a file with no key")
    return root_public_pem


def verify_attestation_lines(capsule_dir: Path, public_pem: bytes) -> None:
    """Refuse an ``attestations.jsonl`` holding a line *public_pem* did not sign here.

    The stream is written after sealing by design, so the seal cannot vouch for it.

    Raises:
        UnsignedAttestationLineError: a line is not a record, carries no signature that
            verifies, or names another capsule.
        CapsuleEntryError: the stream is a link or not a regular file.
    """
    from novafabric.evidence.signing import verify_with_pem  # noqa: PLC0415

    try:
        data = read_capsule_file(capsule_dir, ATTESTATION_STREAM, operation=_OPERATION)
    except FileNotFoundError:
        return
    run_ids = _run_ids(capsule_dir)
    # Keys the root has vouched for, in order. A rotation line adds its incoming key only
    # after it verifies under one of them, so a stranger's rotation vouches for nothing.
    trusted: list[bytes] = [public_pem]
    # A rotation retires the key that signed it: a later line from that key is refused,
    # while the lines it signed before the rotation stay valid.
    # The same split the chain uses: every line it would hash is checked here.
    for number, line in enumerate(data.splitlines(), start=1):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
            signature = base64.b64decode(record["signature"]["sig"], validate=True)
            body = _line_bytes(record)
            keyid = str(record["signature"].get("keyid", "unknown"))[:80]
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
            raise UnsignedAttestationLineError(
                number, "carries no signature", _UNSIGNED_REMEDY
            ) from exc
        signer_index = next(
            (i for i, key in enumerate(trusted) if verify_with_pem(key, body, signature)), None
        )
        if signer_index is None:
            raise UnsignedAttestationLineError(
                number,
                f"is not signed by this key (its signature names keyid {keyid})",
                _OTHER_KEY_REMEDY,
            )
        if record.get("run_id") not in run_ids:
            raise UnsignedAttestationLineError(
                number, "was signed for another capsule", "Anchor that capsule instead."
            )
        if record.get("type") == KEY_ROTATION_TYPE:
            incoming = record.get("incoming_public_pem")
            if not isinstance(incoming, str) or not incoming:
                raise UnsignedAttestationLineError(
                    number, "is a key rotation that names no incoming key", _OTHER_KEY_REMEDY
                )
            trusted.pop(signer_index)
            trusted.append(incoming.encode("ascii"))


def anchor_output_names(capsule_dir: Path) -> frozenset[str]:
    """Exactly the capsule-relative files anchoring this capsule writes."""
    return frozenset(
        {
            ATTESTATION_STREAM,
            f"{LEDGER_DIRNAME}/{CHECKPOINT_FILENAME}",
            *(
                f"{LEDGER_DIRNAME}/{stream}.chain.json"
                for stream in discover_jsonl_streams(capsule_dir)
            ),
        }
    )


def refuse_linked_outputs(capsule_dir: Path) -> None:
    """Refuse, before anything is written, a link where anchoring would write.

    Raises:
        CapsuleEntryError: ``.ledger/`` or a file in it is a link or a special file.
    """
    streams = {*discover_jsonl_streams(capsule_dir), ATTESTATION_STREAM.removesuffix(".jsonl")}
    refuse_linked_ledger(
        capsule_dir, [CHECKPOINT_FILENAME, *(f"{name}.chain.json" for name in sorted(streams))]
    )


def anchor_outputs_outside_seal(capsule_dir: Path) -> frozenset[str]:
    """The anchor's files added after the capsule was sealed.

    An attestation is not refused for them, and never reads or counts them: the
    names alone do not show that an anchor wrote what is in them.
    """
    from novafabric.trust.novaseal.capsule_verify import (  # noqa: PLC0415
        capsule_digest_binding,
    )

    binding = capsule_digest_binding(capsule_dir)
    if binding is None:
        return frozenset()
    return frozenset(binding.unlisted) & anchor_output_names(capsule_dir)


def anchor_exclude(capsule_dir: Path) -> Callable[[Path], bool]:
    """``capsule_root``'s *exclude* for the anchor's files added after sealing."""
    skipped = anchor_outputs_outside_seal(capsule_dir)
    return lambda path: path.relative_to(capsule_dir).as_posix() in skipped


def anchor_capsule(
    capsule_dir: Path,
    signer: _PemSigner,
    *,
    node_id: str = "local",
    epoch: int = 0,
    agent_id: str | None = None,
    principal: str | None = None,
    root_public_pem: bytes | None = None,
) -> CheckpointRecord:
    """Run the local finalize anchor path over every ``.jsonl`` stream.

    *root_public_pem* is the operator-held root the ``attestations.jsonl`` lines are
    checked against (ADR draft, key rotation). It is never read from the capsule. When
    it is ``None`` the anchoring key is the root, as before: that lets a self-made chain
    in, so an operator who has a root should pass it.

    Writes ``<capsule>/.ledger/<stream>.chain.json`` per stream and a signed
    ``<capsule>/.ledger/checkpoint.json`` with a local finalize anchor.
    Returns the persisted :class:`CheckpointRecord`.

    Raises :class:`ValueError` when the capsule has no ``.jsonl`` streams, and, before
    anything is written, :class:`SealedLedgerError` when the seal covers a file this
    would rewrite or :class:`UnsignedAttestationLineError` for an
    ``attestations.jsonl`` line this key did not sign.
    """
    streams = discover_jsonl_streams(capsule_dir)
    if not streams:
        raise ValueError(f"no .jsonl evidence streams under {capsule_dir}")
    root = operator_root(root_public_pem, signer)
    refuse_linked_outputs(capsule_dir)
    refuse_rewriting_sealed_files(capsule_dir)
    verify_attestation_lines(capsule_dir, root)

    for stream in streams:
        write_chain(capsule_dir, stream)

    record = build_checkpoint(
        capsule_dir,
        node_id=node_id,
        epoch=epoch,
        epoch_pubkey=signer.public_pem.decode(),
        agent_id=agent_id,
        principal=principal,
    )
    # A sealed capsule's seal does not cover .ledger/: the checkpoint names the seal
    # it sits beside, so the directory cannot be moved to another capsule unnoticed.
    from novafabric.trust.ledger._seal_binding import (  # noqa: PLC0415
        SEAL_BINDING_KEY,
        current_seal_id,
    )

    seal_id = current_seal_id(capsule_dir)
    if seal_id is not None:
        record.extensions = {**(record.extensions or {}), SEAL_BINDING_KEY: seal_id}
    sign_checkpoint(record, signer, capsule_dir=capsule_dir, persist=False)

    # Local finalize anchor: bind the signature digest (offline-safe; no TSA).
    sig_value = str((record.signature or {}).get("value", ""))
    record.anchor = {
        "method": "none",
        "anchored_value": "sha256:" + hashlib.sha256(sig_value.encode()).hexdigest(),
        "anchored_at": datetime.now(timezone.utc).isoformat(),
    }
    path = checkpoint_path(capsule_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_checkpoint(path, record)
    return record
