"""Forward-secure per-node signing key ratchet (ADR-0089, gap-015).

Epoch chain: a per-node seed ``K_0``; ``K_{i+1} = HKDF-SHA256(K_i,
info="novaseal-ratchet-v1")``; the epoch-i Ed25519 signing key is derived
deterministically from ``K_i``.  After rotation the previous chain key is
best-effort securely erased (overwrite + delete — honest limits: journaling
filesystems and SSD wear-levelling may retain stale blocks; see ADR-0089).

Security property: compromise of a node at epoch N cannot forge signatures
for epochs < N.  Current/future epochs remain forgeable until detected —
this module never claims otherwise.

Everything here is opt-in (experimental); the legacy static-key NovaSeal
paths remain the default and continue to verify.
"""

from __future__ import annotations

import hashlib
import os
import secrets
from datetime import datetime, timezone
from pathlib import Path

from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from pydantic import BaseModel

from novafabric._decode_error import without_document
from novafabric._lines import split_lines
from novafabric._paths import nova_home
from novafabric._safe_path import (
    UnsafePathSegmentError,
    require_path_segment,
    write_private_file,
)

_CHAIN_INFO = b"novaseal-ratchet-v1"
_SIGNING_INFO = b"novaseal-ratchet-v1-signing"


class RatchetError(Exception):
    """Raised on ratchet state corruption or invalid operations."""


class EpochMonotonicityError(RatchetError):
    """Raised when a seal's epoch goes backwards for a node."""


class RatchetState(BaseModel):
    """Persisted per-node ratchet state (current epoch only)."""

    node_id: str
    epoch: int
    chain_key_hex: str
    rotated_at: str


class EpochRecord(BaseModel):
    """One append-only epoch-pubkey registry row."""

    node_id: str
    epoch: int
    public_key_pem: str
    rotated_at: str


def ratchet_dir() -> Path:
    """Ratchet state directory: ``$NOVAFABRIC_HOME/seal/ratchet``.

    Override with ``NOVAFABRIC_RATCHET_DIR``.
    """
    env = os.environ.get("NOVAFABRIC_RATCHET_DIR")
    return Path(env) if env else nova_home() / "seal" / "ratchet"


def _state_path(state_dir: Path, node_id: str) -> Path:
    """``<state_dir>/<node_id>.json``; *node_id* must be one safe path segment.

    ``nova serve`` already refuses an unsafe node id; the CLI and library callers
    did not, so ``--node-id ../../x`` wrote a chain key outside the ratchet
    directory.
    """
    try:
        segment = require_path_segment(node_id, "node_id")
    except UnsafePathSegmentError as exc:
        raise RatchetError(str(exc)) from exc
    return state_dir / f"{segment}.json"


def _registry_path(state_dir: Path) -> Path:
    return state_dir / "epoch-registry.jsonl"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _next_chain_key(chain_key: bytes) -> bytes:
    return HKDF(
        algorithm=SHA256(), length=32, salt=None, info=_CHAIN_INFO
    ).derive(chain_key)


def _signing_key_for(chain_key: bytes) -> Ed25519PrivateKey:
    seed = HKDF(
        algorithm=SHA256(), length=32, salt=None, info=_SIGNING_INFO
    ).derive(chain_key)
    return Ed25519PrivateKey.from_private_bytes(seed)


def _public_pem(key: Ed25519PrivateKey) -> str:
    return key.public_key().public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo,
    ).decode()


def _write_state(state_dir: Path, state: RatchetState, *, erase_previous: bool = False) -> None:
    """Replace the node's state file: 0600, durable, and (on rotation) erase the old key.

    The new state is written and renamed into place first; only then are the
    previous file's bytes overwritten, through a descriptor opened on the old
    inode before the rename. A crash at any point leaves a loadable state (the
    old or the new one), and the previous chain key does not survive in the
    replaced file (best effort, as before: a filesystem may keep old blocks).
    """
    from novafabric.capsule._manifest_write import check_export_directory  # noqa: PLC0415

    check_export_directory(state_dir)
    state_dir.mkdir(parents=True, exist_ok=True)
    path = _state_path(state_dir, state.node_id)
    old_fd: int | None = None
    if erase_previous:
        try:
            old_fd = os.open(path, os.O_RDWR | getattr(os, "O_NOFOLLOW", 0))
        except OSError:
            old_fd = None
    try:
        write_private_file(path, (state.model_dump_json(indent=2) + "\n").encode("utf-8"))
        if old_fd is not None:
            size = os.fstat(old_fd).st_size
            os.pwrite(old_fd, secrets.token_bytes(max(size, 64)), 0)
            os.fsync(old_fd)
    finally:
        if old_fd is not None:
            os.close(old_fd)


