"""Per-tenant KEK registry (ADR-0243 slice 1).

One level added to the ADR-0185 hierarchy: a tenant's objects wrap their DEKs
under that tenant's KEK instead of the shared one. Tenants **without** a
configured key resolve to the default backend — existing flat-mode
deployments observe zero change (ADR-0243 D1), and old envelopes (no
``tenant_key_id``) stay readable forever.

Slice 1 carries the local-file profile: ``<kek_dir>/<tenant>.kek`` (32 raw
bytes or 64 hex chars, same format as ``NOVA_OBJECT_STORE_KEK_PATH``).
Cloud BYOK (a tenant KEK in the customer's KMS account) reuses the same
registry surface in a later slice.

Revocation is :func:`revoke_tenant_kek`: it first records the tenant in the
tombstone file ``<kek_dir>/revoked-tenants.txt`` (one name per line), then
deletes ``<tenant>.kek``. Reads of the tenant's objects then fail closed with
:class:`DekUnwrapError` naming the tenant, and **every** process refuses new
writes for it with :class:`TenantKeyRevokedError`, whether or not it had ever
loaded the key. Deleting the key file by hand is **not** revocation: a process
that never loaded that key cannot tell the tenant from one that never had a
KEK, and would write its new objects under the default KEK.
"""

from __future__ import annotations

import os
import re
import threading
from collections.abc import Iterator
from contextlib import contextmanager, nullcontext
from pathlib import Path

from novafabric._decode_error import without_document
from novafabric._safe_path import fsync_dir
from novafabric.trust.envelope_encryption import (
    DekUnwrapError,
    EncryptedBlob,
    EnvelopeEncryptionError,
)
from novafabric.trust.novaseal.signing_backend import (
    KeyWrappingBackend,
    LocalSigningBackend,
)

_TENANT_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")


#: Tombstone file, next to the tenant KEKs: one revoked tenant name per line.
REVOKED_TENANTS_FILE = "revoked-tenants.txt"
#: Upper bound on the tombstone file; a larger file is refused as unreadable.
_MAX_REVOKED_FILE_BYTES = 1 << 20


class TenantKeyRevokedError(EnvelopeEncryptionError):
    """A write for a revoked tenant: tombstoned, or its loaded KEK file was removed.

    Wrapping it under the default KEK would put a revoked tenant's data back
    under the shared key; the write is refused with the tenant named instead.
    """


class TenantRevocationListError(EnvelopeEncryptionError):
    """The tombstone file exists but cannot be read; tenant writes are refused.

    An unreadable revocation list is unknown, not empty (ADR-0243, A23).
    """


class TenantKeyHeldError(EnvelopeEncryptionError):
    """A legal hold is active, or cannot be read, so a tenant's key is not deleted.

    Without the key the tenant's stored objects cannot be read any more, which is
    what a hold forbids.
    """

    def __init__(self, tenant: str, hold_ids: list[str], problem: str = "") -> None:
        super().__init__(
            f"tenant {tenant!r} was not revoked: {len(hold_ids)} active legal hold(s) "
            f"({', '.join(hold_ids[:3])}). Its key would be deleted, and what it encrypts "
            "could not be read any more. Release the hold(s), then revoke the tenant."
            + (f" Cannot be read: {problem}." if problem else "")
        )
        self.hold_ids = hold_ids


