"""A member with a broken seal is refused, a dry run answers like the real import, and
staging left by a killed import is removed by the next one."""

from __future__ import annotations

from pathlib import Path

from seal.test_uncovered_evidence import _seal

from novafabric.capture import _run_lock
from novafabric.capture._ulid import new_ulid
from novafabric.evidence.signing import LocalSigner, generate_keypair
from novafabric.export_blob.destinations import LocalDirDestination
from novafabric.export_blob.packing import pack_capsule
from novafabric.export_blob.service import export_batch, select_capsules
from novafabric.import_blob.service import (
    EXIT_COLLISION,
    EXIT_FAILED_MEMBERS,
    EXIT_OK,
    import_batch,
)

from .helpers import crafted_tar, make_capsule, write_signed_export


def _import(tmp_path: Path, blobs: dict[str, bytes], *, dry_run: bool = False):
    run = new_ulid()
    signer = LocalSigner(generate_keypair(tmp_path / f"keys-{run}")[0])
    return import_batch(
        write_signed_export(tmp_path / f"export-{run}", blobs, signer),
        capsule_root=tmp_path / "store",
        allow_unsigned=True,
        dry_run=dry_run,
        db_path=tmp_path / "registry.db",
        receipts_dir=tmp_path / "receipts",
        audit_log_path=tmp_path / "audit.log",
    )


def test_a_member_with_a_broken_seal_is_refused(tmp_path: Path) -> None:
    source = tmp_path / "src"
    good, bad = make_capsule(source, "run_sealed"), make_capsule(source, "run_edited")
    for capsule in (good, bad):
        _seal(capsule, tmp_path)
    (bad / "outputs" / "stdout.txt").write_text("edited after sealing")
    plain = make_capsule(source, "run_unsealed")

    outcome = _import(tmp_path, {c.name: pack_capsule(c) for c in (good, bad, plain)})

    assert outcome.exit_code == EXIT_FAILED_MEMBERS
    records = {m.capsule_id: m for m in outcome.receipt.members}
    assert records["run_edited"].action == "failed"
    assert "broken seal" in (records["run_edited"].detail or "")
    assert not (tmp_path / "store" / "run_edited").exists()
    assert (records["run_sealed"].action, records["run_unsealed"].action) == (
        "imported",
        "imported",
    )


def test_dry_run_fails_what_the_real_import_fails(tmp_path: Path) -> None:
    blobs = {
        "run_empty": crafted_tar([("junk.txt", b"x")]),
        "run_hostile": crafted_tar([("../escape", b"x")]),
        "run_good": crafted_tar([("capsule.yaml", b"run_id: run_good\n")]),
    }
    dry = _import(tmp_path, blobs, dry_run=True)

    assert not (tmp_path / "store").exists()
    wet = _import(tmp_path, blobs)
    assert dry.exit_code == wet.exit_code == EXIT_FAILED_MEMBERS
    assert [(m.capsule_id, m.action, m.detail) for m in dry.receipt.members] == [
        (m.capsule_id, m.action, m.detail) for m in wet.receipt.members
    ]


def test_next_import_removes_staging_of_a_killed_one_only(tmp_path: Path) -> None:
    parent = tmp_path / "store" / ".import-staging"
    for name in ("killed", "running"):
        (parent / name / "run_x").mkdir(parents=True)
        (parent / name / "run_x" / "capsule.yaml").write_text("run_id: run_x\n")
    held = _run_lock.take(parent, "running")
    dead = _run_lock.take(parent, "killed")
    assert held is not None and dead is not None
    _run_lock.os.close(dead)  # the kernel drops a killed process's lock

    blobs = {"run_good": crafted_tar([("capsule.yaml", b"run_id: run_good\n")])}
    try:
        _import(tmp_path, blobs, dry_run=True)
        assert (parent / "killed").exists()  # a dry run writes nothing to the store
        assert _import(tmp_path, blobs).exit_code == EXIT_OK
        assert not (parent / "killed").exists()
        assert not _run_lock.lock_path(parent, "killed").exists()
        assert (parent / "running" / "run_x" / "capsule.yaml").is_file()
    finally:
        _run_lock.release(parent, "running", held)


def test_reimport_of_a_member_with_a_file_left_out_is_skipped_not_a_collision(
    tmp_path: Path,
) -> None:
    capsule = make_capsule(tmp_path / "src", "run_noted")
    (capsule / "redaction-proof.json").write_text('{"unsafe_skips": []}')
    _seal(capsule, tmp_path)
    (capsule / "later-note.txt").write_text("added after sealing")
    signer = LocalSigner(generate_keypair(tmp_path / "keys")[0])
    export_batch(
        select_capsules(root=tmp_path / "src"), LocalDirDestination(tmp_path / "exp"), signer
    )

    def run():
        return import_batch(
            tmp_path / "exp",
            capsule_root=tmp_path / "store",
            allow_unsigned=True,
            db_path=tmp_path / "registry.db",
            receipts_dir=tmp_path / "receipts",
            audit_log_path=tmp_path / "audit.log",
        )

    assert [m.action for m in run().receipt.members] == ["imported"]
    again = run()
    assert (again.exit_code, [m.action for m in again.receipt.members]) == (
        EXIT_OK,
        ["skipped_existing"],
    )
    # A real difference is still reported.
    (tmp_path / "store" / "run_noted" / "outputs" / "stdout.txt").write_text("changed")
    assert run().exit_code == EXIT_COLLISION
