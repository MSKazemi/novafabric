"""A revoked tenant refuses new writes with a named error, in every process.

Reads of a revoked tenant's objects already failed closed. Writes did not: a
process that had loaded the key failed with a bare ``FileNotFoundError`` naming
the KEK path, and a process that never loaded it wrote the tenant's new objects
under the default KEK. ``revoke_tenant_kek`` now leaves a tombstone.
"""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from novafabric.object_capsule_store.backend_router import InMemoryWormAdapter
from novafabric.object_capsule_store.cas import compute_sha256
from novafabric.object_capsule_store.encryption_wrapper import EncryptingAdapter
from novafabric.trust.envelope_encryption import DekUnwrapError, EnvelopeEncryptionError
from novafabric.trust.novaseal.signing_backend import LocalSigningBackend
from novafabric.trust.tenant_keys import (
    REVOKED_TENANTS_FILE,
    TenantKeyRegistry,
    TenantKeyRevokedError,
    TenantRevocationListError,
    revoke_tenant_kek,
    revoked_tenants,
)

ACME = "capsules/acme/aa/sha1/data.zst"
ACME_2 = "capsules/acme/aa/sha2/data.zst"
GLOBEX = "capsules/globex/bb/sha3/data.zst"

Env = tuple[EncryptingAdapter, TenantKeyRegistry, Path]


def _kek(path: Path) -> Path:
    path.write_bytes(os.urandom(32))
    return path


@pytest.fixture()
def env(tmp_path: Path) -> Env:
    default_kek = _kek(tmp_path / "default.kek")
    kek_dir = tmp_path / "tenants"
    kek_dir.mkdir()
    _kek(kek_dir / "acme.kek")
    _kek(kek_dir / "globex.kek")
    default = LocalSigningBackend(default_kek, default_kek, kek_path=default_kek)
    registry = TenantKeyRegistry(default, kek_dir)
    adapter = EncryptingAdapter(InMemoryWormAdapter(), default, tenant_keys=registry)
    return adapter, registry, kek_dir


def _put(adapter: EncryptingAdapter, key: str, data: bytes) -> None:
    adapter.put_object(key, data, compute_sha256(data), retention_days=1)


def test_write_after_revocation_is_refused(env: Env) -> None:
    adapter, _, kek_dir = env
    _put(adapter, ACME, b"before")  # loads and caches acme's KEK
    (kek_dir / "acme.kek").unlink()
    with pytest.raises(TenantKeyRevokedError, match="acme"):
        _put(adapter, ACME_2, b"after")


def test_registry_refuses_and_drops_the_cached_key(env: Env) -> None:
    _, registry, kek_dir = env
    backend, key_id = registry.backend_for_write("acme")
    assert key_id == "acme"
    (kek_dir / "acme.kek").unlink()
    with pytest.raises(TenantKeyRevokedError):
        registry.backend_for_write("acme")
    assert "acme" not in registry._cache  # the stale key is gone, not reused
    assert isinstance(TenantKeyRevokedError("x"), EnvelopeEncryptionError)


def test_reads_of_existing_data_are_unchanged(env: Env) -> None:
    adapter, _, kek_dir = env
    _put(adapter, ACME, b"before")
    (kek_dir / "acme.kek").unlink()
    with pytest.raises(DekUnwrapError, match="acme"):
        adapter.get_object(ACME)


def test_other_tenants_keep_writing(env: Env) -> None:
    adapter, _, kek_dir = env
    _put(adapter, ACME, b"a")
    _put(adapter, GLOBEX, b"g1")
    (kek_dir / "acme.kek").unlink()
    _put(adapter, "capsules/globex/bb/sha4/data.zst", b"g2")
    assert adapter.get_object("capsules/globex/bb/sha4/data.zst") == b"g2"


def test_writes_with_the_key_present_still_work(env: Env) -> None:
    adapter, _, _ = env
    _put(adapter, ACME, b"one")
    _put(adapter, ACME_2, b"two")
    assert adapter.get_object(ACME_2) == b"two"


def test_restored_kek_file_is_used_again(env: Env) -> None:
    adapter, _, kek_dir = env
    _put(adapter, ACME, b"one")
    kek = (kek_dir / "acme.kek").read_bytes()
    (kek_dir / "acme.kek").unlink()
    with pytest.raises(TenantKeyRevokedError):
        _put(adapter, ACME_2, b"refused")
    (kek_dir / "acme.kek").write_bytes(kek)  # operator restores the same key
    _put(adapter, ACME_2, b"two")
    assert adapter.get_object(ACME) == b"one"
    assert adapter.get_object(ACME_2) == b"two"


# --------------------------------------------------------------------------- tombstone


def _fresh_adapter(tmp_path: Path, kek_dir: Path) -> EncryptingAdapter:
    """A new process: a registry that never loaded any tenant key."""
    default_kek = tmp_path / "default.kek"
    default = LocalSigningBackend(default_kek, default_kek, kek_path=default_kek)
    return EncryptingAdapter(
        InMemoryWormAdapter(), default, tenant_keys=TenantKeyRegistry(default, kek_dir)
    )


