"""``nova verify`` of an export manifest reads the copy it was pointed at."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from export_blob.helpers import make_capsule
from novafabric.cli.main import app
from novafabric.evidence.signing import LocalSigner
from novafabric.export_blob.destinations import LocalDirDestination, blob_key
from novafabric.export_blob.models import MANIFEST_FILENAME
from novafabric.export_blob.service import (
    CapsuleSelection,
    VerifyStatus,
    export_batch,
    verify_export_manifest,
)


@pytest.fixture()
def original(capsule_root: Path, tmp_path: Path, signer: LocalSigner) -> Path:
    capsule = make_capsule(capsule_root, "run-a")
    out = tmp_path / "original"
    selection = CapsuleSelection([capsule], query=None, query_resolved_at="2026-07-14T00:00:00Z")
    export_batch(selection, LocalDirDestination(out, uri=str(out)), signer)
    return out


def _copy(original: Path) -> Path:
    return Path(shutil.copytree(original, original.parent / "copy"))


@pytest.mark.parametrize("remove_folder", [False, True], ids=["blobs", "objects-folder"])
def test_a_copy_without_its_blobs_does_not_pass(
    original: Path, public_pem: bytes, remove_folder: bool
) -> None:
    copy = _copy(original)
    if remove_folder:
        shutil.rmtree(copy / "objects")
    else:
        for blob in (copy / "objects").iterdir():
            blob.unlink()

    report = verify_export_manifest(copy / MANIFEST_FILENAME, public_pem)

    assert report.status is VerifyStatus.INCOMPLETE
    assert report.members_ok == 0
    assert report.read_from == str(copy)
    assert f"looked in {copy}" in report.problems[0]
    assert f"--dest {original}" in report.problems[-1]


def test_a_damaged_blob_in_a_copy_is_reported_without_a_dest_hint(
    original: Path, public_pem: bytes
) -> None:
    copy = _copy(original)
    blob = next((copy / "objects").iterdir())
    blob.write_bytes(blob.read_bytes()[:100])

    report = verify_export_manifest(copy / MANIFEST_FILENAME, public_pem)

    assert report.status is VerifyStatus.INCOMPLETE
    assert not any("--dest" in problem for problem in report.problems)


def test_an_intact_copy_passes_and_says_where_it_read(original: Path, public_pem: bytes) -> None:
    copy = _copy(original)
    shutil.rmtree(original)

    report = verify_export_manifest(copy / MANIFEST_FILENAME, public_pem)

    assert report.status is VerifyStatus.VALID, report.problems
    assert report.read_from == str(copy)
    assert report.linked is None


def test_a_relative_manifest_path_names_the_whole_folder(
    original: Path, public_pem: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(original)

    report = verify_export_manifest(Path(MANIFEST_FILENAME), public_pem)

    assert report.status is VerifyStatus.VALID, report.problems
    assert report.read_from == str(Path.cwd())


def test_a_linked_manifest_does_not_move_the_check(original: Path, public_pem: bytes) -> None:
    elsewhere = original.parent / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / MANIFEST_FILENAME).symlink_to(original / MANIFEST_FILENAME)

    report = verify_export_manifest(elsewhere / MANIFEST_FILENAME, public_pem)

    assert report.status is VerifyStatus.INCOMPLETE
    assert report.read_from == str(elsewhere)


@pytest.mark.parametrize("linked", ["objects", "blob"])
def test_blobs_reached_through_a_link_are_said(
    original: Path, public_pem: bytes, linked: str
) -> None:
    copy = _copy(original)
    name = next((copy / "objects").iterdir()).name
    if linked == "objects":
        shutil.rmtree(copy / "objects")
        (copy / "objects").symlink_to(original / "objects")
    else:
        (copy / "objects" / name).unlink()
        (copy / "objects" / name).symlink_to(original / "objects" / name)

    report = verify_export_manifest(copy / MANIFEST_FILENAME, public_pem)

    assert report.status is VerifyStatus.VALID, report.problems
    assert report.linked is not None and str(original) in report.linked


def test_an_empty_dest_is_not_read_as_no_dest(original: Path, public_pem: bytes) -> None:
    report = verify_export_manifest(original / MANIFEST_FILENAME, public_pem, dest_override="")

    assert report.status is VerifyStatus.INCOMPLETE
    assert "--dest is empty" in report.problems[0]
    assert report.read_from == ""


def test_cli_fails_the_emptied_copy_and_passes_the_named_original(
    original: Path, tmp_path: Path, signer: LocalSigner
) -> None:
    public = tmp_path / "pub.pem"
    public.write_bytes(signer.public_pem)
    copy = _copy(original)
    member = next((copy / "objects").iterdir())
    content_hash = "sha256:" + member.name
    (copy / blob_key(content_hash)).unlink()
    args = ["verify", str(copy / MANIFEST_FILENAME), "--public-key", str(public)]

    failed = CliRunner().invoke(app, args)
    named = CliRunner().invoke(app, [*args, "--dest", str(original)])

    assert failed.exit_code == 1, failed.output
    assert f"blobs read from: {copy}" in failed.output
    assert "INCOMPLETE" in failed.output
    assert named.exit_code == 0, named.output
    assert f"blobs read from: {original}" in named.output


def test_strict_refuses_a_copy_that_only_links_to_the_original(
    original: Path, tmp_path: Path, public_pem: bytes
) -> None:
    copy = _copy(original)
    shutil.rmtree(copy / "objects")
    (copy / "objects").symlink_to(original / "objects")
    key = tmp_path / "public.pem"
    key.write_bytes(public_pem)
    args = ["verify", str(copy / MANIFEST_FILENAME), "--public-key", str(key)]

    assert CliRunner().invoke(app, args).exit_code == 0
    strict = CliRunner().invoke(app, [*args, "--strict"])

    assert strict.exit_code == 1, strict.output
    assert "link to bytes" in strict.output
