"""The headers of a backup set are bounded before ``tarfile`` reads them into memory.

``tarfile`` reads an extended header whole before it yields the entry behind it, and it
parses a chain of them recursively. A set is looked at before its signature is checked, so
both happened for any file that somebody put in the backup folder.

Every entry of a real set has such a header (its modification time has a fraction), so the
bound on all of them together grows with the archive: a big set must stay restorable.
"""

from __future__ import annotations

import gzip
import os
import sqlite3
import tarfile
from pathlib import Path

import pytest

from novafabric import _bounded_tar
from novafabric.backup._archive import open_set
from novafabric.backup.create import create_backup
from novafabric.backup.inventory import list_backup_sets
from novafabric.backup.restore import RestoreError, restore_backup
from novafabric.backup.verify import BackupVerifyError, read_manifest, verify_backup

END = b"\0" * (2 * tarfile.BLOCKSIZE)


def _header(kind: bytes, size: int) -> bytes:
    """One header block that announces *size* bytes. The bytes themselves are not there."""
    info = tarfile.TarInfo("x")
    info.type = kind
    info.size = size
    return info.tobuf(format=tarfile.GNU_FORMAT)


def _pax(name: str, comment: str) -> bytes:
    info = tarfile.TarInfo(name)
    info.pax_headers = {"comment": comment}
    return info.tobuf(format=tarfile.PAX_FORMAT)


#: What stands in the archive, and what the refusal says.
HOSTILE = {
    "pax header": (
        _header(tarfile.XHDTYPE, _bounded_tar.MAX_EXTENDED_HEADER_BYTES + 1),
        "extended tar header",
    ),
    "GNU long name": (
        _header(tarfile.GNUTYPE_LONGNAME, _bounded_tar.MAX_EXTENDED_HEADER_BYTES + 1),
        "extended tar header",
    ),
    "sparse": (_header(tarfile.GNUTYPE_SPARSE, 0), "sparse"),
    # Each one alone, without the entry it describes.
    "chain": (_pax("x", "c")[: -tarfile.BLOCKSIZE] * 3000 + _pax("x", "c"), "too many"),
}


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit" / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_CAPSULE_DIR", raising=False)
    monkeypatch.delenv("NOVAFABRIC_SEAL_DB_PATH", raising=False)


def _set(tmp_path: Path, raw: bytes) -> Path:
    path = tmp_path / "nova-backup-X.tar.gz"
    path.write_bytes(gzip.compress(raw + END))
    return path


@pytest.mark.parametrize("form", sorted(HOSTILE))
def test_every_reader_refuses_the_header(form: str, tmp_path: Path) -> None:
    raw, reason = HOSTILE[form]
    path = _set(tmp_path, raw)

    with pytest.raises(BackupVerifyError, match=reason):
        verify_backup(path)
    with pytest.raises(BackupVerifyError, match=reason):
        read_manifest(path)
    [row], _ = list_backup_sets(tmp_path)
    assert row.ok is False
    assert row.error is not None and reason in row.error
    target = tmp_path / "restored"
    with pytest.raises(RestoreError, match=reason):
        restore_backup(path, home=target, audit_log_path=tmp_path / "audit" / "audit.jsonl")
    assert not target.exists()


def test_a_header_behind_the_first_entry_is_refused_too(tmp_path: Path) -> None:
    raw, reason = HOSTILE["pax header"]
    with pytest.raises(BackupVerifyError, match=reason):
        verify_backup(_set(tmp_path, tarfile.TarInfo("first").tobuf() + raw))


def test_the_total_grows_with_the_archive(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_bounded_tar, "MAX_TOTAL_EXTENDED_HEADER_BYTES", 10_000)
    monkeypatch.setattr(_bounded_tar, "HEADER_BYTES_PER_ARCHIVE_BYTE", 4)
    entries = 100

    def archive(comments: list[str]) -> Path:
        return _set(tmp_path, b"".join(_pax(f"f{i}", c) for i, c in enumerate(comments)))

    # The headers hold the same number of bytes; only what they compress to differs.
    with open_set(archive([os.urandom(400).hex() for _ in range(entries)])) as tar:
        assert len(tar.getmembers()) == entries
    with open_set(archive(["c" * 800] * entries)) as tar:
        with pytest.raises(_bounded_tar.TarHeaderError, match="together exceed"):
            tar.getmembers()


def test_the_total_is_exactly_the_ratio(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(_bounded_tar, "MAX_TOTAL_EXTENDED_HEADER_BYTES", 0)
    ratio = _bounded_tar.HEADER_BYTES_PER_ARCHIVE_BYTE
    # The body of the header is one record, "<length> comment=<text>\n": its length is
    # chosen so that the total is what an archive of ten bytes may hold.
    total = 10 * ratio
    entry = _pax("x", "c" * (total - len(f"{total} comment=\n")))
    path = _set(tmp_path, entry)

    def read(archive_bytes: int) -> None:
        tarinfo = _bounded_tar.bounded_tarinfo(archive_bytes=archive_bytes)
        with tarfile.open(path, "r:gz", tarinfo=tarinfo) as tar:
            assert len(tar.getmembers()) == 1

    read(10)
    with pytest.raises(tarfile.TarError, match=f"together exceed {9 * ratio} bytes"):
        read(9)


def test_a_set_of_equal_files_with_very_long_paths_is_restorable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The paths repeat and compress well, so the headers are large for the size of the file."""
    # Else a set this small is below the limit whatever its headers hold.
    monkeypatch.setattr(_bounded_tar, "MAX_TOTAL_EXTENDED_HEADER_BYTES", 0)
    home = tmp_path / "home"
    outputs = home / "capsules" / "run-1" / "outputs"
    for letter in "abcdefghij":
        outputs = outputs / (letter * 240)
    outputs.mkdir(parents=True)
    for i in range(1000):
        (outputs / f"{i}.txt").write_text("same")
    conn = sqlite3.connect(home / "registry.db")
    conn.executescript("CREATE TABLE schema_version (version INTEGER PRIMARY KEY);")
    conn.close()
    archive = create_backup(
        tmp_path / "set.tar.gz", home=home, audit_log_path=tmp_path / "none.jsonl"
    ).archive_path

    with open_set(archive) as tar:
        paths = sum(len(info.name) for info in tar.getmembers())
    assert paths > 32 * archive.stat().st_size, "the set no longer shows why the ratio is high"
    assert verify_backup(archive).ok is True
    target = tmp_path / "restored"
    restore_backup(archive, home=target, audit_log_path=tmp_path / "audit" / "audit.jsonl")
    assert len(list((target / outputs.relative_to(home)).iterdir())) == 1000


def test_a_real_set_with_long_names_still_verifies(tmp_path: Path) -> None:
    home = tmp_path / "home"
    outputs = home / "capsules" / "run-1" / "outputs" / ("d" * 120)
    outputs.mkdir(parents=True)
    for i in range(50):
        (outputs / f"é-{i}.txt").write_text(str(i))
    conn = sqlite3.connect(home / "registry.db")
    conn.executescript("CREATE TABLE schema_version (version INTEGER PRIMARY KEY);")
    conn.close()
    archive = create_backup(
        tmp_path / "set.tar.gz", home=home, audit_log_path=tmp_path / "none.jsonl"
    ).archive_path

    with open_set(archive) as tar:
        # Why the total has to grow: no entry comes without an extended header.
        assert all(info.pax_headers for info in tar.getmembers())
    assert verify_backup(archive).ok is True
