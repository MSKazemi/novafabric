"""Seal-aware, symlink-refusing, atomic rewrite of a capsule's ``capsule.yaml``.

Several annotation commands (``nova consent record``, ``nova insurance … --write``,
``nova science receipt build --write``) merge a facet into an existing capsule's
manifest. Doing that naively has three failure modes this module closes:

1. **Seal breakage.** A NovaSeal seal (``<capsule>/.seal/``, see
   ``nova verify``) signs a payload that ``nova verify`` compares to the on-disk
   ``capsule.yaml``. Rewriting the manifest of a sealed capsule makes an honest
   annotation indistinguishable from tampering (binding check fails, CRITICAL),
   and nothing in these commands can re-seal it. A sealed capsule is therefore
   refused unless the caller passes ``force_unseal=True`` (the CLI flag
   :data:`FORCE_UNSEAL_FLAG`), in which case the write proceeds and the caller
   must warn loudly that the seal no longer verifies.
2. **Symlink redirection.** ``Path.write_text`` follows a symlinked
   ``capsule.yaml`` and overwrites the link target (e.g. a signing profile). A
   symlinked manifest or a symlinked capsule directory is refused.
3. **Torn writes.** The new manifest is written to a temp file in the same
   directory, fsynced, ``os.replace``-d over the old one, and the directory is
   fsynced; a crash leaves either the old or the new manifest, never a
   truncated one. The original file mode is preserved.

Unsealed, regular capsules behave exactly as before: the manifest is replaced.
"""

from __future__ import annotations

import logging
import os
import stat
import tempfile
from contextvars import ContextVar
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

from novafabric.capsule._atomic import atomic_replace

_log = logging.getLogger(__name__)

MANIFEST_NAME = "capsule.yaml"
#: Seal directory ``nova verify`` and the capture orchestrator use.
SEAL_DIR_NAME = ".seal"
#: ``.seal/`` renamed by a deliberate unseal (``capsule/_unseal.py``).
UNSEALED_SEAL_PREFIX = ".seal.unsealed-"
#: The CLI flag every manifest-rewriting command exposes to override the seal refusal.
FORCE_UNSEAL_FLAG = "--force-unseal"
#: Help text shared by every command that exposes :data:`FORCE_UNSEAL_FLAG`.
FORCE_UNSEAL_HELP = (
    "Rewrite capsule.yaml even though the capsule is NovaSeal-sealed. The existing "
    "seal will no longer verify (nova verify reports a binding failure) and must be "
    "re-issued."
)
#: Warning a caller prints after a forced write over a sealed capsule.
UNSEAL_WARNING = (
    "WARNING: capsule.yaml of a SEALED capsule was rewritten ({flag}). The existing "
    "NovaSeal seal in .seal/ no longer matches and `nova verify` will now fail; "
    "re-issue the seal."
).format(flag=FORCE_UNSEAL_FLAG)
_DEFAULT_MODE = 0o644
#: What an HTTP response says when the server refuses; it names no server path.
SEALED_DIRECTORY_REFUSAL = (
    "a directory the server writes to is inside a sealed capsule; nothing was written"
)


class ManifestWriteError(Exception):
    """``capsule.yaml`` could not be rewritten safely; nothing on disk changed."""


class SealedCapsuleError(ManifestWriteError):
    """The capsule is sealed and the caller did not pass ``force_unseal``."""


class UnsafeManifestPathError(ManifestWriteError):
    """The manifest or its capsule directory is a symlink or not a regular path."""


@dataclass(frozen=True)
class ManifestWriteResult:
    """Outcome of :func:`write_capsule_manifest`.

    Attributes:
        path: The manifest that was replaced.
        was_sealed: True when a seal was present and ``force_unseal`` overrode it;
            the caller must then print :data:`UNSEAL_WARNING`.
    """

    path: Path
    was_sealed: bool


def is_sealed(capsule_dir: Path) -> bool:
    """True when ``capsule_dir`` carries a NovaSeal seal (``.seal/`` present).

    Mirrors ``nova verify``'s detection. ``lexists`` is used so a dangling or
    symlinked ``.seal`` still counts as sealed — fail closed.
    """
    return os.path.lexists(capsule_dir / SEAL_DIR_NAME)