def _append_registry(state_dir: Path, record: EpochRecord) -> None:
    state_dir.mkdir(parents=True, exist_ok=True)
    with open(_registry_path(state_dir), "a") as fh:
        fh.write(record.model_dump_json() + "\n")


def load_state(node_id: str, state_dir: Path | None = None) -> RatchetState:
    """Load the node's current ratchet state or raise :class:`RatchetError`."""
    directory = state_dir if state_dir is not None else ratchet_dir()
    path = _state_path(directory, node_id)
    if not path.exists():
        raise RatchetError(
            f"no ratchet state for node {node_id!r}; run `nova seal ratchet init`"
        )
    try:
        state = RatchetState.model_validate_json(path.read_text())
        # A chain key that is not 32 hex-encoded bytes would only fail later,
        # as a bare ValueError traceback from rotate() or RatchetSigner.
        if len(bytes.fromhex(state.chain_key_hex)) != 32:
            raise ValueError("chain key is not 32 bytes")
    except (OSError, ValueError) as exc:
        # The file name only: this message reaches `nova serve` callers.
        raise RatchetError(
            f"corrupt ratchet state for node {node_id!r} ({path.name})"
        ) from without_document(exc)
    return state


def init_ratchet(
    node_id: str, state_dir: Path | None = None, seed: bytes | None = None
) -> RatchetState:
    """Provision epoch-0 state for *node_id*; idempotence is refused."""
    directory = state_dir if state_dir is not None else ratchet_dir()
    if _state_path(directory, node_id).exists():
        raise RatchetError(f"ratchet state already exists for node {node_id!r}")
    # A lost state file must not restart the chain: a second epoch-0 key for the
    # same node makes the registry name two keys for one (node, epoch), and the
    # registry's latest epoch would then refuse every new seal as a rollback.
    if EpochRegistry(directory).records(node_id):
        raise RatchetError(
            f"the epoch registry already has keys for node {node_id!r} but its "
            "state file is missing; restore the state from backup or use a new node id"
        )
    chain_key = seed if seed is not None else secrets.token_bytes(32)
    state = RatchetState(
        node_id=node_id,
        epoch=0,
        chain_key_hex=chain_key.hex(),
        rotated_at=_now(),
    )
    _write_state(directory, state)
    _append_registry(
        directory,
        EpochRecord(
            node_id=node_id,
            epoch=0,
            public_key_pem=_public_pem(_signing_key_for(chain_key)),
            rotated_at=state.rotated_at,
        ),
    )
    return state


def _record_rotation(
    directory: Path, old: RatchetState, new: EpochRecord, *, actor: str, audit_log: Path | None
) -> None:
    """Append the ``seal.ratchet.rotate`` entry; it never holds key material."""
    from novafabric.audit import (  # noqa: PLC0415 - signing alone never needs it
        AuditEventType,
        AuditLog,
        resolve_audit_log_path,
    )

    try:
        AuditLog(audit_log or resolve_audit_log_path()).append(
            event_type=AuditEventType.SEAL_RATCHET_ROTATE,
            actor=actor,
            resource_id=new.node_id,
            details={
                "ratchet_dir": str(directory),
                "replaced_epoch": old.epoch,
                "epoch": new.epoch,
                "public_key_sha256": hashlib.sha256(new.public_key_pem.encode()).hexdigest(),
            },
        )
    except Exception as exc:
        # No path: this message reaches `nova serve` callers.
        raise RatchetError(
            f"node {new.node_id!r} was not rotated: the audit log did not take the entry "
            f"({type(exc).__name__})"
        ) from exc


def rotate(
    node_id: str,
    state_dir: Path | None = None,
    *,
    actor: str = "python-api",
    audit_log: Path | None = None,
) -> RatchetState:
    """Advance to the next epoch; best-effort erase the previous chain key.

    One ``seal.ratchet.rotate`` entry goes to the audit log first (*audit_log*, or the
    configured one), so no key is erased without a record. When the rotation then fails,
    the entry stands and the next try derives the same key for the same epoch.

    Raises:
        RatchetError: there is no usable state, or the audit log cannot take the entry.
            Nothing was changed.
    """
    directory = state_dir if state_dir is not None else ratchet_dir()
    state = load_state(node_id, directory)
    next_key = _next_chain_key(bytes.fromhex(state.chain_key_hex))
    new_state = RatchetState(
        node_id=node_id,
        epoch=state.epoch + 1,
        chain_key_hex=next_key.hex(),
        rotated_at=_now(),
    )
    record = EpochRecord(
        node_id=node_id,
        epoch=new_state.epoch,
        public_key_pem=_public_pem(_signing_key_for(next_key)),
        rotated_at=new_state.rotated_at,
    )
    _record_rotation(directory, state, record, actor=actor, audit_log=audit_log)
    _write_state(directory, new_state, erase_previous=True)
    _append_registry(directory, record)
    return new_state


