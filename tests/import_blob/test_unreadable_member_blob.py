"""A member blob that cannot be read still ends in a receipt."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from import_blob.helpers import export_capsules, make_capsule
from novafabric.evidence.signing import LocalSigner
from novafabric.export_blob.destinations import LocalDirDestination
from novafabric.import_blob.service import import_batch


@pytest.mark.parametrize(
    ("signed", "good_reads"),
    [(True, 0), (False, 0), (True, 1), (False, 1)],
    ids=["verify-signed", "verify-unsigned", "unpack-signed", "unpack-unsigned"],
)
def test_import_records_a_member_it_cannot_read(
    signed: bool,
    good_reads: int,
    source_root: Path,
    store_root: Path,
    tmp_path: Path,
    signer: LocalSigner,
    public_pem: bytes,
    receipts_dir: Path,
    audit_path: Path,
    registry_db: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    export_dir = export_capsules(
        [make_capsule(source_root, "run-a")], tmp_path / "export", signer
    )
    real = LocalDirDestination.get_blob
    reads: list[str] = []

    def get_blob(self: LocalDirDestination, content_hash: str) -> bytes | None:
        reads.append(content_hash)
        if len(reads) > good_reads:
            raise PermissionError("denied")
        return real(self, content_hash)

    monkeypatch.setattr(LocalDirDestination, "get_blob", get_blob)
    outcome = import_batch(
        export_dir,
        capsule_root=store_root,
        public_key_pem=public_pem if signed else None,
        allow_unsigned=not signed,
        receipts_dir=receipts_dir,
        audit_log_path=audit_path,
        db_path=registry_db,
    )

    assert outcome.exit_code != 0
    assert outcome.receipt_path is not None and outcome.receipt_path.is_file()
    assert "member unreadable: run-a (PermissionError)" in json.dumps(
        outcome.receipt.model_dump(mode="json")
    )
    assert audit_path.read_text().strip()
    assert not (store_root / "run-a").exists()
