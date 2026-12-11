"""An archive member that cannot be written is a refusal, not a traceback.

``safe_extract_tar`` raised only :class:`UnpackError` for names and types it
refuses, but an ``OSError`` from writing a member escaped as-is: a file ``a``
followed by ``a/b`` (``FileExistsError`` creating the parent), a directory ``a``
followed by a file ``a`` (``IsADirectoryError``), or a full disk. The importer
catches only ``UnpackError`` while staging a member, so such a member crashed
``nova import`` with a traceback, after verification, with no receipt and no
audit entry. It is now an ``UnpackError``: the member is recorded as failed.
"""

from __future__ import annotations

import tarfile
from pathlib import Path

import pytest

from import_blob.helpers import crafted_tar, make_capsule, write_signed_export
from novafabric.evidence.signing import LocalSigner
from novafabric.export_blob.packing import pack_capsule
from novafabric.import_blob.service import import_batch
from novafabric.import_blob.unpack import UnpackError, safe_extract_tar


def _dir(name: str) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name=name)
    info.type = tarfile.DIRTYPE
    info.mode = 0o755
    return info


class TestClashingMembers:
    def test_file_then_child_of_that_file_is_refused(self, tmp_path: Path) -> None:
        data = crafted_tar([("outputs", b"a file"), ("outputs/x.txt", b"child")])
        with pytest.raises(UnpackError, match=r"cannot extract member 'outputs/x\.txt'"):
            safe_extract_tar(data, tmp_path / "out")

    def test_file_then_directory_of_the_same_name_is_refused(self, tmp_path: Path) -> None:
        data = crafted_tar([("outputs", b"a file"), _dir("outputs")])
        with pytest.raises(UnpackError, match="cannot extract member 'outputs'"):
            safe_extract_tar(data, tmp_path / "out")

    def test_directory_then_file_of_the_same_name_is_refused(self, tmp_path: Path) -> None:
        data = crafted_tar([_dir("outputs"), ("outputs", b"a file")])
        with pytest.raises(UnpackError, match="cannot extract member 'outputs'"):
            safe_extract_tar(data, tmp_path / "out")

    def test_the_error_is_not_an_oserror(self, tmp_path: Path) -> None:
        data = crafted_tar([("a", b"1"), ("a/b", b"2")])
        with pytest.raises(UnpackError) as info:
            safe_extract_tar(data, tmp_path / "out")
        assert not isinstance(info.value, OSError)
        assert isinstance(info.value.__cause__, OSError)

    def test_a_directory_listed_twice_still_extracts(self, tmp_path: Path) -> None:
        data = crafted_tar([_dir("outputs"), _dir("outputs"), ("outputs/x.txt", b"hello")])
        assert safe_extract_tar(data, tmp_path / "out") == 1
        assert (tmp_path / "out" / "outputs" / "x.txt").read_bytes() == b"hello"


class TestImportRecordsTheMemberAsFailed:
    def test_clashing_member_fails_with_a_receipt_and_good_members_import(
        self,
        source_root: Path,
        tmp_path: Path,
        store_root: Path,
        signer: LocalSigner,
        public_pem: bytes,
        receipts_dir: Path,
        audit_path: Path,
        registry_db: Path,
    ) -> None:
        good = make_capsule(source_root, "run-good", content="ok")
        clash = crafted_tar(
            [
                ("capsule.yaml", b"run_id: clash\n"),
                ("outputs", b"a file"),
                ("outputs/stdout.txt", b"child"),
            ]
        )
        export_dir = write_signed_export(
            tmp_path / "export", {"run-good": pack_capsule(good), "clash": clash}, signer
        )
        outcome = import_batch(
            export_dir,
            capsule_root=store_root,
            public_key_pem=public_pem,
            receipts_dir=receipts_dir,
            audit_log_path=audit_path,
            db_path=registry_db,
        )
        assert outcome.exit_code == 6
        actions = {m.capsule_id: m.action for m in outcome.receipt.members}
        assert actions == {"run-good": "imported", "clash": "failed"}
        detail = next(m.detail for m in outcome.receipt.members if m.capsule_id == "clash")
        assert "cannot extract member" in str(detail)
        # The receipt and the audit entry were written.
        assert outcome.receipt_path is not None and outcome.receipt_path.is_file()
        assert audit_path.is_file()
        # Nothing of the failed member reached the store; staging is gone.
        assert not (store_root / "clash").exists()
        assert not (store_root / ".import-staging").exists()
        assert (store_root / "run-good" / "outputs" / "stdout.txt").read_text() == "ok"