def test_fresh_process_refuses_a_tombstoned_tenant(env: Env, tmp_path: Path) -> None:
    adapter, _, kek_dir = env
    _put(adapter, ACME, b"before")
    assert revoke_tenant_kek(kek_dir, "acme") is True
    assert not (kek_dir / "acme.kek").exists()
    fresh = _fresh_adapter(tmp_path, kek_dir)  # no cache: never saw acme's key
    with pytest.raises(TenantKeyRevokedError, match="acme"):
        _put(fresh, ACME_2, b"after")
    # The process that had the key cached refuses too.
    with pytest.raises(TenantKeyRevokedError):
        _put(adapter, ACME_2, b"after")


def test_tombstone_without_a_key_ever_configured_is_refused(env: Env, tmp_path: Path) -> None:
    _, _, kek_dir = env
    assert revoke_tenant_kek(kek_dir, "newco") is False  # no key file to delete
    with pytest.raises(TenantKeyRevokedError, match="newco"):
        _put(_fresh_adapter(tmp_path, kek_dir), "capsules/newco/cc/sha5/data.zst", b"x")


def test_no_key_and_no_tombstone_keeps_the_default(env: Env, tmp_path: Path) -> None:
    _, _, kek_dir = env
    revoke_tenant_kek(kek_dir, "acme")
    fresh = _fresh_adapter(tmp_path, kek_dir)
    _put(fresh, "capsules/newco/cc/sha6/data.zst", b"flat")
    assert fresh.get_object("capsules/newco/cc/sha6/data.zst") == b"flat"
    _put(fresh, GLOBEX, b"g")  # an un-revoked configured tenant is untouched
    assert fresh.get_object(GLOBEX) == b"g"


def test_hand_deleted_key_without_tombstone_is_not_revocation(env: Env, tmp_path: Path) -> None:
    """Documented limit: deleting the file alone lets a fresh process write flat."""
    _, _, kek_dir = env
    (kek_dir / "acme.kek").unlink()
    fresh = _fresh_adapter(tmp_path, kek_dir)
    _put(fresh, ACME_2, b"flat")
    assert fresh.get_object(ACME_2) == b"flat"


def test_revoke_is_idempotent_and_tombstones_before_deleting(env: Env) -> None:
    _, _, kek_dir = env
    revoke_tenant_kek(kek_dir, "acme")
    revoke_tenant_kek(kek_dir, "acme")
    lines = (kek_dir / REVOKED_TENANTS_FILE).read_text().splitlines()
    assert lines == ["acme"]
    assert revoked_tenants(kek_dir) == frozenset({"acme"})


def test_reads_of_tombstoned_tenant_data_fail_closed_as_before(env: Env) -> None:
    adapter, _, kek_dir = env
    _put(adapter, ACME, b"before")
    revoke_tenant_kek(kek_dir, "acme")
    with pytest.raises(DekUnwrapError, match="acme"):
        adapter.get_object(ACME)


def test_crash_between_tombstone_and_delete_still_refuses_writes(env: Env) -> None:
    adapter, _, kek_dir = env
    (kek_dir / REVOKED_TENANTS_FILE).write_text("acme\n")  # key file still present
    with pytest.raises(TenantKeyRevokedError):
        _put(adapter, ACME, b"x")


@pytest.mark.parametrize("bad", ["", "../x", "a/b", ".hidden"])
def test_revoke_rejects_invalid_tenant_names(env: Env, bad: str) -> None:
    _, _, kek_dir = env
    with pytest.raises(ValueError):
        revoke_tenant_kek(kek_dir, bad)
    assert not (kek_dir / REVOKED_TENANTS_FILE).exists()


def test_unreadable_tombstone_refuses_tenant_writes(env: Env) -> None:
    adapter, _, kek_dir = env
    (kek_dir / REVOKED_TENANTS_FILE).mkdir()  # exists, not a regular file
    with pytest.raises(TenantRevocationListError):
        _put(adapter, GLOBEX, b"g")
    with pytest.raises(TenantRevocationListError):
        revoked_tenants(kek_dir)


def test_tombstone_ignores_blank_lines_and_comments(env: Env) -> None:
    _, _, kek_dir = env
    (kek_dir / REVOKED_TENANTS_FILE).write_text("# revoked\n\n  acme  \n")
    assert revoked_tenants(kek_dir) == frozenset({"acme"})


def test_revoking_after_a_hand_edited_line_without_newline_keeps_both(tmp_path) -> None:
    # Appending straight after "acme" (no final newline) used to record "acmebeta":
    # neither tenant stayed revoked.
    (tmp_path / REVOKED_TENANTS_FILE).write_text("acme")
    (tmp_path / "beta.kek").write_bytes(b"k" * 32)
    assert revoke_tenant_kek(tmp_path, "beta") is True
    assert revoked_tenants(tmp_path) == frozenset({"acme", "beta"})
