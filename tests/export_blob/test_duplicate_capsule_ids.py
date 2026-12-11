"""A batch must not list one capsule id twice: the store holds one capsule per id."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from import_blob.helpers import export_capsules, make_capsule

from novafabric.evidence.signing import LocalSigner, generate_keypair
from novafabric.export_blob.digest import compute_batch_digest
from novafabric.export_blob.models import ExportMember
from novafabric.export_blob.packing import CapsulePackError
from novafabric.import_blob.service import import_batch


@pytest.fixture
def signer(tmp_path: Path) -> LocalSigner:
    return LocalSigner(generate_keypair(tmp_path / "keys")[0])


def test_importing_a_capsule_listed_twice_succeeds(tmp_path: Path, signer: LocalSigner) -> None:
    capsule = make_capsule(tmp_path / "src", "run-a")
    export_dir = export_capsules([capsule, capsule], tmp_path / "export", signer)

    outcome = import_batch(
        export_dir,
        capsule_root=tmp_path / "store",
        allow_unsigned=True,
        reindex=False,
        receipts_dir=tmp_path / "receipts",
        audit_log_path=tmp_path / "audit.jsonl",
    )
    assert outcome.exit_code == 0
    assert (outcome.receipt.counts.imported, outcome.receipt.counts.failed) == (1, 0)


def test_two_different_capsules_with_one_run_id_are_refused(
    tmp_path: Path, signer: LocalSigner
) -> None:
    original = make_capsule(tmp_path / "src", "run-a")
    copy = tmp_path / "src" / "run-a-copy"
    shutil.copytree(original, copy)
    (copy / "outputs" / "stdout.txt").write_text("edited")

    with pytest.raises(CapsulePackError, match="run-a-copy"):
        export_capsules([original, copy], tmp_path / "export", signer)

    assert not (tmp_path / "export").exists()


def test_import_refuses_a_manifest_listing_one_id_with_two_contents(
    tmp_path: Path, signer: LocalSigner
) -> None:
    first = make_capsule(tmp_path / "a", "run-a", content="one")
    second = make_capsule(tmp_path / "b", "run-b", content="two")
    export_dir = export_capsules([first, second], tmp_path / "export", signer)
    path = export_dir / "export-manifest.json"
    manifest = json.loads(path.read_text())
    for member in manifest["members"]:
        member["capsule_id"] = "run-a"
    manifest["batch_digest"] = compute_batch_digest(
        [ExportMember.model_validate(m) for m in manifest["members"]]
    )
    path.write_text(json.dumps(manifest))

    outcome = import_batch(
        export_dir,
        capsule_root=tmp_path / "store",
        allow_unsigned=True,
        reindex=False,
        receipts_dir=tmp_path / "receipts",
        audit_log_path=tmp_path / "audit.jsonl",
    )

    assert outcome.receipt.verification.status == "INVALID"
    assert not (tmp_path / "store" / "run-a").exists()
