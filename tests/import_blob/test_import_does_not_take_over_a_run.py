"""An import or a targeted ingest never takes another run's index row, and a member
that is not a Run Capsule is never counted as imported."""

from __future__ import annotations

from pathlib import Path

import pytest

from novafabric.evidence.signing import LocalSigner, generate_keypair
from novafabric.export_blob.packing import pack_capsule
from novafabric.import_blob.service import EXIT_FAILED_MEMBERS, EXIT_OK, import_batch
from novafabric.registry.runs_cache import RunIdConflictError, build_runs_index
from novafabric.registry.store import get_connection, init_schema
from novafabric.serve.capsule_watcher import CapsuleWatcher

from .helpers import crafted_tar, make_capsule, write_signed_export


def _indexed_store(tmp_path: Path) -> tuple[Path, Path]:
    store, db = tmp_path / "store", tmp_path / "registry.db"
    make_capsule(store, "run_held")
    conn = get_connection(db)
    init_schema(conn)
    build_runs_index(store, conn)
    conn.close()
    return store, db


def _claimant(tmp_path: Path) -> Path:
    """A capsule named ``run_other`` whose manifest claims ``run_held``."""
    capsule = make_capsule(tmp_path / "elsewhere", "run_other", status="failure")
    manifest = capsule / "capsule.yaml"
    manifest.write_text(manifest.read_text().replace("run_id: run_other", "run_id: run_held"))
    return capsule


def _holder(db: Path) -> str:
    conn = get_connection(db)
    try:
        row = conn.execute("SELECT capsule_path FROM runs_cache WHERE run_id = 'run_held'")
        return Path(row.fetchone()[0]).name
    finally:
        conn.close()


def _import(tmp_path: Path, blobs: dict[str, bytes], store: Path, db: Path):
    signer = LocalSigner(generate_keypair(tmp_path / "keys")[0])
    return import_batch(
        write_signed_export(tmp_path / "export", blobs, signer),
        capsule_root=store,
        allow_unsigned=True,
        db_path=db,
        receipts_dir=tmp_path / "receipts",
        audit_log_path=tmp_path / "audit.log",
    )


def test_import_does_not_take_another_runs_index_row(tmp_path: Path) -> None:
    store, db = _indexed_store(tmp_path)
    outcome = _import(tmp_path, {"run_other": pack_capsule(_claimant(tmp_path))}, store, db)

    assert _holder(db) == "run_held"
    assert outcome.exit_code == EXIT_OK  # unpacked; only the index row is refused
    assert any("already held" in e for e in outcome.receipt.reindex.errors)


def test_ingest_one_does_not_take_another_runs_index_row(tmp_path: Path) -> None:
    store, db = _indexed_store(tmp_path)
    watcher = CapsuleWatcher(store, db_path=db, backend="polling")

    with pytest.raises(RunIdConflictError):
        watcher.ingest_one(_claimant(tmp_path))
    assert _holder(db) == "run_held"
    assert watcher.ingest_one("run_held") == (True, False)  # its own capsule still refreshes


def test_member_without_a_manifest_is_not_reported_imported(tmp_path: Path) -> None:
    store, db = _indexed_store(tmp_path)
    blobs = {
        "run_empty": crafted_tar([("junk.txt", b"x")]),
        "run_good": crafted_tar([("capsule.yaml", b"run_id: run_good\n")]),
    }
    outcome = _import(tmp_path, blobs, store, db)

    assert outcome.exit_code == EXIT_FAILED_MEMBERS
    assert (outcome.receipt.counts.imported, outcome.receipt.counts.failed) == (1, 1)
    assert not (store / "run_empty").exists()
    assert (store / "run_good" / "capsule.yaml").is_file()
    assert not (store / ".import-staging").exists()
