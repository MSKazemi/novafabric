"""Per-installation content-digest key and the keyed digest built on it.

A *content digest* lets two records be compared for "same content?" without
storing the content. A plain SHA-256 of a short text can be guessed by hashing
candidates, so the digest is keyed: HMAC-SHA-256 under a secret that never
leaves the installation.

OTLP trace ingest writes these digests (:mod:`novafabric.otel.content_gate`), and
MCP capture writes one for an input response a person typed
(:mod:`novafabric.mcp.exchanges`). The rest of native capture is planned to share the
same key and format.

The digest
----------
:func:`keyed_digest` returns 64 **uppercase** hexadecimal characters, with no
prefix; the algorithm (``hmac-sha256``) and the key id are recorded beside it by
the caller. Uppercase on purpose: a bare run of 64 lowercase hex characters is
read as a credential by the ADR-0009 pattern pack (``together-api-key`` in
:mod:`novafabric.capture.secrets`), and the finalize scan would replace every
digest written into a capsule with ``[REDACTED:together-api-key]``.

The key
-------
* One key per installation: 32 random bytes from :mod:`secrets` at
  ``$NOVAFABRIC_HOME/content-digest.key`` (:data:`KEY_FILE_NAME`), mode
  ``0600``, in a directory created ``0700`` when absent. It is a separate key on
  purpose: it is not ``NOVA_PII_PEPPER``, which has another job and whose
  rotation must not change content digests.
* Digests are therefore **per installation**: the same content gives different
  digests on two installations, and digests from different installations cannot
  be compared.
* The key is never placed inside a capsule directory, an Evidence Bundle
  directory or a replay directory, all of which are exported or sealed
  (:class:`DigestKeyLocationError`).
* An existing key file is never replaced. A key that is group- or
  world-accessible, not a regular file, a symbolic link, or not exactly 32 bytes
  is refused (fail closed); regenerating it would silently change every digest.

Creating the key once, even under a race
----------------------------------------
Two server workers (processes or threads) may use the key for the first time at
the same moment. Each one:

1. writes 32 fresh bytes to its own ``O_CREAT | O_EXCL | O_NOFOLLOW`` temporary
   file beside the key, mode ``0600`` set on the descriptor before the first
   byte, and ``fsync``\\ s it;
2. publishes it with ``link(2)`` (:func:`os.link`), which fails with ``EEXIST``
   if anything already has the key's name, and removes its temporary name.

``link(2)`` is the exclusive publish primitive because it is POSIX and behaves
the same on Linux and macOS: Python has no portable "rename, but do not
replace" (``renameat2(RENAME_NOREPLACE)`` is Linux-only and
``renamex_np(RENAME_EXCL)`` macOS-only), and :func:`os.replace` would let the
last writer win. Exactly one worker's link succeeds. Every other worker gets
``EEXIST`` and reads the winner's file, which was complete before its name
appeared, so no reader ever sees a partial key. This is
:func:`novafabric._safe_path.write_private_file` with ``exclusive=True``.

A filesystem without hard links (some network and FUSE mounts) makes
``link(2)`` fail with ``EPERM``/``ENOTSUP``. Only then is the key created in
place with ``O_CREAT | O_EXCL`` (still exclusive), and a reader that finds a
short file retries briefly while the creator finishes writing. A creator that
dies mid-write leaves a short file, which is refused, never overwritten. A
process waits for a given short key once: later reads check it without sleeping,
so a broken key does not delay every captured call.

No import-time IO. The only module state is the cache behind
:func:`cached_digest_key` and the set of key paths already waited for;
:func:`clear_digest_key_cache` empties both.
"""

from __future__ import annotations

import errno
import functools
import hashlib
import hmac
import os
import secrets
import stat
import time
from pathlib import Path
from typing import Final

from novafabric._paths import default_capsule_dir, default_replays_dir, evidence_dir, nova_home
from novafabric._safe_path import fsync_dir, write_private_file

__all__ = [
    "DIGEST_ALG",
    "KEY_BYTES",
    "KEY_FILE_NAME",
    "ContentDigestError",
    "DigestInputError",
    "DigestKeyInsecureError",
    "DigestKeyLocationError",
    "DigestKeyMalformedError",
    "DigestKeyMissingError",
    "DigestKeyUnavailableError",
    "cached_digest_key",
    "clear_digest_key_cache",
    "digest_key_id",
    "digest_key_path",
    "keyed_digest",
    "load_digest_key",
    "load_or_create_digest_key",
]

