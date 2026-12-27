"""A file name that export accepts must verify and import again."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from import_blob.helpers import (
    crafted_tar,
    export_capsules,
    make_capsule,
    manifest_path,
    write_signed_export,
)
from novafabric.evidence.signing import LocalSigner
from novafabric.export_blob.service import VerifyStatus, verify_export_manifest
from novafabric.import_blob import UnpackError, safe_extract_tar
from novafabric.import_blob.service import import_batch

NAMES = ["report-12:30:00.txt", "a\\b.txt", "C:", "\\leading", "a\\..\\b"]


@pytest.mark.skipif(os.name == "nt", reason="Windows cannot hold these file names")
def test_export_verify_and_import_agree(
    source_root: Path,
    store_root: Path,
    tmp_path: Path,
    signer: LocalSigner,
    public_pem: bytes,
    receipts_dir: Path,
    audit_path: Path,
    registry_db: Path,
) -> None:
    capsule = make_capsule(source_root, "run-a")
    for name in NAMES:
        (capsule / "outputs" / name).write_text(name)
    (capsule / "\\at-the-root").write_text("root")
    export = export_capsules([capsule], tmp_path / "export", signer)

    report = verify_export_manifest(manifest_path(export), public_pem)
    outcome = import_batch(
        export,
        capsule_root=store_root,
        public_key_pem=public_pem,
        receipts_dir=receipts_dir,
        audit_log_path=audit_path,
        db_path=registry_db,
    )

    assert report.status is VerifyStatus.VALID, report.problems
    assert report.notes == []
    assert outcome.exit_code == 0, outcome.receipt
    imported = store_root / "run-a"
    assert {p.name for p in (imported / "outputs").iterdir()} == {*NAMES, "stdout.txt"}
    assert (imported / "outputs" / "a\\b.txt").read_text() == "a\\b.txt"
    assert (imported / "\\at-the-root").read_text() == "root"


@pytest.mark.parametrize("name", ["outputs/report-12:30:00.txt", "outputs/a\\b", "C:/evil"])
def test_windows_refuses_what_it_reads_as_a_path(
    name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("novafabric._safe_path._windows_host", lambda: True)

    with pytest.raises(UnpackError, match="Linux or macOS"):
        safe_extract_tar(crafted_tar([(name, b"d")]), tmp_path / "out")


@pytest.mark.parametrize("name", ["../x", "outputs/../../x", "/etc/x"])
def test_traversal_and_absolute_names_stay_refused(name: str, tmp_path: Path) -> None:
    with pytest.raises(UnpackError):
        safe_extract_tar(crafted_tar([(name, b"d")]), tmp_path / "out")


@pytest.mark.skipif(os.name == "nt", reason="a backslash is a separator on Windows")
def test_a_backslash_name_cannot_leave_the_target(tmp_path: Path) -> None:
    out = tmp_path / "out"

    safe_extract_tar(crafted_tar([("..\\escape", b"d")]), out)

    assert (out / "..\\escape").read_bytes() == b"d"
    assert not (tmp_path / "escape").exists()


@pytest.mark.skipif(os.name == "nt", reason="Windows cannot hold these file names")
def test_a_signed_member_with_such_a_name_imports(
    store_root: Path,
    tmp_path: Path,
    signer: LocalSigner,
    public_pem: bytes,
    receipts_dir: Path,
    audit_path: Path,
    registry_db: Path,
) -> None:
    blob = crafted_tar(
        [("capsule.yaml", b"run_id: run-z\n"), ("outputs/at:noon", b"d")]
    )
    export = write_signed_export(tmp_path / "export", {"run-z": blob}, signer)

    outcome = import_batch(
        export,
        capsule_root=store_root,
        public_key_pem=public_pem,
        receipts_dir=receipts_dir,
        audit_log_path=audit_path,
        db_path=registry_db,
    )

    assert outcome.exit_code == 0, outcome.receipt
    assert (store_root / "run-z" / "outputs" / "at:noon").read_bytes() == b"d"
