"""The manifest and each member blob are read up to a byte limit, never past it."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from import_blob.helpers import export_capsules, make_capsule, manifest_path
from novafabric.evidence.signing import LocalSigner
from novafabric.export_blob.destinations import FileTooLargeError, read_bounded
from novafabric.import_blob import service


@pytest.fixture()
def export_dir(source_root: Path, tmp_path: Path, signer: LocalSigner) -> Path:
    capsules = [make_capsule(source_root, "run-a", content="A")]
    return export_capsules(capsules, tmp_path / "export", signer)


def _blob(export_dir: Path) -> Path:
    return next((export_dir / "objects").iterdir())


@pytest.mark.parametrize("signed", [True, False])
def test_inputs_at_the_limit_import(
    export_dir, store_root, receipts_dir, audit_path, registry_db, public_pem,
    monkeypatch, signed,
) -> None:
    monkeypatch.setattr(service, "MAX_MANIFEST_BYTES", manifest_path(export_dir).stat().st_size)
    monkeypatch.setattr(service, "MAX_BLOB_BYTES", _blob(export_dir).stat().st_size)
    outcome = service.import_batch(
        export_dir, capsule_root=store_root, receipts_dir=receipts_dir,
        audit_log_path=audit_path, db_path=registry_db,
        public_key_pem=public_pem if signed else None, allow_unsigned=not signed,
    )
    assert outcome.exit_code == service.EXIT_OK
    assert (store_root / "run-a" / "capsule.yaml").is_file()


@pytest.mark.parametrize("signed", [True, False])
@pytest.mark.parametrize("limit_name", ["MAX_MANIFEST_BYTES", "MAX_BLOB_BYTES"])
def test_over_limit_input_is_refused_and_stores_nothing(
    export_dir, store_root, receipts_dir, audit_path, registry_db, public_pem,
    monkeypatch, signed, limit_name,
) -> None:
    target = manifest_path(export_dir) if limit_name == "MAX_MANIFEST_BYTES" else _blob(export_dir)
    monkeypatch.setattr(service, limit_name, target.stat().st_size - 1)
    outcome = service.import_batch(
        export_dir, capsule_root=store_root, receipts_dir=receipts_dir,
        audit_log_path=audit_path, db_path=registry_db,
        public_key_pem=public_pem if signed else None, allow_unsigned=not signed,
    )
    assert outcome.exit_code == service.EXIT_INVALID
    assert outcome.receipt.verification.status == "INVALID"
    assert "byte limit" in " ".join(outcome.receipt.verification.problems)
    assert list(store_root.iterdir()) == []


def test_read_bounded_counts_bytes_read_not_reported_size(tmp_path: Path) -> None:
    # A FIFO (like a /proc file) reports size 0, so only the read itself can bound it.
    fifo = tmp_path / "fifo"
    os.mkfifo(fifo)
    writer = os.open(fifo, os.O_RDWR)
    try:
        os.write(writer, b"x" * 9)
        with pytest.raises(FileTooLargeError, match="byte limit"):
            read_bounded(fifo, 8)
    finally:
        os.close(writer)
    assert read_bounded(_write(tmp_path / "f", b"x" * 8), 8) == b"x" * 8


def _write(path: Path, data: bytes) -> Path:
    path.write_bytes(data)
    return path
