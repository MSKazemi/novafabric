"""Every reader that asks "is this capsule sealed?" counts a ``.seal`` it cannot read.

A file, a link (dangling or not) or an unreadable entry at ``.seal`` is what is left when
a seal was replaced or damaged. Read as "not sealed", it let a reader go on with files
that nobody vouches for any more.
"""

from __future__ import annotations

import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

import pytest
from _sealed_capsule import seal_home, sealed_capsule, unusable_seal
from assurance_challenge import corpus
from typer.testing import CliRunner

from novafabric._capsule_manifest import (
    SEALED_ENVELOPE,
    CapsuleManifestError,
    read_capsule_manifest,
)
from novafabric.capsule.ulid_util import new_ulid
from novafabric.cli._capsule_check import capsule_problem
from novafabric.cli.main import app
from novafabric.compliance.export.examiner import ISO42001Exporter, NoCapsulesInPeriodError
from novafabric.envelopes.intoto import UnsealedManifestError, _refuse_unsealed_substitutes
from novafabric.evidence.signing import LocalSigner, generate_keypair
from novafabric.interop.proof_card import build_proof_card
from novafabric.mcp.evidence_tools import EvidenceScope
from novafabric.retention import sweep
from novafabric.trust.ledger import _anchor as anchor
from novafabric.trust.ledger._anchor import UnsignedAttestationLineError

RUN = str(corpus.manifest()["run_id"])
#: One of each way the signed manifest is hidden: not a directory, a link to nothing, a
#: directory nobody may look into, and an envelope nobody may read.
KINDS = pytest.mark.parametrize(
    "kind", ["file", "dangling-link", "no-access", "envelope-no-access"]
)


@pytest.fixture
def capsule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    seal_home(tmp_path / "home", monkeypatch)
    return sealed_capsule(tmp_path / "runs" / RUN)


@KINDS
def test_the_manifest_reader_never_falls_back_to_the_copy(capsule: Path, kind: str) -> None:
    with unusable_seal(capsule, kind):
        with pytest.raises(CapsuleManifestError) as caught:
            read_capsule_manifest(capsule)
    assert caught.value.rel == SEALED_ENVELOPE


@pytest.mark.parametrize("kind", ["file", "dangling-link", "no-access"])
def test_a_report_without_a_seal_check_of_its_own_refuses_it(capsule: Path, kind: str) -> None:
    with unusable_seal(capsule, kind):
        result = CliRunner().invoke(app, ["media", "list", str(capsule)])
        assert capsule_problem(capsule, "nova test", seal_checked=True) is None
    assert result.exit_code == 2, result.output
    assert "seal cannot be read" in result.stderr and "nova verify" in result.stderr


@pytest.mark.parametrize("kind", ["file", "link", "dangling-link", "no-access"])
@pytest.mark.parametrize("manifest", [True, False])
def test_kg_and_graph_commands_refuse_it_also_without_a_manifest(
    capsule: Path, tmp_path: Path, kind: str, manifest: bool
) -> None:
    (capsule / "lineage.jsonl").write_text("")
    if not manifest:
        (capsule / "capsule.yaml").unlink()
    store = tmp_path / "kg"
    with unusable_seal(capsule, kind):
        ingest = CliRunner().invoke(app, ["kg", "ingest", str(capsule), "--path", str(store)])
        detect = CliRunner().invoke(app, ["kg", "detect", str(capsule)])
        graph = CliRunner().invoke(app, ["graph", "agent", str(capsule)])
    assert [ingest.exit_code, detect.exit_code, graph.exit_code] == [2, 2, 1], ingest.output
    for result in (ingest, detect, graph):
        assert "seal cannot be read" in result.stderr and "nova verify" in result.stderr
    assert not store.exists()


def test_a_bulk_kg_ingest_leaves_it_out_and_names_it(capsule: Path, tmp_path: Path) -> None:
    pytest.importorskip("kuzu")
    shutil.copytree(capsule, capsule.parent / "sound")
    with unusable_seal(capsule, "file"):
        result = CliRunner().invoke(
            app,
            ["kg", "ingest", "--all", "--capsule-dir", str(capsule.parent),
             "--path", str(tmp_path / "kg")],
            env={"COLUMNS": "400"},
        )  # fmt: skip
    assert result.exit_code == 0, result.output
    assert "seal cannot be read" in result.stderr and capsule.name in result.stderr
    assert "1 failed" in result.stdout and "2 capsule(s) scanned" in result.stdout


def test_kg_ingest_still_takes_a_sealed_capsule(capsule: Path, tmp_path: Path) -> None:
    pytest.importorskip("kuzu")
    result = CliRunner().invoke(
        app, ["kg", "ingest", str(capsule), "--path", str(tmp_path / "kg")]
    )
    assert result.exit_code == 0, result.output


def test_the_manifest_reader_still_reads_a_sound_and_an_unsealed_capsule(capsule: Path) -> None:
    sealed = read_capsule_manifest(capsule)
    assert sealed is not None and sealed.sealed
    shutil.rmtree(capsule / ".seal")
    plain = read_capsule_manifest(capsule)
    assert plain is not None and plain.source == "capsule.yaml"
    (capsule / "capsule.yaml").unlink()
    assert read_capsule_manifest(capsule) is None