def revoked_tenants(kek_dir: Path) -> frozenset[str]:
    """Tenant names in ``<kek_dir>/revoked-tenants.txt``; empty when the file is absent.

    Blank lines and ``#`` comments are ignored.

    Raises:
        TenantRevocationListError: the file exists but is not a readable regular
            UTF-8 file of at most 1 MiB.
    """
    path = kek_dir / REVOKED_TENANTS_FILE
    try:
        if path.is_symlink() or (path.exists() and not path.is_file()):
            raise TenantRevocationListError(
                f"{REVOKED_TENANTS_FILE} in the tenant KEK directory is not a regular file"
            )
        with open(path, "rb") as fh:
            data = fh.read(_MAX_REVOKED_FILE_BYTES + 1)
    except FileNotFoundError:
        return frozenset()
    except OSError as exc:
        raise TenantRevocationListError(
            f"{REVOKED_TENANTS_FILE} in the tenant KEK directory is unreadable: "
            f"{type(exc).__name__}"
        ) from exc
    if len(data) > _MAX_REVOKED_FILE_BYTES:
        raise TenantRevocationListError(f"{REVOKED_TENANTS_FILE} is larger than 1 MiB")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise TenantRevocationListError(
            f"{REVOKED_TENANTS_FILE} is not UTF-8"
        ) from without_document(exc)
    names = (line.strip() for line in text.splitlines())
    return frozenset(n for n in names if n and not n.startswith("#"))


def _names_fold_case(kek_dir: Path) -> bool:
    """True when *kek_dir* resolves file names without regard to case.

    That is the default on macOS (APFS) and Windows (NTFS): there ``Acme.kek`` and
    ``acme.kek`` are one key file, so revoking either tenant name deletes the key
    of both and the tombstone must cover both. Probed on the tombstone file itself.
    """
    try:
        return os.path.samestat(
            os.stat(kek_dir / REVOKED_TENANTS_FILE),
            os.stat(kek_dir / REVOKED_TENANTS_FILE.upper()),
        )
    except OSError:
        return False


def is_tenant_revoked(kek_dir: Path, tenant: str) -> bool:
    """True when *tenant* is listed in ``<kek_dir>/revoked-tenants.txt``.

    Compared exactly, and also case-insensitively when the directory's file names
    are (:func:`_names_fold_case`), because the key files then are too.

    Raises:
        TenantRevocationListError: the tombstone file is unreadable.
    """
    revoked = revoked_tenants(kek_dir)
    if tenant in revoked:
        return True
    if revoked and _names_fold_case(kek_dir):
        folded = tenant.lower()  # tenant names are ASCII (_TENANT_NAME)
        return any(name.lower() == folded for name in revoked)
    return False


def _active_holds() -> tuple[list[str], str]:
    """Holds of every registry and binding; a tenant's objects name neither, so each counts.

    With them, what is wrong with a binding that cannot be read.
    """
    from novafabric._paths import default_capsule_dir  # noqa: PLC0415
    from novafabric.retention.binding_holds import (  # noqa: PLC0415 - trust stays importable alone
        all_binding_holds,
    )
    from novafabric.retention.holds import (  # noqa: PLC0415
        CORRUPT_HOLD_PREFIX,
        HoldLocations,
        active_hold_ids,
    )

    locations = HoldLocations(default_capsule_dir())
    ids = active_hold_ids(extra_roots=locations)
    bound = all_binding_holds(extra_roots=locations)
    problem = "; ".join(
        reason for hold, reason in bound.items() if hold.startswith(CORRUPT_HOLD_PREFIX)
    )
    return [*ids, *bound], problem


def _record_revocation(kek_dir: Path, tenant: str, actor: str, *, has_key: bool) -> None:
    from novafabric.audit import (  # noqa: PLC0415
        AuditEventType,
        AuditLog,
        resolve_audit_log_path,
    )

    AuditLog(resolve_audit_log_path()).append(
        event_type=AuditEventType.TENANT_KEY_REVOKE,
        actor=actor,
        resource_id=tenant,
        details={"kek_dir": str(kek_dir), "deletes_key_file": has_key},
    )


