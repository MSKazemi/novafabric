"""An export never writes somewhere else than named, or drops an earlier batch's manifest."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from export_blob.helpers import make_capsule
from novafabric.export_blob.destinations import (
    DestinationError,
    LocalDirDestination,
    resolve_destination,
)
from novafabric.export_blob.models import MANIFEST_FILENAME
from novafabric.export_blob.service import (
    CapsuleSelection,
    VerifyStatus,
    export_batch,
    verify_export_manifest,
)


@pytest.mark.parametrize(
    "dest", ["gs://b/x", "S3://b/x", "az://c/x", "abfs://c/x", "https://host/x"]
)
def test_an_unsupported_scheme_is_refused_not_written_locally(dest: str) -> None:
    with pytest.raises(DestinationError, match="not a supported destination"):
        resolve_destination(dest)


@pytest.mark.parametrize("dest", ["out", "/abs/out", "./gs:/b", "C:/out"])
def test_a_path_is_still_a_local_directory(dest: str) -> None:
    assert isinstance(resolve_destination(dest), LocalDirDestination)


def _export(dirs: list[Path], out: Path, signer: object) -> None:
    export_batch(CapsuleSelection(dirs, None, "x"), LocalDirDestination(out), signer)


def test_a_different_batch_keeps_the_earlier_manifest(
    tmp_path: Path, capsule_root: Path, signer, public_pem: bytes
) -> None:
    a, b = make_capsule(capsule_root, "a"), make_capsule(capsule_root, "b", content="b")
    out = tmp_path / "out"
    _export([a], out, signer)
    first = (out / MANIFEST_FILENAME).read_bytes()
    _export([b], out, signer)

    (kept,) = out.glob("export-manifest.*.json")
    assert kept.read_bytes() == first
    assert verify_export_manifest(kept, public_pem).status is VerifyStatus.VALID
    current = json.loads((out / MANIFEST_FILENAME).read_text())
    assert [m["capsule_id"] for m in current["members"]] == ["b"]


def test_a_rerun_or_grown_batch_keeps_no_copy(
    tmp_path: Path, capsule_root: Path, signer
) -> None:
    a, b = make_capsule(capsule_root, "a"), make_capsule(capsule_root, "b", content="b")
    out = tmp_path / "out"
    _export([a], out, signer)
    _export([a], out, signer)
    _export([a, b], out, signer)
    assert list(out.glob("export-manifest.*.json")) == []


def test_a_linked_manifest_is_not_copied_aside(
    tmp_path: Path, capsule_root: Path, signer
) -> None:
    out = tmp_path / "out"
    out.mkdir()
    (tmp_path / "private").write_text("not a manifest")
    (out / MANIFEST_FILENAME).symlink_to(tmp_path / "private")
    _export([make_capsule(capsule_root, "a")], out, signer)
    assert list(out.glob("export-manifest.*.json")) == []
