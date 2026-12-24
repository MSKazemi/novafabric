"""``create_backup`` writes its archive whole, or not at all.

The archive used to be streamed straight into the target path. A failure part-way
(a member refused by the deny-filter, a full disk, a crash) left a truncated
``nova-backup-*.tar.gz`` behind; its ``manifest.json``, written first, still read
as a complete set, so the dashboard inventory listed it. A failed create also
truncated any earlier set already at that path. The archive is now built in a
hidden ``.partial`` file and renamed into place only once complete.
"""

from __future__ import annotations

import json
import os
import sqlite3
import stat
import tarfile
from pathlib import Path

import pytest

from novafabric.backup.create import (
    MANIFEST_NAME,
    BackupCreateError,
    _write_archive,
    create_backup,
)
from novafabric.backup.inventory import list_backup_sets
from novafabric.backup.models import BackupMember
from novafabric.backup.verify import verify_backup


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit" / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.delenv("NOVAFABRIC_SEAL_DB_PATH", raising=False)


def _stage(tmp_path: Path, files: dict[str, bytes]) -> tuple[Path, Path, list[BackupMember]]:
    stage = tmp_path / "stage"
    stage.mkdir()
    members = []
    for rel, data in files.items():
        dst = stage / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(data)
        members.append(
            BackupMember(path=rel, sha256="0" * 64, size_bytes=len(data), kind="blob")
        )
    manifest = stage / MANIFEST_NAME
    manifest.write_text(json.dumps({"set_id": "X"}), encoding="utf-8")
    return stage, manifest, members


def _leftovers(directory: Path) -> list[str]:
    return sorted(p.name for p in directory.iterdir() if p.name.endswith(".partial"))


def test_a_refused_member_leaves_no_archive_and_no_partial(tmp_path: Path) -> None:
    stage, manifest, members = _stage(
        tmp_path, {"capsules/run/a.txt": b"a", "capsules/run/keys/id.pem": b"secret"}
    )
    out_dir = tmp_path / "out"
    out_dir.mkdir()
    archive = out_dir / "nova-backup-01TEST.tar.gz"

    with pytest.raises(BackupCreateError, match="excluded path"):
        _write_archive(archive, manifest, None, members, stage)

    assert not archive.exists()
    assert _leftovers(out_dir) == []
    assert list_backup_sets(out_dir) == ([], False)


def test_a_failed_write_keeps_the_earlier_set_at_that_path(tmp_path: Path) -> None:
    stage, manifest, members = _stage(tmp_path, {"capsules/run/a.txt": b"a"})
    (stage / "capsules/run/a.txt").unlink()  # tar.add now fails with an OSError
    archive = tmp_path / "nightly.tar.gz"
    archive.write_bytes(b"EARLIER GOOD SET")

    with pytest.raises(BackupCreateError, match="Cannot write backup archive"):
        _write_archive(archive, manifest, None, members, stage)

    assert archive.read_bytes() == b"EARLIER GOOD SET"
    assert _leftovers(tmp_path) == []


def test_a_successful_write_is_complete_and_leaves_no_partial(tmp_path: Path) -> None:
    stage, manifest, members = _stage(tmp_path, {"capsules/run/a.txt": b"abc"})
    archive = tmp_path / "set.tar.gz"
    archive.write_bytes(b"old")  # replaced, not appended to

    _write_archive(archive, manifest, None, members, stage)

    with tarfile.open(archive, "r:gz") as tar:
        assert sorted(tar.getnames()) == sorted([MANIFEST_NAME, "capsules/run/a.txt"])
    assert _leftovers(tmp_path) == []


@pytest.mark.parametrize("earlier", [None, b"old"])
def test_the_archive_is_readable_by_the_owner_only(
    tmp_path: Path, earlier: bytes | None
) -> None:
    stage, manifest, members = _stage(tmp_path, {"capsules/run/a.txt": b"abc"})
    archive = tmp_path / "set.tar.gz"
    if earlier is not None:
        archive.write_bytes(earlier)
        archive.chmod(0o644)
    previous = os.umask(0o000)
    try:
        _write_archive(archive, manifest, None, members, stage)
    finally:
        os.umask(previous)

    assert stat.S_IMODE(archive.stat().st_mode) == 0o600


def test_create_backup_round_trip_still_verifies(tmp_path: Path) -> None:
    home = tmp_path / "home"
    (home / "capsules" / "run-1").mkdir(parents=True)
    (home / "capsules" / "run-1" / "capsule.yaml").write_text("id: run-1\n", encoding="utf-8")
    conn = sqlite3.connect(home / "registry.db")
    conn.executescript("CREATE TABLE schema_version (version INTEGER PRIMARY KEY);")
    conn.close()
    out_dir = tmp_path / "sets"
    out_dir.mkdir()

    result = create_backup(out_dir, home=home, audit_log_path=tmp_path / "none.jsonl")

    assert verify_backup(result.archive_path).ok is True
    assert _leftovers(out_dir) == []
    summaries, _ = list_backup_sets(out_dir)
    assert [s.set_id for s in summaries] == [result.manifest.set_id]