def revoke_tenant_kek(kek_dir: Path, tenant: str, *, actor: str = "python-api") -> bool:
    """Revoke *tenant*: tombstone it, then delete ``<kek_dir>/<tenant>.kek``.

    While any legal hold is active, a tenant that has a key file is not revoked:
    the key is what makes its stored objects readable. There is no override.
    The holds are read and the key deleted under the lock that deletes take
    (:func:`~novafabric.retention.holds.deletion_guard`), so a hold placed
    meanwhile waits until the key is gone and is told so.

    One ``tenant_key.revoke`` entry goes to the chained audit log after the tombstone
    and **before** the key is deleted, so a key is never deleted without it. *actor*
    is the name in that entry.

    The tombstone is written and fsynced **before** the key is deleted, so a
    crash in between leaves the tenant refused for writes (and still readable),
    never writable under the default KEK. Idempotent.

    Returns:
        True when a key file was deleted, False when there was none.

    Raises:
        ValueError: *tenant* is not a valid tenant name.
        TenantKeyHeldError: a legal hold is active or cannot be read. Nothing was changed.
        TenantRevocationListError: the existing tombstone file is unreadable.
        OSError: also when the audit log did not take the entry. The key file is still
            there and the tenant may be tombstoned; call it again. When the holds
            cannot be locked (:class:`~novafabric.retention.holds.HoldLockError`),
            nothing was changed.
    """
    if not _TENANT_NAME.match(tenant):
        raise ValueError(f"invalid tenant name {tenant!r}")
    key = kek_dir / f"{tenant}.kek"
    has_key = os.path.lexists(key)
    # Only the deletion of a key has to keep holds out: a tombstone destroys nothing.
    with _no_hold_placed() if has_key else nullcontext():
        if has_key:
            holds, problem = _active_holds()
            if holds:
                raise TenantKeyHeldError(tenant, holds, problem)
        return _tombstone_and_delete(kek_dir, tenant, actor, has_key=has_key)


@contextmanager
def _no_hold_placed() -> Iterator[None]:
    """:func:`~novafabric.retention.holds.deletion_guard` over where the holds are read."""
    from novafabric._paths import default_capsule_dir  # noqa: PLC0415
    from novafabric.retention.holds import (  # noqa: PLC0415 - trust stays importable alone
        HoldLocations,
        deletion_guard,
    )

    store = default_capsule_dir()
    with deletion_guard(HoldLocations(store), store=store):
        yield


def _tombstone_and_delete(kek_dir: Path, tenant: str, actor: str, *, has_key: bool) -> bool:
    """The changes of :func:`revoke_tenant_kek`, in the order it documents."""
    key = kek_dir / f"{tenant}.kek"
    tombstoned = tenant in revoked_tenants(kek_dir)
    if not tombstoned:
        path = kek_dir / REVOKED_TENANTS_FILE
        fd = os.open(path, os.O_RDWR | os.O_APPEND | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0),
                     0o600)
        try:
            # A hand-edited file may lack a final newline: appending straight
            # after it would fuse two names into one and un-revoke both.
            size = os.fstat(fd).st_size
            lead = b"\n" if size and os.pread(fd, 1, size - 1) != b"\n" else b""
            os.write(fd, lead + f"{tenant}\n".encode())
            os.fsync(fd)
        finally:
            os.close(fd)
        fsync_dir(kek_dir)
    if has_key or not tombstoned:
        _record_revocation(kek_dir, tenant, actor, has_key=has_key)
    try:
        key.unlink()
    except FileNotFoundError:
        return False
    fsync_dir(kek_dir)
    return True


def tenant_from_object_key(key: str) -> str | None:
    """Tenant segment of a capsule object key (``capsules/{tenant}/…``).

    The CAS layout (``object_capsule_store/cas.py``) already encodes the
    tenant as the first path segment under ``capsules/``; anything else
    (log objects, foreign keys) resolves to ``None`` → default backend.
    """
    parts = key.split("/")
    if len(parts) >= 3 and parts[0] == "capsules" and _TENANT_NAME.match(parts[1]):
        return parts[1]
    return None