def seal_protects(capsule_dir: Path, rel: str) -> bool:
    """True when writing capsule file *rel* would change what the seal covers.

    The one refusal condition for writers that may add to a capsule after
    sealing. An unsealed capsule protects nothing. A sealed one protects its
    manifest and every file its signed payload lists in ``evidence_digests``; a
    file it does not list is reported as not covered and left out of exports.
    A seal with no such list (made before per-file digests), or one that cannot
    be read, protects everything: fail closed. The signature is not checked
    here; ``nova verify`` does that.
    """
    if not is_sealed(capsule_dir):
        return False
    from novafabric._capsule_fs import read_capsule_file  # noqa: PLC0415
    from novafabric._capsule_manifest import (  # noqa: PLC0415
        MANIFEST_NAMES,
        SEALED_ENVELOPE,
        signed_payload,
    )

    if rel in MANIFEST_NAMES:
        return True
    try:
        envelope = read_capsule_file(
            capsule_dir, SEALED_ENVELOPE, operation="seal check", max_bytes=64 * 1024 * 1024
        )
        digests = signed_payload(envelope).get("evidence_digests")
    except Exception:  # noqa: BLE001 - whatever is wrong with the seal, refuse
        return True
    return not isinstance(digests, dict) or rel in digests


def refuse_covered_write(path: Path) -> None:
    """For a library writer: never change a file a seal covers.

    Raises:
        SealedCapsuleError: writing *path* would break a capsule's seal.
    """
    capsule_dir = sealed_capsule_protecting(path)
    if capsule_dir is not None:
        raise SealedCapsuleError(
            f"capsule {capsule_dir} is sealed and the seal covers {path.name}; "
            "writing it would break the seal. Nothing was written."
        )


#: True while a command has already told the user that its output is not covered.
uncovered_reported: ContextVar[bool] = ContextVar("novafabric_uncovered_reported", default=False)


def check_export_target(path: str | os.PathLike[str]) -> None:
    """For a library exporter, before it writes the file the caller named.

    A file a seal covers is never written. Any other path in a sealed capsule is
    the caller's choice and is written, with one logged warning.

    Raises:
        SealedCapsuleError: writing *path* would break a capsule's seal.
    """
    real = Path(os.path.realpath(path))
    refuse_covered_write(Path(path))
    refuse_covered_write(real)  # a plain write follows a link at the name
    say_uncovered(real)


@lru_cache(maxsize=256)  # one line for each file, however often it is written
def _log_uncovered(path: str, capsule_dir: str) -> None:
    _log.warning(
        "%s is in the sealed capsule %s; the seal does not cover it, so "
        "`nova verify --strict` fails.",
        path,
        capsule_dir,
    )


@lru_cache(maxsize=256)  # one line for each refusal, however often it is met
def say_skipped(reason: str) -> None:
    """Log that a writer nobody asked for, on a hook path, wrote nothing."""
    _log.warning("not written: %s", reason)


def say_uncovered(path: str | os.PathLike[str]) -> None:
    """Log that writing *path* adds to a sealed capsule what its seal does not cover.

    For a writer that has already refused a covered file. Nothing is said for a
    path outside every sealed capsule, or under a command that has said it.
    """
    capsule_dir = sealed_capsule_containing(Path(path))
    if capsule_dir is not None and not uncovered_reported.get():
        _log_uncovered(os.fspath(path), str(capsule_dir))


def check_export_directory(path: str | os.PathLike[str]) -> None:
    """For a library writer that names its own files in the caller's directory.

    Raises:
        SealedCapsuleError: the directory is in a sealed capsule, where one of
            those names can be a file the seal covers.
    """
    capsule_dir = sealed_capsule_containing(Path(path))
    if capsule_dir is not None:
        raise SealedCapsuleError(
            f"{path} is in the sealed capsule {capsule_dir}, where the files written "
            "there can replace sealed ones. Nothing was written."
        )


def sealed_capsule_containing(path: Path) -> Path | None:
    """The sealed capsule that *path* is or lies in, or None.

    *path* need not exist. Links and ``..`` are resolved first.
    """
    target = Path(os.path.realpath(path))
    for candidate in (target, *target.parents):
        if is_sealed(candidate):
            return candidate
    return None


def capsule_containing(path: Path) -> Path | None:
    """The capsule, sealed or not, that *path* is or lies in, or None.

    A directory is a capsule when it holds ``capsule.yaml`` or ``.seal/``. *path* need
    not exist. Links and ``..`` are resolved first.
    """
    target = Path(os.path.realpath(path))
    for candidate in (target, *target.parents):
        if is_sealed(candidate) or os.path.lexists(candidate / MANIFEST_NAME):
            return candidate
    return None


