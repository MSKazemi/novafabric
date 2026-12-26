"""Local finalize anchor (ADR-0094 A) — shared by ``nova ledger`` and ``nova evidence``.

One function, :func:`anchor_capsule`, performs the offline-safe local anchor
path: build a per-stream sidecar chain for every ``.jsonl`` evidence stream,
build + DSSE-sign a multi-stream checkpoint, and bind the signature digest as
a local finalize anchor (``method: none`` — no TSA required). Anchoring never
modifies a ``.jsonl`` evidence stream (additive invariant).

Key rotation (:func:`rotate_key`) appends one line to ``attestations.jsonl``, signed
by the outgoing key, that names the incoming key and hashes every byte before it.
Only the key in force after the last such line may sign. A rotation is not a
revocation: the outgoing key can still remove it and everything after it, which is
seen only by a verifier that already knows the incoming key.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Protocol

import yaml
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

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
        #: What is wrong with which line, without the advice that is about anchoring.
        self.reason = f"{ATTESTATION_STREAM} line {number} {why}"
        super().__init__(
            f"{self.reason}; the ledger chains only lines that "
            f"the anchoring key signed for this capsule. {remedy} Nothing was written: an "
            "existing checkpoint still verifies the lines it was made over "
            "(`nova ledger verify`)."
        )


_UNSIGNED_REMEDY = "Lines written before lines were signed cannot be re-anchored."
_OTHER_KEY_REMEDY = (
    "Anchor with the key that signed the lines; if this is that key, the line was edited."
)
_BAD_ROTATION_REMEDY = "This capsule cannot be anchored again while the line is there."


class NotCurrentKeyError(ValueError):
    """The signing key is not the one the capsule's key rotations leave in force."""

    def __init__(self, current: bytes) -> None:
        super().__init__(
            "the signing key is not the current key of this capsule's ledger (current keyid "
            f"{_keyid(current)}: the root, after the key rotations in {ATTESTATION_STREAM}). "
            "No checkpoint was signed with it."
        )


def _keyid(public_pem: bytes) -> str:
    """As ``LocalSigner.keyid``: of the key's canonical PEM, not of the bytes of a file."""
    try:
        public_pem = serialization.load_pem_public_key(public_pem).public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    except (ValueError, UnsupportedAlgorithm):
        pass  # a rotation line may name something that is no key; name those bytes
    return "sha256:" + hashlib.sha256(public_pem).hexdigest()


def _public_key_bytes(public_pem: bytes) -> bytes:
    """The raw Ed25519 key, so two PEM spellings of one key compare equal.

    Raises:
        ValueError: *public_pem* is not an Ed25519 public key in PEM format.
    """
    try:
        key = serialization.load_pem_public_key(public_pem)
    except (ValueError, UnsupportedAlgorithm) as exc:
        raise ValueError("not an Ed25519 public key in PEM format") from exc
    if not isinstance(key, Ed25519PublicKey):
        raise ValueError("not an Ed25519 public key in PEM format")
    return key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)


def same_key(first: bytes, second: bytes) -> bool:
    """Whether two PEMs hold the same Ed25519 public key (ValueError if either holds none)."""
    return _public_key_bytes(first) == _public_key_bytes(second)


def require_public_key(public_pem: bytes, what: str) -> None:
    """Refuse *what* unless it holds an Ed25519 public key.

    Raises:
        ValueError: it does not.
    """
    try:
        _public_key_bytes(public_pem)
    except ValueError as exc:
        raise ValueError(f"{what} is not an Ed25519 public key in PEM format") from exc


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


