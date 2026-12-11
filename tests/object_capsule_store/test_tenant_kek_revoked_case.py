"""Tombstone matching follows the KEK directory's case rule.

Where file names ignore case (the macOS and Windows defaults) ``Acme.kek`` and
``acme.kek`` are one key file, so revoking ``acme`` removes the key ``Acme``
uses too, and a fresh process must refuse ``Acme`` as well. Where names are
case-sensitive they are different tenants with different keys.
"""

from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest

from novafabric.object_capsule_store.backend_router import InMemoryWormAdapter
from novafabric.object_capsule_store.cas import compute_sha256
from novafabric.object_capsule_store.encryption_wrapper import EncryptingAdapter
from novafabric.trust import tenant_keys
from novafabric.trust.novaseal.signing_backend import LocalSigningBackend
from novafabric.trust.tenant_keys import (
    REVOKED_TENANTS_FILE,
    TenantKeyRegistry,
    TenantKeyRevokedError,
    is_tenant_revoked,
    revoke_tenant_kek,
)

UPPER_KEY = "capsules/Acme/aa/sha1/data.zst"


def _kek(path: Path) -> Path:
    path.write_bytes(os.urandom(32))
    return path


def _fresh_adapter(tmp_path: Path, kek_dir: Path) -> EncryptingAdapter:
    default_kek = tmp_path / "default.kek"
    if not default_kek.exists():
        _kek(default_kek)
    default = LocalSigningBackend(default_kek, default_kek, kek_path=default_kek)
    return EncryptingAdapter(
        InMemoryWormAdapter(), default, tenant_keys=TenantKeyRegistry(default, kek_dir)
    )


def _put(adapter: EncryptingAdapter, key: str) -> None:
    adapter.put_object(key, b"x", compute_sha256(b"x"), retention_days=1)


@pytest.fixture()
def kek_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "tenants"
    directory.mkdir()
    _kek(directory / "acme.kek")
    return directory


def test_case_folding_directory_refuses_the_other_spelling(
    tmp_path: Path, kek_dir: Path
) -> None:
    revoke_tenant_kek(kek_dir, "acme")
    with patch.object(tenant_keys, "_names_fold_case", return_value=True):
        assert is_tenant_revoked(kek_dir, "Acme")
        with pytest.raises(TenantKeyRevokedError, match="Acme"):
            _put(_fresh_adapter(tmp_path, kek_dir), UPPER_KEY)


def test_case_sensitive_directory_keeps_tenants_distinct(
    tmp_path: Path, kek_dir: Path
) -> None:
    revoke_tenant_kek(kek_dir, "acme")
    with patch.object(tenant_keys, "_names_fold_case", return_value=False):
        assert not is_tenant_revoked(kek_dir, "Acme")
        assert is_tenant_revoked(kek_dir, "acme")


def test_probe_agrees_with_the_filesystem(kek_dir: Path) -> None:
    (kek_dir / REVOKED_TENANTS_FILE).write_text("# none yet\n")
    folds = (kek_dir / REVOKED_TENANTS_FILE.upper()).exists()
    assert tenant_keys._names_fold_case(kek_dir) is folds


def test_probe_is_false_without_a_tombstone_file(kek_dir: Path) -> None:
    assert tenant_keys._names_fold_case(kek_dir) is False
