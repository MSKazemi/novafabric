"""A manifest-only restore refuses unsafe members before it writes anything (A72).

The local restore refuses an absolute or traversal member path, a key path, and
a link or device entry before the home is touched. The manifest-only restore did
not: a crafted path reached ``_prepare_home``, which moves ``home / parts[0]``
aside, and failed there with a shutil traceback. It also read the object-store
listing whether or not the manifest listed it (an unlisted listing is never
hash-checked), and a malformed listing escaped as a traceback.
"""

from __future__ import annotations

import hashlib
import io
import json
import tarfile
from pathlib import Path

import pytest

from novafabric.backup.models import PROFILE_MANIFEST_ONLY, BackupManifest, BackupMember
from novafabric.backup.object_store_manifest import OBJECT_STORE_MANIFEST_NAME
from novafabric.backup.restore import RestoreError
from novafabric.backup.restore_manifest import restore_manifest_backup
from novafabric.object_capsule_store.backend_router import InMemoryWormAdapter

LISTING = b'{"generated_at": "x"}'  # never parsed in the refusal tests


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit" / "audit.jsonl"))


def _member(path: str, data: bytes, kind: str = "config") -> BackupMember:
    return BackupMember(
        path=path,
        sha256=hashlib.sha256(data).hexdigest(),
        size_bytes=len(data),
        kind=kind,  # type: ignore[arg-type]
    )


def _crafted_set(
    tmp_path: Path,
    members: list[BackupMember],
    files: dict[str, bytes],
    links: dict[str, str] | None = None,
) -> Path:
    manifest = BackupManifest(
        set_id="01HZZZZZZZZZZZZZZZZZZZZZZZ",
        created_at="2026-12-11T00:00:00+00:00",
        nova_version="0.0.0-test",
        profile=PROFILE_MANIFEST_ONLY,
        members=members,
    )
    raw_manifest = json.dumps(manifest.model_dump(mode="json")).encode()
    archive = tmp_path / "crafted.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        for name, data in {"manifest.json": raw_manifest, **files}.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
        for name, target in (links or {}).items():
            link = tarfile.TarInfo(name)
            link.type = tarfile.SYMTYPE
            link.linkname = target
            tar.addfile(link)
    return archive


def _restore(archive: Path, home: Path) -> None:
    restore_manifest_backup(archive, home=home, adapter=InMemoryWormAdapter())


def test_a_traversal_member_is_refused_before_the_home_is_touched(tmp_path: Path) -> None:
    payload = b"evil"
    archive = _crafted_set(
        tmp_path,
        [_member(OBJECT_STORE_MANIFEST_NAME, LISTING, "object_manifest"),
         _member("../escape.txt", payload)],
        {OBJECT_STORE_MANIFEST_NAME: LISTING, "../escape.txt": payload},
    )
    home = tmp_path / "restored"

    with pytest.raises(RestoreError, match="traversal"):
        _restore(archive, home)

    assert not home.exists()
    assert not (tmp_path / "escape.txt").exists()


def test_a_link_member_is_refused_before_the_home_is_touched(tmp_path: Path) -> None:
    # The link resolves to the listing's bytes, so the digest check passes.
    archive = _crafted_set(
        tmp_path,
        [_member(OBJECT_STORE_MANIFEST_NAME, LISTING, "object_manifest"),
         _member("config.redacted.yaml", LISTING)],
        {OBJECT_STORE_MANIFEST_NAME: LISTING},
        links={"config.redacted.yaml": OBJECT_STORE_MANIFEST_NAME},
    )
    home = tmp_path / "restored"

    with pytest.raises(RestoreError, match="not a regular file"):
        _restore(archive, home)

    assert not home.exists()


def test_an_unlisted_listing_is_refused(tmp_path: Path) -> None:
    config = b"telemetry: false\n"
    archive = _crafted_set(
        tmp_path,
        [_member("config.redacted.yaml", config)],
        {"config.redacted.yaml": config, OBJECT_STORE_MANIFEST_NAME: LISTING},
    )
    home = tmp_path / "restored"

    with pytest.raises(RestoreError, match="never verified"):
        _restore(archive, home)

    assert not home.exists()


@pytest.mark.parametrize(
    "listing",
    [b"{not json", b'{"note": "caf\xe9"}', b"[1, 2]", b'{"generated_at": "x"}'],
    ids=["not-json", "not-utf8", "not-object", "missing-fields"],
)
def test_a_malformed_listing_is_a_named_restore_error(tmp_path: Path, listing: bytes) -> None:
    archive = _crafted_set(
        tmp_path,
        [_member(OBJECT_STORE_MANIFEST_NAME, listing, "object_manifest")],
        {OBJECT_STORE_MANIFEST_NAME: listing},
    )
    home = tmp_path / "restored"

    with pytest.raises(RestoreError, match="not a valid object-store listing"):
        _restore(archive, home)

    assert not home.exists()