class RatchetSigner:
    """Epoch-bound signer satisfying the ``dsse_sign`` signer protocol.

    ``keyid`` carries node and epoch (``ratchet:<node>:<epoch>``) so seal
    metadata records which epoch key signed.
    """

    def __init__(self, node_id: str, state_dir: Path | None = None) -> None:
        state = load_state(node_id, state_dir)
        self._key = _signing_key_for(bytes.fromhex(state.chain_key_hex))
        self.node_id = node_id
        self.epoch = state.epoch
        self.keyid = f"ratchet:{node_id}:{state.epoch}"

    def sign(self, data: bytes) -> bytes:
        return self._key.sign(data)

    @property
    def public_pem(self) -> bytes:
        return _public_pem(self._key).encode()


class EpochRegistry:
    """Read surface over the append-only epoch-pubkey registry."""

    def __init__(self, state_dir: Path | None = None) -> None:
        self._path = _registry_path(
            state_dir if state_dir is not None else ratchet_dir()
        )

    def records(self, node_id: str | None = None) -> list[EpochRecord]:
        """Registry rows, optionally for one node.

        Raises:
            RatchetError: the registry cannot be read or a line is not a valid
                record. A damaged registry is never read as "fewer epochs": that
                would weaken :meth:`check_monotonic`.
        """
        if not self._path.exists():
            return []
        try:
            text = self._path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise RatchetError(
                f"epoch registry unreadable ({self._path.name}): {type(exc).__name__}"
            ) from without_document(exc)
        records: list[EpochRecord] = []
        for lineno, line in enumerate(split_lines(text), start=1):
            line = line.strip()
            if not line:
                continue
            try:
                record = EpochRecord.model_validate_json(line)
            except ValueError as exc:
                raise RatchetError(
                    f"corrupt epoch registry ({self._path.name}, line {lineno})"
                ) from exc
            if node_id is None or record.node_id == node_id:
                records.append(record)
        return records

    def public_key(self, node_id: str, epoch: int) -> Ed25519PublicKey:
        """The registered public key of *node_id* at *epoch*.

        Raises:
            RatchetError: no entry, more than one entry (the registry names two
                keys for one epoch, so neither is the key), or an entry that is
                not an Ed25519 PEM public key.
        """
        matches = [r for r in self.records(node_id) if r.epoch == epoch]
        if not matches:
            raise RatchetError(f"no registry entry for {node_id!r} epoch {epoch}")
        if len({r.public_key_pem for r in matches}) > 1:
            raise RatchetError(
                f"epoch registry names {len(matches)} different keys for "
                f"{node_id!r} epoch {epoch}"
            )
        try:
            key = serialization.load_pem_public_key(matches[0].public_key_pem.encode())
        except (ValueError, UnsupportedAlgorithm) as exc:
            raise RatchetError(
                f"registry entry for {node_id!r} epoch {epoch} is not a PEM public key"
            ) from exc
        if not isinstance(key, Ed25519PublicKey):
            raise RatchetError("registry entry is not an Ed25519 key")
        return key

    def latest_epoch(self, node_id: str) -> int | None:
        epochs = [r.epoch for r in self.records(node_id)]
        return max(epochs) if epochs else None

    def check_monotonic(self, node_id: str, seen_epoch: int) -> None:
        """Reject a seal claiming an epoch older than the registry's latest.

        Raises :class:`EpochMonotonicityError` — old-epoch keys are erased
        after rotation, so a fresh signature from one indicates compromise
        or rollback.
        """
        latest = self.latest_epoch(node_id)
        if latest is not None and seen_epoch < latest:
            raise EpochMonotonicityError(
                f"seal epoch {seen_epoch} for node {node_id!r} is older than "
                f"registry latest {latest} (possible rollback)"
            )

    def verify(
        self, node_id: str, epoch: int, data: bytes, signature: bytes
    ) -> bool:
        """Verify a signature against the registered epoch public key."""
        from cryptography.exceptions import InvalidSignature

        try:
            self.public_key(node_id, epoch).verify(signature, data)
            return True
        except (InvalidSignature, RatchetError):
            return False