class TenantKeyRegistry:
    """Resolve wrap/unwrap backends per tenant, defaulting to the flat KEK."""

    def __init__(
        self,
        default_backend: KeyWrappingBackend,
        kek_dir: Path | None = None,
    ) -> None:
        self._default = default_backend
        self._kek_dir = kek_dir
        self._cache: dict[str, KeyWrappingBackend] = {}
        self._lock = threading.Lock()

    def _tenant_kek_path(self, tenant: str) -> Path | None:
        if self._kek_dir is None or not _TENANT_NAME.match(tenant):
            return None
        return self._kek_dir / f"{tenant}.kek"

    def _tenant_backend(self, tenant: str) -> KeyWrappingBackend | None:
        """The tenant's backend if a KEK is configured for it, else ``None``.

        Backends are cached per tenant; the existence check is re-done on a
        cache miss only — revocation is enforced at unwrap time (below),
        where it matters.
        """
        path = self._tenant_kek_path(tenant)
        if path is None:
            return None
        with self._lock:
            cached = self._cache.get(tenant)
            if cached is not None:
                return cached
            if not path.is_file():
                return None
            backend = LocalSigningBackend(path, path, kek_path=path)
            self._cache[tenant] = backend
            return backend

    # ------------------------------------------------------------------ #

    def backend_for_write(self, tenant: str | None) -> tuple[KeyWrappingBackend, str | None]:
        """The wrap backend for *tenant* plus the ``tenant_key_id`` to record.

        ``(default, None)`` when the tenant has no configured key — flat-mode
        compatibility by construction.

        The KEK file is checked before every wrap: if a tenant's key was loaded
        (cached) and its file is now gone, the cache entry is dropped and
        :class:`TenantKeyRevokedError` is raised (the wrap used to fail later with
        a bare ``FileNotFoundError`` carrying the KEK path, since the local
        backend reads the KEK file on each wrap). Reading existing data is
        unchanged (see
        :meth:`backend_for_read`).

        A tenant listed in the tombstone file (:func:`revoke_tenant_kek`) is
        refused whether or not this process ever loaded its key. A tenant with
        neither a key nor a tombstone keeps the default backend.

        Raises:
            TenantKeyRevokedError: the tenant is tombstoned, or its KEK was
                removed after this process loaded it.
            TenantRevocationListError: the tombstone file is unreadable.
        """
        if tenant is not None:
            path = self._tenant_kek_path(tenant)
            if self._kek_dir is not None and is_tenant_revoked(self._kek_dir, tenant):
                with self._lock:
                    self._cache.pop(tenant, None)
                raise TenantKeyRevokedError(
                    f"tenant {tenant!r} is revoked ({REVOKED_TENANTS_FILE}); "
                    "refusing to encrypt new data for it (ADR-0243)"
                )
            if path is not None:
                with self._lock:
                    if tenant in self._cache and not path.is_file():
                        self._cache.pop(tenant, None)
                        raise TenantKeyRevokedError(
                            f"tenant KEK for {tenant!r} was removed (revoked or shredded); "
                            "refusing to encrypt new data under it (ADR-0243)"
                        )
            backend = self._tenant_backend(tenant)
            if backend is not None:
                return backend, tenant
        return self._default, None

    def backend_for_read(self, blob: EncryptedBlob) -> KeyWrappingBackend:
        """The unwrap backend for *blob*, failing closed on a revoked tenant key.

        A blob that records a ``tenant_key_id`` whose KEK no longer exists is
        *cryptographically unreadable by design* (ADR-0243 D3): raise
        :class:`DekUnwrapError` naming the tenant rather than falling back to
        the default KEK (which could not unwrap it anyway, but a clear error
        beats an ``InvalidTag`` mystery).
        """
        tenant = blob.tenant_key_id
        if tenant is None:
            return self._default
        path = self._tenant_kek_path(tenant)
        if path is not None and not path.is_file():
            with self._lock:
                self._cache.pop(tenant, None)
            raise DekUnwrapError(
                f"tenant KEK for {tenant!r} is absent (revoked or shredded) — "
                "this object is cryptographically unreadable by design (ADR-0243)"
            )
        backend = self._tenant_backend(tenant)
        if backend is None:
            raise DekUnwrapError(
                f"blob records tenant_key_id={tenant!r} but no tenant KEK directory "
                "is configured — cannot resolve the wrapping key"
            )
        return backend
