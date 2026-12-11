"""A ``local-full`` restore without ``registry.db`` is incomplete, never ok.

``_verify_storage`` passed whenever the restored home had no ``registry.db``,
with the detail "storage check delegated to pg steps". That is true only for a
``pg-dump`` set. ``create_backup`` refuses a ``local-full`` set without the
registry, so a ``local-full`` set that lacks it (crafted, or hand-edited and
unsigned) used to restore with ``ok=True`` and no registry at all.
"""

from __future__ import annotations

import hashlib
import json
import tarfile
from pathlib import Path

import pytest

from novafabric.backup.models import BackupManifest, BackupMember
from novafabric.backup.restore import _verify_storage, restore_backup


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit" / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)


def _set_without_registry(tmp_path: Path) -> Path:
    data = b"id: run-1\n"
    manifest = BackupManifest(
        set_id="01HZZZZZZZZZZZZZZZZZZZZZZZ",
        created_at="2026-12-11T00:00:00+00:00",
        nova_version="0.0.0-test",
        profile="local-full",
        members=[
            BackupMember(
                path="capsules/run-1/capsule.yaml",
                sha256=hashlib.sha256(data).hexdigest(),
                size_bytes=len(data),
                kind="blob",
            )
        ],
    )
    work = tmp_path / "work"
    work.mkdir()
    (work / "manifest.json").write_text(json.dumps(manifest.model_dump(mode="json")))
    (work / "capsule.yaml").write_bytes(data)
    archive = tmp_path / "no-registry.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(work / "manifest.json", arcname="manifest.json")
        tar.add(work / "capsule.yaml", arcname="capsules/run-1/capsule.yaml")
    return archive


def test_a_local_full_set_without_registry_does_not_restore_ok(tmp_path: Path) -> None:
    archive = _set_without_registry(tmp_path)

    result = restore_backup(
        archive,
        home=tmp_path / "restored",
        audit_log_path=tmp_path / "audit" / "audit.jsonl",
        capsule_dir=tmp_path / "restored" / "capsules",
    )

    assert result.ok is False
    storage = next(s for s in result.steps if s.name == "verify-storage")
    assert storage.ok is False
    assert "registry.db" in storage.detail
    assert "delegated" not in storage.detail


def test_without_registry_only_a_pg_set_is_delegated(tmp_path: Path) -> None:
    home = tmp_path / "home"
    home.mkdir()

    assert _verify_storage(home, is_pg=True).ok is True
    assert _verify_storage(home, is_pg=False).ok is False
    assert _verify_storage(home).ok is False  # the default fails closed


def test_a_restored_registry_still_passes(tmp_path: Path) -> None:
    from novafabric.registry.store import get_connection, init_schema

    home = tmp_path / "home"
    home.mkdir()
    conn = get_connection(home / "registry.db")
    init_schema(conn)
    conn.close()

    step = _verify_storage(home, is_pg=False)

    assert step.ok is True, step.detail
