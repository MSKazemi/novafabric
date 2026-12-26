"""A set's manifest is read up to a limit that grows with the set."""
from __future__ import annotations

import io
import tarfile
from collections.abc import Callable
from pathlib import Path

import pytest

from novafabric.backup import models
from novafabric.backup._archive import check_manifest_values, manifest_limits
from novafabric.backup.create import MANIFEST_DSSE_NAME, BackupCreateError, create_backup
from novafabric.backup.inventory import list_backup_sets
from novafabric.backup.restore import RestoreError
from novafabric.backup.restore_manifest import _read_listing
from novafabric.backup.verify import BackupVerifyError, read_manifest, verify_backup
from novafabric.registry.store import get_connection, init_schema

LIMIT = 64 * 1024 * 1024
VALUES = LIMIT // 8


def _set(path: Path, members: dict[str, bytes]) -> Path:
    with tarfile.open(path, "w:gz") as tar:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return path


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    conn = get_connection(home / "registry.db")
    init_schema(conn)
    conn.close()
    return home


@pytest.mark.parametrize(("manifest", "said"), [
    # Built in the test: a value here is held by every process that collects the suite.
    (lambda: b'{"a": 1}' + b" " * LIMIT, f"manifest.json is larger than {LIMIT} bytes"),
    (lambda: b"[" + b"0," * VALUES + b"0]", f"manifest.json holds more than {VALUES} JSON values"),
], ids=["bytes", "values"])
def test_a_manifest_over_a_limit_is_refused(
    tmp_path: Path, manifest: Callable[[], bytes], said: str
) -> None:
    archive = _set(tmp_path / "set.tar.gz", {"manifest.json": manifest()})
    for read in (read_manifest, verify_backup):
        with pytest.raises(BackupVerifyError, match=said):
            read(archive)
    archive.rename(tmp_path / "nova-backup-large.tar.gz")
    [listed], _truncated = list_backup_sets(tmp_path)
    assert not listed.ok
    assert said in (listed.error or "")


def test_an_envelope_over_its_limit_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    good = create_backup(tmp_path / "good.tar.gz", home=_home(tmp_path)).archive_path
    with tarfile.open(good, "r:gz") as tar:
        members = {m.name: tar.extractfile(m).read() for m in tar}  # type: ignore[union-attr]
    most = 1024 * 1024
    members[MANIFEST_DSSE_NAME] = b" " * (2 * most + 1)
    monkeypatch.setattr("novafabric.backup.verify.manifest_limits", lambda _: (most, most // 8))

    with pytest.raises(BackupVerifyError, match=f"larger than {2 * most} bytes"):
        verify_backup(_set(tmp_path / "set.tar.gz", members))


@pytest.mark.parametrize("folders", [0, 8], ids=["short-paths", "long-escaped-paths"])
def test_a_large_set_is_written_and_read_above_the_floor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, folders: int
) -> None:
    """Empty files with one content: the most manifest a set holds for its size."""
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    monkeypatch.setattr(models, "MANIFEST_BYTES_FLOOR", 1024)
    home = _home(tmp_path)
    outputs = home / "capsules" / "01HZ8T0A00YZ2K7N9DPBYK2W01" / "outputs"
    outputs = outputs.joinpath(*["é" * 120] * folders)
    outputs.mkdir(parents=True)
    for i in range(2000):
        (outputs / f"f{i:06d}").write_bytes(b"")

    archive = create_backup(tmp_path / "set.tar.gz", home=home).archive_path

    with tarfile.open(archive, "r:gz") as tar:
        size = tar.getmember("manifest.json").size
    assert 1024 < size < 200 * archive.stat().st_size
    assert verify_backup(archive).ok
    assert len(read_manifest(archive).members) > 2000
    archive.rename(tmp_path / "nova-backup-large.tar.gz")
    [listed], _truncated = list_backup_sets(tmp_path)
    assert listed.ok, listed.error


def test_the_limit_grows_with_the_set() -> None:
    assert manifest_limits(1024) == (LIMIT, VALUES)
    assert manifest_limits(1024**3) == (256 * 1024**3, 32 * 1024**3)


def test_marks_inside_strings_are_not_values() -> None:
    check_manifest_values(b'["' + b",[{" * 100 + b'"]', 10)
    with pytest.raises(ValueError, match="more than 10"):
        check_manifest_values(b"[" + b"0," * 20 + b"0]", 10)


@pytest.mark.parametrize("manifest", [
    b'{"members": [' + b",".join([b"{}"] * 100_000) + b'], "coverage": [{}, {}]}',
    b'{"members": [{' + b",".join(b'"k%d": 0' % i for i in range(100_000)) + b"}]}",
    b"{" + b",".join(b'"k%d": 0' % i for i in range(100_000)) + b"}",
], ids=["bad-members", "wide-member", "wide-manifest"])
def test_a_refusal_does_not_grow_with_the_manifest(tmp_path: Path, manifest: bytes) -> None:
    archive = _set(tmp_path / "nova-backup-bad.tar.gz", {"manifest.json": manifest})

    with pytest.raises(BackupVerifyError) as refused:
        read_manifest(archive)
    [listed], _truncated = list_backup_sets(tmp_path)

    assert len(str(refused.value)) < 4000
    assert not listed.ok and len(listed.error or "") < 4000


def test_create_writes_no_set_that_would_not_be_read(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("novafabric.backup.create.load_signing_profile", lambda: None)
    monkeypatch.setattr(models, "MANIFEST_BYTES_FLOOR", 1024)
    monkeypatch.setattr("novafabric.backup._archive.MANIFEST_BYTES_PER_ARCHIVE_BYTE", 1)
    home = _home(tmp_path)
    outputs = home / "capsules" / "01HZ8T0A00YZ2K7N9DPBYK2W01" / "outputs"
    outputs.mkdir(parents=True)
    for i in range(50):
        (outputs / (f"f{i}" + "\x01" * 40)).write_bytes(b"")
    target = tmp_path / "out" / "set.tar.gz"
    target.parent.mkdir()
    target.write_bytes(b"an earlier set")

    with pytest.raises(BackupCreateError, match="No set was written: manifest.json is") as refused:
        create_backup(target, home=home)

    assert "longest name begins 'capsules/" in str(refused.value)
    assert "\x01" not in str(refused.value)  # printed escaped, never to the terminal
    assert target.read_bytes() == b"an earlier set"
    assert list(target.parent.iterdir()) == [target]


@pytest.mark.parametrize(("listing", "said"), [
    (b"{" + b",".join(b'"k%d": 0' % i for i in range(1500)) + b"}", "more than 1000 keys"),
    (b"[" + b"0," * 3000 + b"0]", "holds more than 2048 JSON values"),
    (b" " * (16 * 1024 + 1), "is larger than 16384 bytes"),
    (b'{"tenants": [' + b",".join([b"{}"] * 500) + b"]}", "not a valid object-store listing"),
], ids=["keys", "values", "bytes", "bad-rows"])
def test_an_object_store_listing_is_read_within_limits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, listing: bytes, said: str
) -> None:
    monkeypatch.setattr(
        "novafabric.backup.restore_manifest.manifest_limits", lambda _: (16 * 1024, 2048)
    )
    archive = _set(tmp_path / "set.tar.gz", {"object_store_manifest.json": listing})

    with pytest.raises(RestoreError, match=said) as refused:
        _read_listing(archive)

    assert len(str(refused.value)) < 4000