@KINDS
def test_the_proof_card_fails_it_also_without_a_manifest(capsule: Path, kind: str) -> None:
    (capsule / "capsule.yaml").unlink()
    with unusable_seal(capsule, kind):
        assert build_proof_card(capsule).verdict == "failed"


@KINDS
def test_nothing_is_signed_over_it(
    capsule: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    signed: list[bytes] = []

    def sign(self: object, data: bytes) -> dict[str, str]:
        signed.append(data)
        return {"mediaType": "application/vnd.dev.sigstore.bundle+json;version=0.3"}

    monkeypatch.setattr(
        "novafabric.trust.novaseal.sigstore_signer.SigstoreSigner.sign_artifact", sign
    )
    args = ["seal", "sign", str(capsule / "capsule.yaml"), "--backend", "sigstore",
            "--capsule-id", "c1", "--home", str(tmp_path / "bundles")]  # fmt: skip
    with unusable_seal(capsule, kind):
        result = CliRunner().invoke(app, args)
    assert result.exit_code == 2, result.output
    assert signed == []


@KINDS
def test_no_statement_is_made_about_it(capsule: Path, kind: str) -> None:
    with unusable_seal(capsule, kind), pytest.raises(UnsealedManifestError):
        _refuse_unsealed_substitutes(capsule)


@KINDS
def test_a_key_rotation_that_names_no_seal_is_not_accepted(
    capsule: Path, tmp_path: Path, kind: str
) -> None:
    old, new = (LocalSigner(generate_keypair(tmp_path / n)[0]) for n in ("old", "new"))
    line = anchor.sign_attestation_line({"run_id": RUN, "note": "x"}, old)
    before = (json.dumps(line, sort_keys=True) + "\n").encode()
    rotation = anchor.sign_key_rotation(old, new.public_pem, run_id=RUN, prior=before)
    stream = capsule / anchor.ATTESTATION_STREAM
    stream.write_bytes(before + (json.dumps(rotation, sort_keys=True) + "\n").encode())
    with unusable_seal(capsule, kind):
        with pytest.raises(UnsignedAttestationLineError):
            anchor.verify_attestation_lines(capsule, old.public_pem)
        stream.write_bytes(before)
        with pytest.raises(ValueError, match="Nothing was written"):
            anchor.rotate_key(capsule, old, new.public_pem, root_public_pem=old.public_pem)
    assert stream.read_bytes() == before


@KINDS
def test_retention_does_not_take_its_age_from_the_copy(capsule: Path, kind: str) -> None:
    """An unknown signed date counts as today: never a reason to delete early."""
    start = datetime.now(tz=timezone.utc)
    with unusable_seal(capsule, kind):
        dated = sweep._signed_created_at(capsule)
    assert dated is not None and dated >= start


def test_retention_counts_an_emptied_seal_and_reads_a_sound_one(capsule: Path) -> None:
    dated_capsule = capsule.parent / "dated"
    manifest = {**corpus.manifest(), "created_at": "2020-03-01T00:00:00Z"}
    corpus.seal(dated_capsule, corpus.write(dated_capsule, corpus.files(), manifest))
    signed = sweep._signed_created_at(dated_capsule)
    assert signed == datetime(2020, 3, 1, tzinfo=timezone.utc)  # read from the seal
    (dated_capsule / ".seal" / "manifest.dsse").unlink()
    start = datetime.now(tz=timezone.utc)
    dated = sweep._signed_created_at(dated_capsule)
    assert dated is not None and dated >= start


@KINDS
def test_the_mcp_list_shows_it_as_sealed(capsule: Path, kind: str) -> None:
    corpus.write(capsule.parent / "plain", corpus.files(), corpus.manifest())
    with unusable_seal(capsule, kind):
        page = EvidenceScope.from_paths([capsule.parent]).list_capsules()
    shown = {row["capsule"]: row["sealed"] for row in page["capsules"]}
    assert shown == {RUN: True, "plain": False}


@KINDS
def test_the_audit_period_package_names_it_without_a_manifest(
    capsule: Path, tmp_path: Path, kind: str
) -> None:
    (capsule / "capsule.yaml").unlink()
    exporter = ISO42001Exporter(
        data_dir=capsule.parent,
        period_start=datetime(2020, 1, 1, tzinfo=timezone.utc),
        period_end=datetime(2100, 1, 1, tzinfo=timezone.utc),
    )
    # It is the only capsule, so there is no evidence to package: the refusal names it.
    with unusable_seal(capsule, kind):
        with pytest.raises(NoCapsulesInPeriodError, match=RUN):
            exporter.export(output_path=tmp_path / "period.zip")
        omitted = [entry["capsule_id"] for entry in exporter.omitted]
    assert omitted == [RUN]
    assert not (tmp_path / "period.zip").exists()


@KINDS
def test_a_safety_case_contests_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    seal_home(tmp_path / "home", monkeypatch)
    run_id = new_ulid()  # a safety case takes no other run id
    capsule = tmp_path / "runs" / run_id
    corpus.seal(
        capsule, corpus.write(capsule, corpus.files(), {**corpus.manifest(), "run_id": run_id})
    )
    out = tmp_path / "case.json"
    with unusable_seal(capsule, kind):
        result = CliRunner().invoke(app, ["safety-case", "build", str(capsule), "-o", str(out)])
    assert out.is_file(), result.output
    states = {
        node["backing_state"]
        for node in json.loads(out.read_text())["nodes"]
        if node["node_type"] == "claim"
    }
    assert "SUPPORTED" not in states