def refuse_rewriting_sealed_files(
    capsule_dir: Path, *, appending: bool = False, remedy: str | None = None
) -> None:
    """Refuse an anchor that would write over a file the seal covers.

    *appending* also counts ``attestations.jsonl``, which ``attest-replay --anchor``
    appends to before anchoring. A seal without per-file digests covers no file.
    *remedy* replaces the advice about anchoring for a caller that is doing something else.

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
        remedy = remedy or (_LEDGER_ONLY_REMEDY if stream_only else _NO_REANCHOR_REMEDY)
        raise SealedLedgerError(named_files(covered), remedy)


class LedgerNotWritableError(ValueError):
    """The ledger cannot be written, so nothing else may be written either."""


def _stream_problem(capsule_dir: Path, *, appending: bool) -> str:
    """Why the anchor could not chain every stream, or "" when it can."""
    for name in discover_jsonl_streams(capsule_dir):
        path = capsule_dir / f"{name}.jsonl"
        if not path.is_file():
            return f"{path.name} is not a regular file"
        if not os.access(path, os.R_OK):
            return f"{path.name} is not readable"
    # The checkpoint covers every chain in .ledger/, so each needs its stream.
    for chain in sorted((capsule_dir / LEDGER_DIRNAME).glob("*.chain.json")):
        stream = chain.name.removesuffix(".chain.json") + ".jsonl"
        if appending and stream == ATTESTATION_STREAM:
            continue  # the caller's line creates it
        if not (capsule_dir / stream).exists():
            return (
                f"{LEDGER_DIRNAME}/{chain.name} was made over {stream}, which is gone "
                "(restore the stream)"
            )
    return ""


def _refuse_held_ledger(capsule_dir: Path) -> None:
    from novafabric.capsule._held import replace_blocked  # noqa: PLC0415

    names = [
        f"{LEDGER_DIRNAME}/{CHECKPOINT_FILENAME}",
        *sorted(anchor_output_names(capsule_dir) - {ATTESTATION_STREAM}),
    ]
    there = next((name for name in names if os.path.lexists(capsule_dir / name)), None)
    if there is None:
        return
    blocked = replace_blocked(capsule_dir / there, capsule=capsule_dir)
    if blocked is not None:
        raise LedgerNotWritableError(
            f"{blocked} An anchor would replace {there}. Nothing was written."
        )


def require_writable_ledger(capsule_dir: Path, *, appending: bool = False) -> None:
    """Refuse, before the first write, what would stop an anchor half way.

    A rotation and ``attest-replay --anchor`` append their line before the anchor runs;
    they pass *appending*.

    A legal hold or WORM lock keeps a ledger that is there: another anchor would replace
    its checkpoint. A first anchor only adds files, and is written.

    Raises:
        LedgerNotWritableError: nothing may be written.
        CapsuleEntryError: a link or special file where the ledger writes.
    """
    refuse_linked_outputs(capsule_dir)
    _refuse_held_ledger(capsule_dir)
    ledger = capsule_dir / LEDGER_DIRNAME
    target, problem = capsule_dir, ""
    if os.path.lexists(ledger):
        if ledger.is_dir():
            target = ledger
        else:
            problem = f"{LEDGER_DIRNAME} is not a directory"
    if not problem and not os.access(target, os.W_OK | os.X_OK):
        problem = f"{target.name} is not writable"
    if not problem:
        outputs = anchor_output_names(capsule_dir) | {
            f"{LEDGER_DIRNAME}/{Path(ATTESTATION_STREAM).stem}.chain.json"
        }
        taken = sorted(name for name in outputs if (capsule_dir / name).is_dir())
        if taken:
            problem = f"{taken[0]} is a directory"
    problem = problem or _stream_problem(capsule_dir, appending=appending)
    if problem:
        raise LedgerNotWritableError(f"{problem}. Nothing was written.")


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
    outgoing: _PemSigner,
    incoming_public_pem: bytes,
    *,
    run_id: str,
    prior: bytes,
    seal_capsule_id: str | None = None,
) -> dict[str, Any]:
    """A rotation line, signed by *outgoing*, that hands over to *incoming_public_pem*.

    *prior* is every byte of the stream before the line; its hash is signed, so the
    incoming key cannot change what was there when it took over. *seal_capsule_id* is
    the id of the capsule's seal, when it has one: two capsules can share a name, and
    the hash of no lines, but not a seal.
    """
    record = {
        "run_id": run_id,
        "type": KEY_ROTATION_TYPE,
        "incoming_public_pem": incoming_public_pem.decode("ascii"),
        "prior_sha256": hashlib.sha256(prior).hexdigest(),
    }
    if seal_capsule_id is not None:
        record["seal_capsule_id"] = seal_capsule_id
    return sign_attestation_line(record, outgoing)


def manifest_run_id(capsule_dir: Path) -> str | None:
    """The ``run_id`` of the capsule's manifest (the signed one when sealed), or None."""
    from novafabric._capsule_manifest import (  # noqa: PLC0415
        CapsuleManifestError,
        read_capsule_manifest,
    )

    try:
        manifest = read_capsule_manifest(capsule_dir, operation=_OPERATION)
    except (CapsuleManifestError, OSError, ValueError):
        return None
    value = manifest.data.get("run_id") if manifest is not None else None
    return value if isinstance(value, str) and value else None