def sealed_capsule_protecting(path: Path) -> Path | None:
    """The sealed capsule that writing *path* would change, or None.

    For a path the caller named, which may lead anywhere. Every directory above
    the file is considered, not only its parent. Links and ``..`` in the
    directory part are resolved first, as the write would follow them; the file
    name is not, because writers never write through a link there. Within a
    sealed capsule the rule is :func:`seal_protects`, and ``.seal/`` itself is
    never written.
    """
    target = Path(os.path.realpath(path.parent)) / path.name
    for capsule_dir in target.parents:
        if not is_sealed(capsule_dir):
            continue
        rel = target.relative_to(capsule_dir)
        if rel.parts[0] == SEAL_DIR_NAME or seal_protects(capsule_dir, rel.as_posix()):
            return capsule_dir
    return None


def _check_paths(capsule_dir: Path, target: Path) -> int:
    """Refuse symlinked/non-regular paths; return the mode to give the new file."""
    try:
        dir_st = os.lstat(capsule_dir)
    except OSError as exc:
        raise UnsafeManifestPathError(
            f"cannot stat capsule directory: {type(exc).__name__}"
        ) from exc
    if stat.S_ISLNK(dir_st.st_mode):
        raise UnsafeManifestPathError("capsule directory is a symlink; refusing to write")
    if not stat.S_ISDIR(dir_st.st_mode):
        raise UnsafeManifestPathError("capsule path is not a directory; refusing to write")
    try:
        st = os.lstat(target)
    except FileNotFoundError:
        return _DEFAULT_MODE
    except OSError as exc:
        raise UnsafeManifestPathError(f"cannot stat {MANIFEST_NAME}: {type(exc).__name__}") from exc
    if stat.S_ISLNK(st.st_mode):
        raise UnsafeManifestPathError(f"{MANIFEST_NAME} is a symlink; refusing to replace it")
    if not stat.S_ISREG(st.st_mode):
        raise UnsafeManifestPathError(f"{MANIFEST_NAME} is not a regular file; refusing")
    return stat.S_IMODE(st.st_mode)


def check_manifest_writable(capsule_dir: Path, *, force_unseal: bool = False) -> bool:
    """Raise what :func:`write_capsule_manifest` would refuse; return whether it is sealed.

    For a caller that has more to check, or a record to start, before the write.
    """
    _check_paths(capsule_dir, capsule_dir / MANIFEST_NAME)
    sealed = is_sealed(capsule_dir)
    if sealed and not force_unseal:
        raise SealedCapsuleError(
            "capsule is NovaSeal-sealed (.seal/ present); rewriting capsule.yaml would "
            "invalidate the seal and make `nova verify` report tampering. Refusing. "
            f"Pass {FORCE_UNSEAL_FLAG} to write anyway and re-issue the seal afterwards."
        )
    return sealed


def write_capsule_manifest(
    capsule_dir: Path, text: str, *, force_unseal: bool = False
) -> ManifestWriteResult:
    """Atomically replace ``<capsule_dir>/capsule.yaml`` with ``text``.

    Args:
        capsule_dir: The capsule directory (must not be a symlink).
        text: The full new manifest content (already serialised YAML).
        force_unseal: Write even when the capsule is sealed. The caller must
            then surface :data:`UNSEAL_WARNING`.

    Returns:
        A :class:`ManifestWriteResult`.

    Raises:
        SealedCapsuleError: The capsule is sealed and ``force_unseal`` is False.
        UnsafeManifestPathError: The manifest or capsule directory is a symlink
            or otherwise not a regular path.
        ManifestWriteError: The write itself failed; the original is intact.
    """
    target = capsule_dir / MANIFEST_NAME
    sealed = check_manifest_writable(capsule_dir, force_unseal=force_unseal)
    mode = _check_paths(capsule_dir, target)
    fd, tmp_name = tempfile.mkstemp(prefix=".capsule.yaml.", dir=capsule_dir)
    tmp = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(text)
            handle.flush()
            os.fchmod(handle.fileno(), mode)
            os.fsync(handle.fileno())
        # Re-check right before the swap to narrow the lstat→replace window.
        _check_paths(capsule_dir, target)
        atomic_replace(tmp, target)
    except ManifestWriteError:
        tmp.unlink(missing_ok=True)
        raise
    except OSError as exc:
        tmp.unlink(missing_ok=True)
        raise ManifestWriteError(f"cannot write {MANIFEST_NAME}: {type(exc).__name__}") from exc
    return ManifestWriteResult(path=target, was_sealed=sealed)
