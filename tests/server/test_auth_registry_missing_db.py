"""The auth path's registry checks never create the registry.

Offline tokens and API keys ask the revocation and SCIM stores on every request.
With no registry file nothing can have been revoked or de-provisioned, so the
answer is False, and no file or directory is created (a read-only home would
otherwise refuse every token).
"""

from __future__ import annotations

from pathlib import Path

from novafabric.server import offline_revocations, scim_store


def test_missing_registry_is_not_revoked_and_is_not_created(tmp_path: Path) -> None:
    db = tmp_path / "absent" / "registry.db"
    assert offline_revocations.is_revoked("tok-1", db_path=db) is False
    assert scim_store.is_deprovisioned("alice", db_path=db) is False
    assert not db.parent.exists()


def test_an_unreadable_parent_does_not_refuse(tmp_path: Path) -> None:
    ro = tmp_path / "ro"
    ro.mkdir()
    ro.chmod(0o500)
    try:
        db = ro / "nova" / "registry.db"
        assert offline_revocations.is_revoked("tok-1", db_path=db) is False
        assert scim_store.is_deprovisioned("alice", db_path=db) is False
    finally:
        ro.chmod(0o700)
