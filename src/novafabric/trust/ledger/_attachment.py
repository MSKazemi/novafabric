"""``.ledger/`` as a verified post-seal attachment (``nova verify --strict --ledger-pubkey``).

The seal does not cover ``.ledger/``, and its name or place proves nothing: any
process can write or copy it, and a ledger re-anchored with any key is structurally
consistent. So the directory is recognised only when the caller's key says who signed
it and the signed checkpoint says which seal it sits beside.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

from novafabric._capsule_fs import CapsuleEntryError, read_capsule_file
from novafabric.evidence.signing import verify_with_pem
from novafabric.trust.ledger._chain import LEDGER_DIRNAME, build_chain
from novafabric.trust.ledger._checkpoint import CHECKPOINT_FILENAME
from novafabric.trust.ledger._seal_binding import SEAL_BINDING_KEY, current_seal_id
from novafabric.trust.ledger._verify import _verify_signature, verify_ledger

_OPERATION = "the ledger attachment check"
_MAX_BYTES = 64 * 1024 * 1024


def _files_under(capsule_dir: Path) -> set[str] | None:
    """Capsule-relative files under ``.ledger/``; None if any entry is not a plain one."""

    def _raise(error: OSError) -> None:
        raise error

    root = capsule_dir / LEDGER_DIRNAME
    if not stat.S_ISDIR(root.lstat().st_mode):
        return None
    files: set[str] = set()
    for folder, dirs, names in os.walk(root, onerror=_raise):
        for name in [*dirs, *names]:
            path = Path(folder) / name
            mode = path.lstat().st_mode
            if stat.S_ISREG(mode):
                files.add(path.relative_to(capsule_dir).as_posix())
            elif not stat.S_ISDIR(mode):
                return None
    return files


def _read(capsule_dir: Path, rel: str) -> bytes:
    return read_capsule_file(capsule_dir, rel, operation=_OPERATION, max_bytes=_MAX_BYTES)


def _as_anchored(capsule_dir: Path, stream: str) -> bytes:
    """The bytes ``write_chain`` writes for *stream* as it is now."""
    links = [link.to_dict() for link in build_chain(capsule_dir, stream)]
    return (json.dumps(links, indent=2) + "\n").encode()


def _verified(capsule_dir: Path, public_pem: bytes) -> tuple[str, ...]:
    seal_id = current_seal_id(capsule_dir)
    files = _files_under(capsule_dir)
    if seal_id is None or files is None:
        return ()
    checkpoint_rel = f"{LEDGER_DIRNAME}/{CHECKPOINT_FILENAME}"
    checkpoint = json.loads(_read(capsule_dir, checkpoint_rel))
    # Only this capsule's current seal: ledger verify also accepts a checkpoint with
    # no binding, or one naming a seal that redaction renamed away.
    if checkpoint["extensions"][SEAL_BINDING_KEY] != seal_id:
        return ()

    def _by_key(pae: bytes, signature: bytes) -> bool:
        return verify_with_pem(public_pem, pae, signature)

    # Before anything the checkpoint names is opened: stream names become paths.
    if not _verify_signature(checkpoint, _by_key):
        return ()
    chains = {
        head["chain_file"]: head["stream"]
        for head in checkpoint["streams"]
        if head["chain_file"] == f"{LEDGER_DIRNAME}/{head['stream']}.chain.json"
    }
    if not files <= {checkpoint_rel, *chains}:
        return ()
    if not verify_ledger(capsule_dir, verify_fn=_by_key).ok:
        return ()
    # verify_chain compares link hashes only; a file listed as verified must not
    # hold an edit in any other field.
    if any(_read(capsule_dir, rel) != _as_anchored(capsule_dir, s) for rel, s in chains.items()):
        return ()
    return tuple(sorted(files))


def verified_ledger_files(capsule_dir: Path, public_pem: bytes) -> tuple[str, ...]:
    """The files of a verified ``.ledger/`` attachment, or none.

    Never raises for anything wrong with the directory: a ledger that cannot be
    checked is simply not an attachment. The ``signature``, ``merkle`` and ``anchor``
    blocks of the checkpoint are outside its signature and are not vouched for.
    """
    try:
        return _verified(capsule_dir, public_pem)
    except (OSError, CapsuleEntryError, ValueError, TypeError, KeyError, RecursionError):
        return ()
