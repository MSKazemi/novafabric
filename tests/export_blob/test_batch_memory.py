"""A batch holds one packed member at a time, and stays all-or-nothing while it does."""

from __future__ import annotations

import random
import tracemalloc
from pathlib import Path

import pytest

from export_blob.helpers import make_capsule
from novafabric.evidence.signing import LocalSigner
from novafabric.export_blob.destinations import LocalDirDestination
from novafabric.export_blob.models import MANIFEST_FILENAME
from novafabric.export_blob.packing import CapsulePackError, pack_capsule
from novafabric.export_blob.service import (
    CapsuleSelection,
    ExportResult,
    UnsafeSkipsExportError,
    VerifyStatus,
    export_batch,
    verify_export_manifest,
)
from novafabric.object_capsule_store.cas import compute_sha256

_MIB = 1024 * 1024


def _export(capsules: list[Path], dest: LocalDirDestination, signer: LocalSigner) -> ExportResult:
    selection = CapsuleSelection(capsules, query=None, query_resolved_at="2026-07-14T00:00:00Z")
    return export_batch(selection, dest, signer)


def _capsules(root: Path, count: int) -> list[Path]:
    return [make_capsule(root, f"run-{i}", content=f"content {i}") for i in range(count)]


def _files(dest: Path) -> list[Path]:
    return [p for p in dest.rglob("*") if p.is_file()]


def _assert_blobs_match_their_names(dest: Path) -> None:
    for blob in (dest / "objects").iterdir():
        assert compute_sha256(blob.read_bytes()) == blob.name


class _ActsAfterFirstPut(LocalDirDestination):
    """Runs *act* once, when the first blob has been written."""

    def __init__(self, root: Path, act) -> None:  # type: ignore[no-untyped-def]
        super().__init__(root, uri=str(root))
        self._act = act

    def put_blob(self, content_hash: str, data: bytes, *, worm: bool = False) -> None:
        super().put_blob(content_hash, data, worm=worm)
        act, self._act = self._act, None
        if act is not None:
            act()


def test_peak_memory_does_not_grow_with_the_batch(tmp_path: Path, signer: LocalSigner) -> None:
    root = tmp_path / "capsules"
    root.mkdir()
    capsules = _capsules(root, 8)
    for seed, capsule in enumerate(capsules):
        (capsule / "outputs" / "stdout.txt").write_bytes(random.Random(seed).randbytes(_MIB))

    def peak(batch: list[Path], name: str) -> int:
        dest = LocalDirDestination(tmp_path / name)
        tracemalloc.start()
        try:
            _export(batch, dest, signer)
            return tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()

    _export(capsules[:1], LocalDirDestination(tmp_path / "warm-up"), signer)  # first-use imports
    small = peak(capsules[:2], "small")
    large = peak(capsules, "large")
    # Holding every member would add 6 MiB here.
    assert large - small < 2 * _MIB


def test_written_blobs_are_the_packed_bytes(tmp_path: Path, signer: LocalSigner) -> None:
    root = tmp_path / "capsules"
    root.mkdir()
    capsules = _capsules(root, 3)
    dest = LocalDirDestination(tmp_path / "out")

    result = _export(capsules, dest, signer)

    packed = {"sha256:" + compute_sha256(data): data for data in map(pack_capsule, capsules)}
    assert {m.content_hash: m.size for m in result.manifest.members} == {
        content_hash: len(data) for content_hash, data in packed.items()
    }
    for content_hash, data in packed.items():
        assert dest.get_blob(content_hash) == data


def test_refusal_in_the_middle_of_a_batch_writes_nothing(
    tmp_path: Path, signer: LocalSigner
) -> None:
    root = tmp_path / "capsules"
    root.mkdir()
    capsules = _capsules(root, 3)
    (capsules[1] / "redaction-proof.json").write_text('{"unsafe_skips": [{"file": "x"}]}')
    dest = tmp_path / "out"

    with pytest.raises(UnsafeSkipsExportError):
        _export(capsules, LocalDirDestination(dest), signer)

    assert _files(dest) == []


def test_capsule_that_changes_mid_batch_leaves_no_manifest_and_resumes(
    tmp_path: Path, signer: LocalSigner, public_pem: bytes
) -> None:
    root = tmp_path / "capsules"
    root.mkdir()
    capsules = _capsules(root, 3)
    dest = tmp_path / "out"

    def change_every_capsule() -> None:
        for capsule in capsules:
            (capsule / "outputs" / "stdout.txt").write_text("changed")

    with pytest.raises(CapsulePackError, match="changed while the batch was being exported"):
        _export(capsules, _ActsAfterFirstPut(dest, change_every_capsule), signer)

    assert not (dest / MANIFEST_FILENAME).exists()
    _assert_blobs_match_their_names(dest)

    result = _export(capsules, LocalDirDestination(dest), signer)
    assert result.manifest.count == 3
    report = verify_export_manifest(dest / MANIFEST_FILENAME, public_pem)
    assert report.status is VerifyStatus.VALID


def test_capsule_that_cannot_be_packed_again_keeps_the_earlier_manifest(
    tmp_path: Path, signer: LocalSigner
) -> None:
    root = tmp_path / "capsules"
    root.mkdir()
    earlier = make_capsule(root, "run-earlier", content="earlier")
    capsules = _capsules(root, 3)
    dest = tmp_path / "out"
    _export([earlier], LocalDirDestination(dest), signer)
    manifest_before = (dest / MANIFEST_FILENAME).read_bytes()

    def plant_a_link_in_every_capsule() -> None:
        for capsule in capsules:
            (capsule / "outputs" / "link").symlink_to(tmp_path / "keys")

    with pytest.raises(CapsulePackError, match="changed while the batch was being exported"):
        _export(capsules, _ActsAfterFirstPut(dest, plant_a_link_in_every_capsule), signer)

    assert (dest / MANIFEST_FILENAME).read_bytes() == manifest_before
    _assert_blobs_match_their_names(dest)
