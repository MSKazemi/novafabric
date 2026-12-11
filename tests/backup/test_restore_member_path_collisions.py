"""A set that lists a path as both a file and a directory is refused before any write.

``registries`` and ``registries/a.db`` each pass every per-member check (safe
path, regular file, digest), but both cannot be written. The restore found out
part-way through extraction, after preparing the home and writing some members,
with an ``IsADirectoryError`` or ``FileExistsError`` traceback. Both the local
and the manifest-only restore now refuse such a set with a named error first.
"""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
from pathlib import Path

import pytest

from novafabric.backup.models import (
    PROFILE_LOCAL_FULL,
    PROFILE_MANIFEST_ONLY,
    BackupManifest,
    BackupMember,
)
from novafabric.backup.object_store_manifest import OBJECT_STORE_MANIFEST_NAME
from novafabric.backup.restore import (
    RestoreError,
    _reject_member_path_collisions,
    restore_backup,
)
from novafabric.backup.restore_manifest import restore_manifest_backup
from novafabric.object_capsule_store.backend_router import InMemoryWormAdapter

LISTING = b'{"generated_at": "x"}'  # never parsed: the refusal comes first


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "user-home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit" / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)


def _member(path: str, data: bytes, kind: str = "config", origin: str = "home") -> BackupMember:
    return BackupMember(
        path=path,
        sha256=hashlib.sha256(data).hexdigest(),
        size_bytes=len(data),
        kind=kind,  # type: ignore[arg-type]
        origin=origin,  # type: ignore[arg-type]
    )


def _crafted_set(
    tmp_path: Path, profile: str, members: list[BackupMember], files: dict[str, bytes]
) -> Path:
    manifest = BackupManifest(
        set_id="01HZZZZZZZZZZZZZZZZZZZZZZZ",
        created_at="2026-12-11T00:00:00+00:00",
        nova_version="0.0.0-test",
        profile=profile,
        members=members,
    )
    raw_manifest = json.dumps(manifest.model_dump(mode="json")).encode()
    archive = tmp_path / "crafted.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        for name, data in {"manifest.json": raw_manifest, **files}.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return archive


# File first and directory child first: extraction order decides which error
# the unfixed code raised, so both orders are pinned.
ORDERS = [("registries", "registries/a.db"), ("registries/a.db", "registries")]


@pytest.mark.parametrize("order", ORDERS, ids=["file-first", "child-first"])
def test_local_restore_refuses_a_file_that_is_also_a_directory(
    tmp_path: Path, order: tuple[str, str]
) -> None:
    files = {order[0]: b"one", order[1]: b"two"}
    archive = _crafted_set(
        tmp_path, PROFILE_LOCAL_FULL, [_member(p, d) for p, d in files.items()], files
    )
    home = tmp_path / "restored"

    with pytest.raises(RestoreError, match="cannot be a file and a directory"):
        restore_backup(archive, home=home)

    assert not home.exists()  # refused before the home was prepared


@pytest.mark.parametrize("order", ORDERS, ids=["file-first", "child-first"])
def test_manifest_restore_refuses_a_file_that_is_also_a_directory(
    tmp_path: Path, order: tuple[str, str]
) -> None:
    files = {OBJECT_STORE_MANIFEST_NAME: LISTING, order[0]: b"one", order[1]: b"two"}
    members = [_member(OBJECT_STORE_MANIFEST_NAME, LISTING, "object_manifest")] + [
        _member(p, files[p]) for p in order
    ]
    archive = _crafted_set(tmp_path, PROFILE_MANIFEST_ONLY, members, files)
    home = tmp_path / "restored"

    with pytest.raises(RestoreError, match="cannot be a file and a directory"):
        restore_manifest_backup(archive, home=home, adapter=InMemoryWormAdapter())

    assert not home.exists()


def test_a_deeper_ancestor_collides_too() -> None:
    with pytest.raises(RestoreError, match="'a'"):
        _reject_member_path_collisions([_member("a", b"1"), _member("a/b/c.db", b"2")])


@pytest.mark.parametrize(
    "paths",
    [
        ["registries/a.db", "registries/b.db"],  # siblings
        ["registries/a.db", "registries/a.db"],  # a repeated path is not a collision
        ["reg", "registries/a.db"],  # a shared name prefix is not a parent
        ["capsules/run-1/capsule.yaml", "capsules/run-1/events.jsonl"],
    ],
)
def test_sets_create_backup_writes_are_accepted(paths: list[str]) -> None:
    _reject_member_path_collisions([_member(p, p.encode()) for p in paths])


def test_paths_in_different_origins_are_compared_separately() -> None:
    _reject_member_path_collisions(
        [_member("audit", b"1"), _member("audit/audit.jsonl", b"2", origin="audit")]
    )
