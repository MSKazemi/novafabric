"""``nova backup verify`` passes only a set whose archive is what its manifest lists.

A set with no members had nothing to check, and a file added to the archive (or a
second entry under a listed name) was never hashed. Both verified ok.
"""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
from pathlib import Path

from novafabric.backup.models import BackupManifest, BackupMember
from novafabric.backup.verify import verify_backup

DATA = b"run_id: r\n"
LISTED = "capsules/r/capsule.yaml"


def _set(path: Path, *, listed: bool = True, extra: tuple[str, ...] = ()) -> Path:
    members = (
        [
            BackupMember(
                path=LISTED,
                sha256=hashlib.sha256(DATA).hexdigest(),
                size_bytes=len(DATA),
                kind="blob",
            )
        ]
        if listed
        else []
    )
    manifest = BackupManifest(
        set_id="01HZZZZZZZZZZZZZZZZZZZZZZZ",
        created_at="2026-12-23T00:00:00+00:00",
        nova_version="0.0.0-test",
        members=members,
    )
    files = [("manifest.json", json.dumps(manifest.model_dump(mode="json")).encode())]
    files += [(name, b"added\n") for name in extra]
    if listed:
        files.append((LISTED, DATA))  # last, so a repeated name still hashes clean
    with tarfile.open(path, "w:gz") as tar:
        for name, data in files:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return path


def test_a_set_that_lists_no_members_does_not_verify(tmp_path: Path) -> None:
    assert verify_backup(_set(tmp_path / "good.tar.gz")).ok is True

    result = verify_backup(_set(tmp_path / "empty.tar.gz", listed=False))

    assert result.ok is False
    assert any("lists no members" in e for e in result.errors)


def test_a_file_the_manifest_does_not_list_fails_verification(tmp_path: Path) -> None:
    for name in ("capsules/r/added.txt", LISTED, "manifest.json.bak"):
        result = verify_backup(_set(tmp_path / "bad.tar.gz", extra=(name,)))

        assert result.ok is False, name
        assert any("never verified" in e and name in e for e in result.errors)