#: File name of the per-installation key, directly under ``$NOVAFABRIC_HOME``.
KEY_FILE_NAME: Final[str] = "content-digest.key"

#: Length of the key in bytes (HMAC-SHA-256 block-safe, 256 bits of entropy).
KEY_BYTES: Final[int] = 32

#: Name of the algorithm :func:`keyed_digest` computes, recorded beside each digest.
DIGEST_ALG: Final[str] = "hmac-sha256"

#: Domain-separation tag hashed before the caller's domain; it versions the format.
_DOMAIN_TAG: Final[bytes] = b"novafabric.content-digest.v1\x00"

#: The file a capsule directory always holds; a key is never written below one.
_CAPSULE_MARKER: Final[str] = "capsule.yaml"

#: Reads of a short key file (a creator on a filesystem without hard links that is
#: still writing) before it is refused. Module constants so tests can shorten them.
_SHORT_READ_ATTEMPTS: Final[int] = 40
_SHORT_READ_DELAY_S: Final[float] = 0.025

_NOFOLLOW: Final[int] = getattr(os, "O_NOFOLLOW", 0)
_CLOEXEC: Final[int] = getattr(os, "O_CLOEXEC", 0)
_NONBLOCK: Final[int] = getattr(os, "O_NONBLOCK", 0)

#: ``link(2)`` errors meaning "this filesystem has no hard links", not "a key exists".
_NO_HARD_LINKS: Final[frozenset[int]] = frozenset(
    {errno.EPERM, errno.ENOTSUP, errno.EOPNOTSUPP, errno.EXDEV, errno.EMLINK}
)


class ContentDigestError(Exception):
    """Base class of every content-digest error."""


class DigestKeyUnavailableError(ContentDigestError):
    """The key cannot be used: unreadable, refused, or impossible to create.

    Callers that must not store content without a digest treat this as
    "retry later" and write nothing.
    """


class DigestKeyLocationError(DigestKeyUnavailableError):
    """The key path is inside a capsule, Evidence Bundle or replay directory."""


class DigestKeyInsecureError(DigestKeyUnavailableError):
    """The key file is group- or world-accessible, a symbolic link, or not a regular file."""


class DigestKeyMalformedError(DigestKeyUnavailableError):
    """The key file does not hold exactly :data:`KEY_BYTES` bytes."""


class DigestKeyMissingError(DigestKeyUnavailableError):
    """No key file exists, and the caller reads the key without creating one."""


class DigestInputError(ContentDigestError, ValueError):
    """:func:`keyed_digest` was given a key of the wrong length or an invalid domain."""


def digest_key_path(config_dir: Path | None = None) -> Path:
    """Where the key lives: ``<config_dir>/content-digest.key``, default ``$NOVAFABRIC_HOME``."""
    directory = Path(config_dir) if config_dir is not None else nova_home()
    return directory / KEY_FILE_NAME


def _is_within(path: str, root: str) -> bool:
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


def _refuse_exported_location(path: Path) -> None:
    """Raise :class:`DigestKeyLocationError` if *path* sits where data is exported or sealed."""
    real = os.path.realpath(path)
    roots = {
        "capsule directory (NOVAFABRIC_CAPSULE_DIR)": default_capsule_dir(),
        "Evidence Bundle directory (NOVAFABRIC_EVIDENCE_DIR)": evidence_dir(),
        "replay directory": default_replays_dir(),
    }
    for label, root in roots.items():
        if _is_within(real, os.path.realpath(root)):
            raise DigestKeyLocationError(
                f"the content-digest key path {path} is inside the {label} {root}; "
                "set NOVAFABRIC_HOME to a directory outside it"
            )
    for ancestor in Path(real).parents:
        if (ancestor / _CAPSULE_MARKER).exists():
            raise DigestKeyLocationError(
                f"the content-digest key path {path} is inside the capsule {ancestor}; "
                "set NOVAFABRIC_HOME to a directory outside it"
            )


def _ensure_private_dir(directory: Path) -> None:
    """Create *directory* mode ``0700`` if absent. An existing directory is left as it is."""
    if directory.is_dir():
        return
    directory.parent.mkdir(parents=True, exist_ok=True)
    try:
        directory.mkdir(mode=0o700)
    except FileExistsError:
        return  # another worker created it first
    os.chmod(directory, 0o700)  # mkdir's mode is filtered by the umask