def _run_ids(capsule_dir: Path) -> set[str]:
    """The names a line written before any rotation may carry: directory and ``run_id``.

    Released versions signed the directory name into every line. A rotation line and
    the lines after it are newer than that and must carry :func:`manifest_run_id`, so
    that a directory name, which anyone can choose, does not move them.
    """
    names = {capsule_dir.resolve().name}
    try:
        manifest = safe_load(
            read_capsule_file(capsule_dir, "capsule.yaml", operation=_OPERATION)
        )
    except (OSError, ValueError, CapsuleEntryError, yaml.YAMLError):  # UnicodeError too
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
    require_public_key(root_public_pem, "--root-pubkey")
    return root_public_pem


@dataclass(frozen=True)
class KeyHistory:
    """The keys that held a capsule's ledger: the root first, the current key last."""

    keys: tuple[bytes, ...]

    @property
    def current(self) -> bytes:
        return self.keys[-1]

    @property
    def current_keyid(self) -> str:
        return _keyid(self.current)

    @property
    def rotations(self) -> int:
        return len(self.keys) - 1


def attestation_stream_bytes(capsule_dir: Path) -> bytes:
    """``attestations.jsonl`` as it is on disk; empty when there is none.

    Raises:
        CapsuleEntryError: the stream is a link or not a regular file.
    """
    try:
        return read_capsule_file(capsule_dir, ATTESTATION_STREAM, operation=_OPERATION)
    except FileNotFoundError:
        return b""


def verify_attestation_lines(
    capsule_dir: Path, public_pem: bytes, *, check: Callable[[], None] = lambda: None
) -> KeyHistory:
    """Refuse an ``attestations.jsonl`` holding a line the key in force did not sign here.

    The stream is written after sealing by design, so the seal cannot vouch for it.
    *public_pem* is the root. Returns the keys it has handed over to. *check* is called
    before each line, so that a caller with a time limit can stop.

    Raises:
        UnsignedAttestationLineError: a line is not a record, carries no signature that
            verifies, names another capsule, or is a key rotation that is not acceptable.
        CapsuleEntryError: the stream is a link or not a regular file.
    """
    data = attestation_stream_bytes(capsule_dir)
    return _key_history(data, public_pem, capsule_dir, check)


def _key_history(
    data: bytes, root: bytes, capsule_dir: Path, check: Callable[[], None] = lambda: None
) -> KeyHistory:
    from novafabric.evidence.signing import verify_with_pem  # noqa: PLC0415

    run_ids = _run_ids(capsule_dir)
    own = manifest_run_id(capsule_dir)

    # Only the last key signs: a rotation retires the key that signed it, while the
    # lines it signed before the rotation stay valid. A stranger's rotation fails the
    # signature check, so it vouches for nothing.
    keys = [root]
    end = 0
    # The same split the chain uses: every line it would hash is checked here.
    for number, line in enumerate(data.splitlines(keepends=True), start=1):
        start, end = end, end + len(line)
        check()
        if not line.strip():
            continue
        try:
            record = json.loads(line)
            signature = base64.b64decode(record["signature"]["sig"], validate=True)
            body = _line_bytes(record)
            keyid = str(record["signature"].get("keyid", "unknown"))
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError) as exc:
            raise UnsignedAttestationLineError(
                number, "carries no signature", _UNSIGNED_REMEDY
            ) from exc
        if not verify_with_pem(keys[-1], body, signature):
            if len(keyid) > 80:  # left out whole: a part of it could pass a cleaner
                keyid = "(not well formed)"
            raise UnsignedAttestationLineError(
                number,
                f"is not signed by this key (its signature names keyid {keyid})",
                _OTHER_KEY_REMEDY,
            )
        run_id = record.get("run_id")
        rotation = record.get("type") == KEY_ROTATION_TYPE
        accepted = {own} if rotation or len(keys) > 1 else run_ids
        if not isinstance(run_id, str) or run_id not in accepted:
            raise UnsignedAttestationLineError(
                number, "was signed for another capsule", "Anchor that capsule instead."
            )
        if rotation:
            keys.append(_incoming_key(record, number, data[:start], keys))
            _require_rotation_of_this_seal(record, number, capsule_dir)
    return KeyHistory(tuple(keys))


def _seal_covers_attestations(capsule_dir: Path) -> bool:
    """Whether the seal holds ``attestations.jsonl`` exactly as it is now."""
    from novafabric.trust.novaseal.capsule_verify import (  # noqa: PLC0415
        capsule_digest_binding,
        files_not_covered,
    )

    binding = capsule_digest_binding(capsule_dir)
    return (
        binding is not None
        and binding.digests_present
        and ATTESTATION_STREAM not in files_not_covered(binding)
    )


