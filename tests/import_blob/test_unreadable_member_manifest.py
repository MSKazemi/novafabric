"""``nova import``: a member whose ``capsule.yaml`` cannot be parsed must not abort the batch.

The member's bytes verify against the manifest, so it is imported as it is. The
run has to finish and leave its receipt and audit entry.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from import_blob.helpers import crafted_tar, write_signed_export
from novafabric.evidence.signing import LocalSigner
from novafabric.import_blob.service import EXIT_OK, import_batch


@pytest.mark.parametrize(
    "manifest_bytes",
    [
        pytest.param(b"run_id: caf\xe9\n", id="non-utf8"),
        pytest.param(b"run_id: " + b"[" * 100_000, id="deeply-nested"),
        pytest.param(b"- a\n", id="not-a-mapping"),
    ],
)
def test_batch_completes_and_writes_a_receipt(
    manifest_bytes: bytes,
    tmp_path: Path,
    signer: LocalSigner,
    public_pem: bytes,
    store_root: Path,
    receipts_dir: Path,
    audit_path: Path,
    registry_db: Path,
) -> None:
    export = write_signed_export(
        tmp_path / "export",
        {
            "bad": crafted_tar([("capsule.yaml", manifest_bytes)]),
            "good": crafted_tar([("capsule.yaml", b"run_id: good\nstatus: success\n")]),
        },
        signer,
    )

    result = import_batch(
        export,
        capsule_root=store_root,
        public_key_pem=public_pem,
        receipts_dir=receipts_dir,
        audit_log_path=audit_path,
        db_path=registry_db,
    )

    assert result.exit_code == EXIT_OK
    assert result.receipt.counts.imported == 2
    assert (store_root / "bad" / "capsule.yaml").read_bytes() == manifest_bytes
    assert list(receipts_dir.iterdir())
    assert audit_path.read_text().strip()
