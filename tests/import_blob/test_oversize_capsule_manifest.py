"""An imported manifest over the limit is stored as it is, and the receipt says what it is."""
from __future__ import annotations

from pathlib import Path

import pytest

from import_blob.helpers import export_capsules, make_capsule
from novafabric import _capsule_fs
from novafabric.import_blob.service import import_batch

LIMIT = 16 * 1024 * 1024


def test_the_receipt_says_the_manifest_is_too_large(
    tmp_path: Path, source_root: Path, signer: object, public_pem: bytes, store_root: Path,
    receipts_dir: Path, audit_path: Path, registry_db: Path, monkeypatch: pytest.MonkeyPatch,
) -> None:
    capsule = make_capsule(source_root, "run-big", parent_run_id="run-parent")
    with (capsule / "capsule.yaml").open("a") as handle:
        handle.write("# " + "x" * LIMIT + "\n")
    with monkeypatch.context() as earlier:  # a set made before the limit held
        earlier.setattr(_capsule_fs, "MAX_CAPSULE_MANIFEST_BYTES", 2 * LIMIT, raising=False)
        export = export_capsules([capsule], tmp_path / "export", signer)

    outcome = import_batch(
        export, capsule_root=store_root, public_key_pem=public_pem,
        receipts_dir=receipts_dir, audit_log_path=audit_path, db_path=registry_db,
    )

    [record] = outcome.receipt.members
    assert f"larger than {LIMIT} bytes" in (record.detail or "")
    assert (store_root / "run-big" / "capsule.yaml").stat().st_size > LIMIT
