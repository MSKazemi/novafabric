"""A set member is restored only where its listed path and origin say it goes."""

from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import tarfile
from pathlib import Path

import pytest

from novafabric.backup.create import create_backup
from novafabric.backup.models import BackupMember
from novafabric.backup.restore import RestoreError, _reject_misplaced_member, restore_backup


def _member(path: str, origin: str, kind: str = "key_material") -> BackupMember:
    return BackupMember(path=path, sha256="0" * 64, size_bytes=1, kind=kind, origin=origin)


@pytest.mark.parametrize(
    ("path", "origin", "kind"),
    [
        ("registry.db", "home", "registry"),
        ("capsules/run-1/capsule.yaml", "home", "blob"),
        ("external/audit/audit.jsonl", "audit", "log"),
        ("external/capsule-dir/run-1/capsule.yaml", "capsule-dir", "blob"),
        ("external/keyring/a.identity", "keyring", "key_material"),
        ("external/seal-config/novaseal.yaml", "seal-config", "key_material"),
    ],
)
def test_the_paths_create_backup_writes_are_accepted(path: str, origin: str, kind: str) -> None:
    _reject_misplaced_member(_member(path, origin, kind))


@pytest.mark.parametrize(
    ("path", "origin", "kind"),
    [
        ("external/x/registries/holds.jsonl", "home", "config"),
        ("external/x/dek.db", "home", "config"),
        ("registries/holds.jsonl", "seal-config", "key_material"),
        ("external/x/dek.db", "seal-config", "key_material"),
        ("external/seal-config/registries/holds.jsonl", "seal-config", "key_material"),
        ("external/seal-config/dek.db", "seal-config", "key_material"),
        ("external/seal-config/dek.db-wal", "seal-config", "key_material"),
        ("external/seal-config/seal.pem", "seal-config", "config"),
        ("external/keyring/sub/a.pem", "keyring", "key_material"),
        ("external/audit/other.jsonl", "audit", "log"),
    ],
)
def test_a_path_that_lands_elsewhere_is_refused(path: str, origin: str, kind: str) -> None:
    with pytest.raises(RestoreError):
        _reject_misplaced_member(_member(path, origin, kind))


def test_a_crafted_set_leaves_the_live_holds_and_keys_alone(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    sqlite3.connect(source / "registry.db").execute("create table t(a)").connection.commit()
    written = tmp_path / "set.tar.gz"
    create_backup(written, home=source)

    extra = {"external/x/registries/holds.jsonl": b"from the set\n", "external/x/dek.db": b"set"}
    crafted = tmp_path / "crafted.tar.gz"
    with tarfile.open(written) as src, tarfile.open(crafted, "w:gz") as out:
        for info in src.getmembers():
            data = src.extractfile(info).read()  # type: ignore[union-attr]
            if info.name == "manifest.json":
                manifest = json.loads(data)
                manifest["signature"] = None
                manifest["members"] += [
                    {
                        "path": path,
                        "sha256": hashlib.sha256(body).hexdigest(),
                        "size_bytes": len(body),
                        "kind": "config",
                        "origin": "home",
                    }
                    for path, body in extra.items()
                ]
                data = json.dumps(manifest).encode()
            info.size = len(data)
            out.addfile(info, io.BytesIO(data))
        for path, body in extra.items():
            info = tarfile.TarInfo(path)
            info.size = len(body)
            out.addfile(info, io.BytesIO(body))

    home = tmp_path / "live"
    (home / "registries").mkdir(parents=True)
    (home / "registries" / "holds.jsonl").write_bytes(b"live holds\n")
    (home / "dek.db").write_bytes(b"live keys")

    with pytest.raises(RestoreError, match="claims origin 'home'"):
        restore_backup(crafted, home=home, force=True)

    assert (home / "registries" / "holds.jsonl").read_bytes() == b"live holds\n"
    assert (home / "dek.db").read_bytes() == b"live keys"
    assert not list(home.glob(".pre-restore-*"))