def _require_rotation_of_this_seal(
    record: dict[str, Any], number: int, capsule_dir: Path
) -> None:
    """Refuse a rotation line that was signed for another capsule of the same name.

    With a seal, the line must name it, or the seal must cover it (the rotation came
    first). The unseal record is not asked then: anyone can write one. Without a seal
    there is nothing to hold a line that names none; a line that names one must name a
    seal this capsule had removed.
    """
    from novafabric.trust.ledger._seal_binding import (  # noqa: PLC0415
        carried_seal_ids,
        current_seal_id,
    )

    named = record.get("seal_capsule_id")
    if os.path.lexists(capsule_dir / ".seal"):
        if named is not None and named == current_seal_id(capsule_dir):
            return
        if _seal_covers_attestations(capsule_dir):
            return
    elif named is None or (isinstance(named, str) and named in carried_seal_ids(capsule_dir)):
        return
    raise UnsignedAttestationLineError(
        number,
        "is a key rotation that was not signed for this capsule's seal, "
        "and the seal does not cover it",
        _BAD_ROTATION_REMEDY,
    )


def _incoming_key(
    record: dict[str, Any], number: int, prior: bytes, keys: list[bytes]
) -> bytes:
    """The key a signed rotation line hands over to, or a refusal of the line."""

    def _refused(why: str) -> UnsignedAttestationLineError:
        return UnsignedAttestationLineError(number, why, _BAD_ROTATION_REMEDY)

    incoming = record.get("incoming_public_pem")
    try:
        pem = incoming.encode("ascii") if isinstance(incoming, str) else b""
        raw = _public_key_bytes(pem)
    except ValueError as exc:
        raise _refused(
            "is a key rotation whose incoming key is not an Ed25519 public key"
        ) from exc
    # A retired key stays retired: rotating back would accept it again.
    if any(raw == _public_key_bytes(key) for key in keys):
        raise _refused("is a key rotation to a key this capsule has already used")
    if record.get("prior_sha256") is None:
        raise _refused(
            "is a key rotation without prior_sha256, so it does not fix the lines before "
            "it (earlier releases could write such a line through the library)"
        )
    if record["prior_sha256"] != hashlib.sha256(prior).hexdigest():
        raise _refused(
            "does not match the lines before it (prior_sha256 differs: a line was added, "
            "edited, removed or reordered)"
        )
    return pem


def require_not_rotated_away(data: bytes, public_pem: bytes) -> None:
    """Refuse *public_pem* when the last rotation line in *data* hands over to another key.

    The lines are not verified here: one that does not verify already stops every anchor.

    Raises:
        NotCurrentKeyError: the stream rotates to another key.
    """
    incoming: object = None
    for line in data.splitlines():
        try:
            record = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(record, dict) and record.get("type") == KEY_ROTATION_TYPE:
            incoming = record.get("incoming_public_pem")
    if incoming is None:
        return
    current = str(incoming).encode("utf-8", errors="replace")
    try:
        kept = same_key(current, public_pem)
    except ValueError:
        kept = False
    if not kept:
        raise NotCurrentKeyError(current)


def require_current_key(history: KeyHistory, public_pem: bytes) -> None:
    """Refuse a signer other than the key *history* leaves in force.

    Raises:
        NotCurrentKeyError: it is another key.
    """
    if not same_key(history.current, public_pem):
        raise NotCurrentKeyError(history.current)


def append_attestation_line(
    capsule_dir: Path, make: Callable[[bytes], dict[str, Any]], *, operation: str
) -> None:
    """Append the record *make* builds from the stream's bytes, under the stream's lock.

    A rotation line hashes the bytes before it, and a key that was rotated away must
    not append: both hold only if no other append lands between the read and the write.
    """
    from novafabric._capsule_fs import open_capsule_member_for_write  # noqa: PLC0415
    from novafabric.capture._line_append import append_line, append_lock  # noqa: PLC0415

    path = capsule_dir / ATTESTATION_STREAM
    with open_capsule_member_for_write(path, mode="a", operation=operation) as fh:
        with append_lock(fh, name=path.name):
            record = make(attestation_stream_bytes(capsule_dir))
            line = json.dumps(record, sort_keys=True, separators=(",", ":")) + "\n"
            # Never through a link; a failed write leaves no partial line, and a
            # stream ending in a partial record is refused (strict).
            append_line(fh, line.encode("utf-8"), strict=True, name=path.name, path=path)


_NO_ROTATION_REMEDY = "This capsule's ledger key cannot be rotated."