def _read_once(path: Path) -> bytes:
    """The bytes of the key file at *path*, after the file-type and mode checks."""
    try:
        fd = os.open(path, os.O_RDONLY | _NOFOLLOW | _NONBLOCK | _CLOEXEC)
    except OSError as exc:
        if exc.errno == errno.ELOOP or os.path.islink(path):
            raise DigestKeyInsecureError(
                f"the content-digest key {path} is a symbolic link; it is not followed"
            ) from exc
        raise
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise DigestKeyInsecureError(f"the content-digest key {path} is not a regular file")
        if info.st_mode & 0o077:
            raise DigestKeyInsecureError(
                f"the content-digest key {path} has mode {stat.S_IMODE(info.st_mode):04o}; "
                "it must be readable by its owner only (0600)"
            )
        chunks: list[bytes] = []
        remaining = KEY_BYTES + 1  # one extra byte detects an over-long file
        while remaining > 0:
            chunk = os.read(fd, remaining)
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)
    finally:
        os.close(fd)


#: Key files found still short after the full wait. Nobody is writing them any more.
_waited_for: set[Path] = set()


def _read_key(path: Path) -> bytes:
    """Read and validate an existing key; a short file is re-read briefly before it is refused,
    once per process.

    Raises :class:`FileNotFoundError` when there is no key yet.
    """
    data = _read_once(path)
    attempts = 1
    limit = 1 if path in _waited_for else _SHORT_READ_ATTEMPTS
    while len(data) < KEY_BYTES and attempts < limit:
        time.sleep(_SHORT_READ_DELAY_S)
        data = _read_once(path)
        attempts += 1
    if len(data) != KEY_BYTES:
        if len(data) < KEY_BYTES:
            _waited_for.add(path)
        size = str(len(data)) if len(data) < KEY_BYTES else f"more than {KEY_BYTES}"
        raise DigestKeyMalformedError(
            f"the content-digest key {path} holds {size} "
            f"bytes, not {KEY_BYTES}; it is not replaced automatically, because a new key "
            "changes every content digest. Restore it from a backup, or remove it to "
            "start a new key"
        )
    _waited_for.discard(path)
    return data


def _create_in_place(path: Path, key: bytes) -> None:
    """Create the key at *path* with ``O_CREAT | O_EXCL`` (filesystems without hard links)."""
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW | _CLOEXEC
    fd = os.open(path, flags, 0o600)
    try:
        os.fchmod(fd, 0o600)  # the open() mode is filtered by the umask
        view = memoryview(key)
        while view:
            written = os.write(fd, view)
            view = view[written:]
        os.fsync(fd)
    finally:
        os.close(fd)
    fsync_dir(path.parent)


def _publish(path: Path, key: bytes) -> None:
    """Publish *key* at *path* exclusively; :class:`FileExistsError` if any entry is there."""
    try:
        write_private_file(path, key, exclusive=True)
    except OSError as exc:  # FileExistsError (EEXIST) is re-raised for the caller
        if exc.errno not in _NO_HARD_LINKS:
            raise
        _create_in_place(path, key)


def load_or_create_digest_key(config_dir: Path | None = None) -> bytes:
    """The installation's content-digest key, created on first use.

    *config_dir* defaults to ``$NOVAFABRIC_HOME`` (:func:`novafabric._paths.nova_home`).
    Concurrent first calls, in any mix of processes and threads, all return the
    same key; exactly one of them creates the file.

    Raises:
        DigestKeyLocationError: the key path is inside a capsule, Evidence Bundle
            or replay directory.
        DigestKeyInsecureError: the key file is group/world-accessible, a link,
            or not a regular file.
        DigestKeyMalformedError: the key file is not exactly 32 bytes.
        DigestKeyUnavailableError: any other failure to read or create the key.
    """
    path = digest_key_path(config_dir)
    _refuse_exported_location(path)
    try:
        try:
            return _read_key(path)
        except FileNotFoundError:
            pass
        _ensure_private_dir(path.parent)
        key = secrets.token_bytes(KEY_BYTES)
        try:
            _publish(path, key)
        except FileExistsError:
            return _read_key(path)  # another worker won the race: use its key
        return key
    except DigestKeyUnavailableError:
        raise
    except OSError as exc:
        raise DigestKeyUnavailableError(
            f"the content-digest key {path} cannot be read or created: {exc.strerror or exc}"
        ) from exc


