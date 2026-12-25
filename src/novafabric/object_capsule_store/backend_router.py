# Copyright 2024 NovaFabric Contributors
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Backend router and in-memory adapter for the Object Capsule Store.

``BackendRouter`` is a thin dispatch layer that resolves the correct
``WormAdapter`` subclass for a given backend tag.

``InMemoryWormAdapter`` is a non-WORM, in-memory adapter for unit tests that
must not touch the network.  It is NOT suitable for regulated deployments.

Opt-in envelope encryption (ADR-0185, experimental): when
``NOVA_OBJECT_STORE_ENCRYPTION=1`` and ``NOVA_OBJECT_STORE_KEK_PATH`` point at
a local 256-bit KEK file, ``make_adapter`` wraps the chosen backend in an
``EncryptingAdapter`` so every capsule payload is envelope-encrypted before
the WORM write.  Absent that configuration, behavior is byte-for-byte
unchanged — encryption is never the default.
"""

from __future__ import annotations

import logging
import os
from typing import Any

from novafabric.object_capsule_store.worm.base import (
    ConditionalPutConflict,
    WormAdapter,
    WormPutResult,
)

log = logging.getLogger(__name__)

_BACKENDS = ("s3", "minio", "ceph_rgw", "azure_blob", "gcs", "local")
_S3_FAMILY = ("s3", "minio", "ceph_rgw")

# Opt-in envelope-encryption configuration (ADR-0185, experimental).
ENV_ENCRYPTION = "NOVA_OBJECT_STORE_ENCRYPTION"
ENV_KEK_PATH = "NOVA_OBJECT_STORE_KEK_PATH"
ENV_TENANT_KEK_DIR = "NOVA_OBJECT_STORE_TENANT_KEK_DIR"
# ADR-0290 legacy-migration opt-in: return non-envelope objects from an
# encrypted store (default: refuse them, fail closed).
ENV_ALLOW_PLAINTEXT_READS = "NOVA_OBJECT_STORE_ALLOW_PLAINTEXT_READS"
# ADR-0295 (experimental): digest-pinned legacy-object inventory (the
# enumerated enablement watermark), its optional file-digest pin, and the
# strict mode that refuses unbound v1 envelopes not pinned in it.
ENV_LEGACY_INVENTORY = "NOVA_OBJECT_STORE_LEGACY_INVENTORY"
ENV_LEGACY_INVENTORY_SHA256 = "NOVA_OBJECT_STORE_LEGACY_INVENTORY_SHA256"
ENV_REFUSE_V1_ENVELOPES = "NOVA_OBJECT_STORE_REFUSE_V1_ENVELOPES"
_TRUTHY = frozenset({"1", "true", "yes", "on"})


def _maybe_wrap_encryption(adapter: WormAdapter) -> WormAdapter:
    """Wrap *adapter* in an ``EncryptingAdapter`` when opted in via env (ADR-0185).

    Opt-in requires BOTH ``NOVA_OBJECT_STORE_ENCRYPTION`` truthy ("1"/"true"/
    "yes"/"on") AND ``NOVA_OBJECT_STORE_KEK_PATH`` naming a local 256-bit KEK
    file (32 raw bytes or 64 hex chars).  A truthy flag without a KEK path is a
    misconfiguration and fails closed — silently writing plaintext when the
    operator asked for encryption would violate ADR-0185. The KEK file is
    loaded here, so a missing, unreadable or malformed file raises
    ``KekUnavailableError`` (a ``ValueError``) at construction rather than on
    the first write.

    Returns *adapter* unchanged when the flag is absent/falsy (the default:
    zero behavior change).
    """
    flag = os.environ.get(ENV_ENCRYPTION, "").strip().lower()
    if flag not in _TRUTHY:
        return adapter
    kek_value = os.environ.get(ENV_KEK_PATH, "").strip()
    if not kek_value:
        raise ValueError(
            f"{ENV_ENCRYPTION} is set but {ENV_KEK_PATH} is not: envelope encryption "
            "(ADR-0185) requires a local 256-bit KEK file (32 raw bytes or 64 hex "
            "chars). Refusing to fall back to plaintext writes."
        )
    from pathlib import Path

    from novafabric.object_capsule_store.encryption_wrapper import EncryptingAdapter
    from novafabric.trust.envelope_encryption import KekUnavailableError
    from novafabric.trust.novaseal.signing_backend import LocalSigningBackend

    kek_path = Path(kek_value)
    # key_path/cert_path are unused by the wrap capability; only kek_path matters.
    backend = LocalSigningBackend(kek_path, kek_path, kek_path=kek_path)
    # The backend reads the KEK file lazily, on every wrap. Load it once now so
    # a missing, unreadable or malformed KEK refuses startup instead of
    # failing the first capsule write. Type only in the message: a decode
    # error's text quotes a byte of the KEK file.
    try:
        backend.kek_ref()
    except Exception as exc:  # noqa: BLE001 — any load failure refuses startup
        raise KekUnavailableError(
            f"{ENV_KEK_PATH}={kek_path} cannot be loaded ({type(exc).__name__}): "
            "envelope encryption (ADR-0185) requires a readable local 256-bit KEK "
            "file (32 raw bytes or 64 hex chars). Refusing to start misconfigured."
        ) from exc

    # ADR-0243 slice 1: optional per-tenant KEKs layered over the default.
    tenant_keys = None
    tenant_dir_value = os.environ.get(ENV_TENANT_KEK_DIR, "").strip()
    if tenant_dir_value:
        from novafabric.trust.tenant_keys import TenantKeyRegistry

        tenant_dir = Path(tenant_dir_value)
        if not tenant_dir.is_dir():
            raise ValueError(
                f"{ENV_TENANT_KEK_DIR} is set but {tenant_dir} is not a directory: "
                "per-tenant envelope encryption (ADR-0243) requires an existing "
                "directory of <tenant>.kek files. Refusing to start misconfigured."
            )
        tenant_keys = TenantKeyRegistry(backend, tenant_dir)

    allow_plaintext = (
        os.environ.get(ENV_ALLOW_PLAINTEXT_READS, "").strip().lower() in _TRUTHY
    )
    log.info(
        "object-capsule-store envelope encryption enabled (ADR-0185, experimental): "
        "wrapping %s with EncryptingAdapter (local KEK%s)",
        type(adapter).__name__,
        ", per-tenant KEK dir" if tenant_keys is not None else "",
    )
    if allow_plaintext:
        log.warning(
            "%s is set: non-envelope objects will be returned from the encrypted "
            "store without authentication (ADR-0290 legacy-migration mode). Unset "
            "it once every pre-encryption object has been re-ingested.",
            ENV_ALLOW_PLAINTEXT_READS,
        )
    legacy_inventory = None
    inventory_value = os.environ.get(ENV_LEGACY_INVENTORY, "").strip()
    pin_value = os.environ.get(ENV_LEGACY_INVENTORY_SHA256, "").strip() or None
    if pin_value and not inventory_value:
        raise ValueError(
            f"{ENV_LEGACY_INVENTORY_SHA256} is set but {ENV_LEGACY_INVENTORY} is not: "
            "a digest pin without an inventory is a misconfiguration (ADR-0295)."
        )
    if inventory_value:
        from novafabric.object_capsule_store.legacy_inventory import load_legacy_inventory

        # LegacyInventoryError is a ValueError: a bad inventory refuses startup (I2).
        legacy_inventory = load_legacy_inventory(
            Path(inventory_value), expected_sha256=pin_value
        )
        log.info(
            "legacy-object inventory loaded (ADR-0295, experimental): %d object(s)%s",
            len(legacy_inventory),
            ", digest-pinned" if pin_value else "",
        )
        if allow_plaintext:
            log.warning(
                "%s overrides the legacy-object inventory for plaintext reads: every "
                "non-envelope object is returned unauthenticated. Unset it to let the "
                "inventory's digest pins decide (ADR-0295 D3).",
                ENV_ALLOW_PLAINTEXT_READS,
            )
    refuse_v1 = (
        os.environ.get(ENV_REFUSE_V1_ENVELOPES, "").strip().lower() in _TRUTHY
    )
    if refuse_v1:
        log.info(
            "strict envelope mode (ADR-0295): unbound v1 envelopes are refused unless "
            "pinned in the legacy-object inventory"
        )
    return EncryptingAdapter(
        adapter,
        backend,
        tenant_keys=tenant_keys,
        allow_plaintext_reads=allow_plaintext,
        legacy_inventory=legacy_inventory,
        refuse_legacy_envelopes=refuse_v1,
    )


class BackendNotConfiguredError(ValueError):
    """A setting that this object-store backend needs is missing."""


def _missing_s3_settings(backend: str) -> list[str]:
    """The ``NOVA_S3_*`` settings that an S3-family *backend* needs and that are not set."""
    needed = ["NOVA_S3_BUCKET"] if backend == "s3" else ["NOVA_S3_BUCKET", "NOVA_S3_ENDPOINT_URL"]
    return [name for name in needed if not os.environ.get(name)]


def rebuild_source_from_environment() -> tuple[str | None, bool]:
    """The backend kind a rebuild uses by default here, and whether its settings are there.

    Opens no store and builds no client. The kind is ``None`` for a ``NOVA_OCS_BACKEND``
    that names no known backend: its text can be anything, so callers must not repeat it.
    Only the S3 family can be configured from the environment today.
    """
    backend = os.environ.get("NOVA_OCS_BACKEND") or "local"
    if backend not in _BACKENDS:
        return None, False
    return backend, backend in _S3_FAMILY and not _missing_s3_settings(backend)


def _settings_from_environment(
    backend: str, client_options: dict[str, Any] | None = None
) -> dict[str, Any]:
    """Constructor arguments for *backend* from the ``NOVA_S3_*`` settings.

    Raises:
        BackendNotConfiguredError: a setting the backend needs is not set. The bucket has
            no default here, unlike in the ``nova storage`` commands: bucket names on AWS
            are global, so a guessed one can be a stranger's.
    """
    if backend == "gcs":
        raise BackendNotConfiguredError(
            "no setting names a bucket for the gcs backend yet; it can only be used from "
            "Python, with make_adapter('gcs', bucket_name=...)"
        )
    if backend not in _S3_FAMILY:
        return {}
    missing = _missing_s3_settings(backend)
    if missing:
        raise BackendNotConfiguredError(f"the {backend} backend needs {' and '.join(missing)}")
    from novafabric.storage.nova_object_store import NovaObjectStore

    # Same endpoint and credentials as the `nova storage` commands. botocore waits 60 s for
    # each attempt to connect; the number of attempts is unchanged.
    store = NovaObjectStore(client_options={"connect_timeout": 10, **(client_options or {})})
    settings: dict[str, Any] = {"bucket": store.bucket, "client": store._get_client()}
    if backend != "s3":
        settings["endpoint_url"] = store.endpoint_url
    return settings


def make_adapter(
    backend: str, *, client_options: dict[str, Any] | None = None, **kwargs: Any
) -> WormAdapter:
    """Factory that returns the correct ``WormAdapter`` for *backend*.

    When envelope encryption is opted in via ``NOVA_OBJECT_STORE_ENCRYPTION=1``
    + ``NOVA_OBJECT_STORE_KEK_PATH`` (ADR-0185, experimental), the returned
    adapter is wrapped in an ``EncryptingAdapter``; otherwise the bare adapter
    is returned unchanged.

    Args:
        backend: One of ``"s3"``, ``"minio"``, ``"ceph_rgw"``, ``"azure_blob"``,
                 ``"gcs"`` (per-object retention, ``worm-gcs`` extra),
                 ``"local"`` (in-memory, test-only).
        client_options: ``botocore.config.Config`` arguments (timeouts, retries) for
                  a caller that must not wait as long as a writer does. Used only when
                  the S3 family is configured from the environment.
        **kwargs: Forwarded to the adapter constructor. Without any, the S3 family
                  (``s3``, ``minio``, ``ceph_rgw``) is configured from ``NOVA_S3_BUCKET``,
                  ``NOVA_S3_ENDPOINT_URL``, ``NOVA_S3_ACCESS_KEY`` and
                  ``NOVA_S3_SECRET_KEY``, as the commands need.

    Returns:
        A concrete ``WormAdapter`` instance.

    Raises:
        ValueError: for unknown backend tags, or when encryption is enabled
                    without a KEK path or with a KEK file that cannot be
                    loaded (``KekUnavailableError``).
        BackendNotConfiguredError: no arguments, and a setting it needs is missing.
    """
    if not kwargs:
        kwargs = _settings_from_environment(backend, client_options)
    adapter: WormAdapter
    if backend == "s3":
        from novafabric.object_capsule_store.worm.s3 import S3WormAdapter

        adapter = S3WormAdapter(**kwargs)
    elif backend == "minio":
        from novafabric.object_capsule_store.worm.minio import MinioWormAdapter

        adapter = MinioWormAdapter(**kwargs)
    elif backend == "ceph_rgw":
        from novafabric.object_capsule_store.worm.ceph import CephWormAdapter

        adapter = CephWormAdapter(**kwargs)
    elif backend == "azure_blob":
        from novafabric.object_capsule_store.worm.azure import AzureWormAdapter

        adapter = AzureWormAdapter(**kwargs)
    elif backend == "gcs":
        # L13: the adapter shipped (worm/gcs.py + worm-gcs extra) but had no tag.
        from novafabric.object_capsule_store.worm.gcs import GcsWormAdapter

        adapter = GcsWormAdapter(**kwargs)
    elif backend == "local":
        adapter = InMemoryWormAdapter()
    else:
        raise ValueError(
            f"Unknown backend {backend!r}. Valid choices: {', '.join(_BACKENDS)}"
        )
    return _maybe_wrap_encryption(adapter)


class InMemoryWormAdapter(WormAdapter):
    """Non-WORM, in-memory adapter for unit tests.

    Stores all objects in a plain ``dict``.  Simulates conditional-PUT
    semantics for chain-log objects.  WORM locking is not enforced.

    NOT suitable for regulated deployments — dev/test only.
    """

    def __init__(self) -> None:
        self._store: dict[str, bytes] = {}

    def put_object(
        self,
        key: str,
        data: bytes,
        sha256_hex: str,
        retention_days: int,
        content_type: str = "application/octet-stream",
    ) -> WormPutResult:
        import time

        from novafabric.object_capsule_store.cas import compute_sha256

        computed = compute_sha256(data)
        if computed != sha256_hex:
            from novafabric.object_capsule_store.exceptions import CASMismatchError

            raise CASMismatchError(key=key, expected=sha256_hex, observed=computed)
        self._store[key] = data
        return WormPutResult(
            key=key,
            confirmation_token=f"etag-{sha256_hex[:8]}",
            locked_until_ms=int(time.time() * 1000) + retention_days * 86_400_000,
        )

    def apply_identical(
        self,
        key_a: str,
        data_a: bytes,
        sha256_a: str,
        key_b: str,
        data_b: bytes,
        sha256_b: str,
        retention_days: int,
    ) -> tuple[WormPutResult, WormPutResult]:
        result_a = self.put_object(key_a, data_a, sha256_a, retention_days)
        result_b = self.put_object(
            key_b, data_b, sha256_b, retention_days, content_type="application/json"
        )
        return result_a, result_b

    def get_object(self, key: str) -> bytes:
        try:
            return self._store[key]
        except KeyError:
            raise FileNotFoundError(f"Key not found: {key!r}")

    def put_log_object(self, key: str, data: bytes) -> str:
        self._store[key] = data
        return f"etag-log-{key[-8:]}"

    def put_log_object_if_absent(self, key: str, data: bytes) -> str:
        if key in self._store:
            raise ConditionalPutConflict(key)
        self._store[key] = data
        return f"etag-log-{key[-8:]}"

    def list_objects(self, prefix: str) -> list[str]:
        return sorted(k for k in self._store if k.startswith(prefix))

    def delete_object(self, key: str) -> None:
        self._store.pop(key, None)

    def object_exists(self, key: str) -> bool:
        return key in self._store

    # Convenience for tests
    def all_keys(self) -> list[str]:
        return sorted(self._store.keys())