def _require_rotatable(history: KeyHistory, outgoing: bytes, incoming: bytes) -> None:
    if not same_key(history.current, outgoing):
        raise ValueError(
            "--rotate-from is not the current key of this capsule's ledger (current keyid "
            f"{history.current_keyid}). Nothing was written."
        )
    if any(same_key(key, incoming) for key in history.keys):
        raise ValueError(
            "--key has already been used in this capsule's ledger: rotate to a new key. "
            "Nothing was written."
        )


def rotate_key(
    capsule_dir: Path,
    outgoing: _PemSigner,
    incoming_public_pem: bytes,
    *,
    root_public_pem: bytes,
) -> bool:
    """Append the line that hands the ledger from *outgoing* to *incoming_public_pem*.

    The first half of a rotation; :func:`anchor_capsule` with the incoming key is the
    second. *root_public_pem* is required: a capsule without attestation lines records
    no key, so only the operator's root can tell a wrong *outgoing* key from the right
    one. Returns False, writing nothing, when the last rotation is already this one
    (a run that stopped before its anchor).

    Raises:
        SealedLedgerError: the seal covers a file the rotation would write.
        UnsignedAttestationLineError: a line already there is not acceptable.
        ValueError: a key is unusable, *outgoing* is not current, or the incoming key
            was already used. Nothing is written by any of these.
    """
    from novafabric._capsule_manifest import SEALED_ENVELOPE  # noqa: PLC0415
    from novafabric.trust.ledger._seal_binding import current_seal_id  # noqa: PLC0415

    root = operator_root(root_public_pem, outgoing)
    refuse_rewriting_sealed_files(capsule_dir, appending=True, remedy=_NO_ROTATION_REMEDY)
    require_writable_ledger(capsule_dir, appending=True)
    seal_id = current_seal_id(capsule_dir)
    if seal_id is None and os.path.lexists(capsule_dir / ".seal"):
        raise ValueError(
            f"{SEALED_ENVELOPE} holds no readable seal to sign into the rotation line. "
            "Nothing was written."
        )
    run_id = manifest_run_id(capsule_dir)
    if run_id is None:
        raise ValueError(
            "this capsule's manifest has no readable run_id to sign into the rotation "
            "line. Nothing was written."
        )
    history = verify_attestation_lines(capsule_dir, root)
    if (
        history.rotations
        and same_key(history.current, incoming_public_pem)
        and same_key(history.keys[-2], outgoing.public_pem)
    ):
        return False
    # Before the stream is opened, which would create it.
    _require_rotatable(history, outgoing.public_pem, incoming_public_pem)

    def _line(data: bytes) -> dict[str, Any]:
        # Judged again on the very bytes the line commits to.
        now = _key_history(data, root, capsule_dir)
        _require_rotatable(now, outgoing.public_pem, incoming_public_pem)
        # append_line ends an unterminated last line first, so that newline is prior too.
        prior = data if not data or data.endswith(b"\n") else data + b"\n"
        return sign_key_rotation(
            outgoing,
            incoming_public_pem,
            run_id=run_id,
            prior=prior,
            seal_capsule_id=seal_id,
        )

    append_attestation_line(capsule_dir, _line, operation="nova ledger anchor --rotate-from")
    return True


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
    checked against. It is never read from the capsule. With it, *signer* must be the
    key in force after the stream's key rotations. When it is ``None`` the anchoring
    key is the root, as before: that lets a self-made chain in, and a retired key is
    not refused, so an operator who has a root should pass it.

    Writes ``<capsule>/.ledger/<stream>.chain.json`` per stream and a signed
    ``<capsule>/.ledger/checkpoint.json`` with a local finalize anchor.
    Returns the persisted :class:`CheckpointRecord`.

    Raises :class:`ValueError` when the capsule has no ``.jsonl`` streams, and, before
    anything is written, :class:`SealedLedgerError` when the seal covers a file this
    would rewrite, :class:`UnsignedAttestationLineError` for an
    ``attestations.jsonl`` line that is not acceptable, or :class:`NotCurrentKeyError`.
    """
    streams = discover_jsonl_streams(capsule_dir)
    if not streams:
        raise ValueError(f"no .jsonl evidence streams under {capsule_dir}")
    root = operator_root(root_public_pem, signer)
    refuse_linked_outputs(capsule_dir)
    refuse_rewriting_sealed_files(capsule_dir)
    require_writable_ledger(capsule_dir)
    history = verify_attestation_lines(capsule_dir, root)
    if root_public_pem is not None:
        require_current_key(history, signer.public_pem)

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
