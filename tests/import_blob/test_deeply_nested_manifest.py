"""A manifest nested too deeply to parse is refused like any unreadable one."""

from __future__ import annotations

from pathlib import Path

from novafabric.export_blob.models import MANIFEST_FILENAME
from novafabric.import_blob.service import EXIT_INVALID, import_batch


def test_deeply_nested_manifest_is_refused_with_a_receipt(tmp_path: Path) -> None:
    source = tmp_path / "export"
    source.mkdir()
    (source / MANIFEST_FILENAME).write_text("[" * 100_000 + "]" * 100_000)
    audit_log = tmp_path / "audit.log"

    outcome = import_batch(
        source,
        capsule_root=tmp_path / "store",
        allow_unsigned=True,
        receipts_dir=tmp_path / "receipts",
        audit_log_path=audit_log,
    )

    assert outcome.exit_code == EXIT_INVALID
    assert outcome.receipt_path.is_file()
    assert outcome.receipt.verification.status == "INVALID"
    assert audit_log.is_file()