def load_digest_key(config_dir: Path | None = None) -> bytes:
    """The installation's content-digest key, read only: it is never created here.

    For a caller whose key must have been provisioned beforehand, for example by
    :func:`load_or_create_digest_key`. It applies the same location, file-type,
    mode and length checks, and never replaces or repairs a key.

    Raises:
        DigestKeyMissingError: there is no key file.
        DigestKeyLocationError: the key path is inside a capsule, Evidence Bundle
            or replay directory.
        DigestKeyInsecureError: the key file is group/world-accessible, a link,
            or not a regular file.
        DigestKeyMalformedError: the key file is not exactly 32 bytes.
        DigestKeyUnavailableError: any other failure to read the key.
    """
    path = digest_key_path(config_dir)
    _refuse_exported_location(path)
    try:
        return _read_key(path)
    except FileNotFoundError as exc:
        raise DigestKeyMissingError(f"there is no content-digest key at {path}") from exc
    except DigestKeyUnavailableError:
        raise
    except OSError as exc:
        raise DigestKeyUnavailableError(
            f"the content-digest key {path} cannot be read: {exc.strerror or exc}"
        ) from exc


@functools.lru_cache(maxsize=8)
def _cached_key_at(directory: str) -> bytes:
    return load_or_create_digest_key(Path(directory))


def cached_digest_key(config_dir: Path | None = None) -> bytes:
    """:func:`load_or_create_digest_key`, read from disk once per directory per process.

    Errors are not cached. A key file replaced on disk is not noticed until
    :func:`clear_digest_key_cache` or a restart.
    """
    directory = Path(config_dir) if config_dir is not None else nova_home()
    return _cached_key_at(os.path.realpath(directory))


def clear_digest_key_cache() -> None:
    """Forget every key :func:`cached_digest_key` has loaded, and every short key already
    waited for (for tests)."""
    _cached_key_at.cache_clear()
    _waited_for.clear()


def digest_key_id(key: bytes) -> str:
    """A public identifier of *key*: the first 16 hex characters of SHA-256(key)."""
    _check_key(key)
    return hashlib.sha256(key).hexdigest()[:16]


def _check_key(key: bytes) -> None:
    if not isinstance(key, bytes) or len(key) != KEY_BYTES:
        raise DigestInputError(f"a content-digest key is exactly {KEY_BYTES} bytes")


def _check_domain(domain: str) -> bytes:
    if not isinstance(domain, str) or not domain:
        raise DigestInputError("a content-digest domain is a non-empty string")
    if not domain.isascii() or any(ord(ch) < 0x21 or ord(ch) == 0x7F for ch in domain):
        raise DigestInputError(
            f"a content-digest domain is printable ASCII without spaces: {domain!r}"
        )
    return domain.encode("ascii")


def keyed_digest(key: bytes, content: bytes | str, *, domain: str) -> str:
    """64 uppercase hex characters: HMAC-SHA-256 of *content* under *key*, separated by *domain*.

    *domain* names what is digested (for example ``"otlp.gen_ai.input.messages"``),
    so equal bytes in two different fields give different digests. The MAC
    input is ``b"novafabric.content-digest.v1\\0" + domain + b"\\0" + content``;
    a domain cannot contain NUL, so the split is unambiguous.

    A ``str`` is digested as its UTF-8 bytes, without normalisation. A lone
    surrogate (possible in decoded JSON) is encoded with ``surrogatepass``
    rather than raising, so every string has a digest.

    Raises:
        DigestInputError: *key* is not 32 bytes, or *domain* is empty or not
            printable ASCII.
    """
    _check_key(key)
    tag = _check_domain(domain)
    if isinstance(content, str):
        data = content.encode("utf-8", "surrogatepass")
    elif isinstance(content, (bytes, bytearray, memoryview)):
        data = bytes(content)
    else:
        raise DigestInputError(f"content to digest is bytes or str, not {type(content).__name__}")
    mac = hmac.new(key, _DOMAIN_TAG + tag + b"\x00" + data, hashlib.sha256)
    return mac.hexdigest().upper()
