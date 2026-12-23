"""What a capsule's seal does not cover is not evidence.

A file added or changed after sealing: ``nova assure`` never passes on it, the
readers of ``redaction-proof.json`` do not count it, anything under ``.seal/``
that is not part of the seal is listed, and ``nova verify --strict`` fails.
"""

from __future__ import annotations

import base64
import json
import os
import shutil
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from novafabric._capsule_fs import CapsuleEntryError
from novafabric.assure.checker import AssuranceChecker
from novafabric.capture.finalize import evidence_digests
from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.cli.main import app
from novafabric.serve.app import create_app
from novafabric.trust.novaseal import KeyConfig, NovaSeal

from ._x509_pki import make_pki

runner = CliRunner()
PROOF = "redaction-proof.json"
TOKEN = "test-token-1234567890abcdef"
NOT_COVERED = ("added", "unnamed", "changed")


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    for name in ("NOVAFABRIC_SEAL_CONFIG", "NOVAFABRIC_SEAL_DB_PATH", "NOVAFABRIC_CAPSULE_DIR"):
        monkeypatch.delenv(name, raising=False)


def _seal(capsule: Path, tmp_path: Path, *, with_digests: bool = True) -> None:
    """Seal *capsule* with a CA-issued key and write a novaseal.yaml trusting that CA."""
    pki = make_pki("coverage")
    (tmp_path / "seal.key").write_bytes(pki.leaf.key_pem)
    (tmp_path / "seal.crt").write_bytes(pki.leaf.cert_pem)
    (tmp_path / "ca.pem").write_bytes(pki.root.cert_pem + pki.intermediate.cert_pem)
    (tmp_path / "novaseal.yaml").write_text(
        f"profile: local\nkey_path: {tmp_path / 'seal.key'}\ncert_path: {tmp_path / 'seal.crt'}\n"
        f"tsa_url: \nmerkle_db: {tmp_path / 'merkle.db'}\nca_bundle: {tmp_path / 'ca.pem'}\n"
    )
    manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
    manifest.pop("evidence_digests", None)
    if with_digests:
        manifest["evidence_digests"] = evidence_digests(capsule)
    (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    seal = NovaSeal(
        config=KeyConfig(
            profile="local",
            key_path=str(tmp_path / "seal.key"),
            cert_path=str(tmp_path / "seal.crt"),
        ),
        tsa_url="",
        db_path=str(tmp_path / "merkle.db"),
    )
    bundle = seal.seal(yaml.safe_load((capsule / "capsule.yaml").read_text()))
    seal.__dict__["_merkle"].close()
    (capsule / ".seal").mkdir()
    (capsule / ".seal" / "manifest.dsse").write_bytes(bundle.dsse_envelope)
    (capsule / ".seal" / "log-entry.json").write_text(json.dumps(bundle.log_entry))


def _captured(tmp_path: Path) -> Path:
    orch = CaptureOrchestrator(base_dir=tmp_path / "runs")
    capsule = orch.run(command=[sys.executable, "-c", "print('hi')"]).capsule_dir
    assert not (capsule / ".seal").exists()
    return capsule


def _capsule(tmp_path: Path, how: str, name: str = PROOF) -> Path:
    """A captured, sealed capsule whose file *name* is ``how`` with respect to the seal.

    ``covered``: sealed with it. ``added``: written after sealing, named by the
    manifest's ``*_ref``. ``unnamed``: written after sealing into a capsule whose
    manifest does not name it. ``changed``: edited after sealing.
    """
    capsule = _captured(tmp_path)
    content = (capsule / name).read_bytes()
    if how in ("added", "unnamed"):
        (capsule / name).unlink()
    if how == "unnamed":
        manifest = yaml.safe_load((capsule / "capsule.yaml").read_text())
        for key in [k for k, v in manifest.items() if k.endswith("_ref") and v == name]:
            del manifest[key]
        (capsule / "capsule.yaml").write_text(yaml.safe_dump(manifest))
    _seal(capsule, tmp_path)
    (capsule / name).write_bytes(content + (b"\n" if how == "changed" else b""))
    return capsule


def _checks(capsule: Path) -> dict[str, tuple[str, str]]:
    report = AssuranceChecker().check_all(capsule)
    return {r.check_id: (r.status.value.lower(), r.message) for r in report.results}


# -- nova assure -------------------------------------------------------------


@pytest.mark.parametrize(("name", "check"), [(PROOF, "LLM02"), ("env.lock", "LLM03")])
def test_assure_passes_on_covered_evidence(tmp_path: Path, name: str, check: str) -> None:
    assert _checks(_capsule(tmp_path, "covered", name))[check][0] == "pass"


@pytest.mark.parametrize("how", ("added", "unnamed"))
@pytest.mark.parametrize(("name", "check"), [(PROOF, "LLM02"), ("env.lock", "LLM03")])
def test_assure_never_passes_on_uncovered_evidence(
    tmp_path: Path, how: str, name: str, check: str
) -> None:
    status, message = _checks(_capsule(tmp_path, how, name))[check]
    assert status == "skip", message
    assert name in message and "cover" in message


def test_a_require_of_a_check_with_only_uncovered_evidence_fails(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, "unnamed")
    assert runner.invoke(app, ["assure", str(capsule), "--require", "LLM02"]).exit_code == 1


def test_an_uncovered_proof_that_records_a_secret_still_fails(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, "unnamed")
    proof = json.loads((capsule / PROOF).read_text())
    proof["findings_count"] = {"total": 1, "by_severity": {"high": 1}}
    proof["findings"] = [{"severity": "high"}]
    (capsule / PROOF).write_text(json.dumps(proof))
    assert _checks(capsule)["LLM02"][0] == "fail"


def test_a_seal_that_names_no_file_supports_no_pass_on_a_file(tmp_path: Path) -> None:
    capsule = _captured(tmp_path)
    _seal(capsule, tmp_path, with_digests=False)
    checks = _checks(capsule)
    assert checks["LLM02"][0] == checks["LLM03"][0] == "skip"
    assert checks["LLM10"][0] == "pass"  # reads the signed manifest only


def test_every_check_names_every_file_it_reads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.assure import checks as module

    capsule = _captured(tmp_path)
    real = module.read_required_capsule_member
    read: set[str] = set()

    def spy(path: Path, **kwargs: Any) -> str | None:
        read.add(path.name)
        return real(path, **kwargs)

    real_yaml = module.read_yaml_mapping

    def yaml_spy(path: Path, *args: Any, **kwargs: Any) -> Any:
        read.add(path.name)
        return real_yaml(path, *args, **kwargs)

    monkeypatch.setattr(module, "read_required_capsule_member", spy)
    monkeypatch.setattr(module, "read_yaml_mapping", yaml_spy)
    for check in module.ALL_CHECKS:
        read.clear()
        check.run(capsule)
        assert read <= set(check.evidence), (check.check_id, read)
        assert check.evidence, check.check_id


# -- the other readers of the redaction proof --------------------------------


def _served(capsule: Path, method: str, path: str) -> dict[str, Any]:
    client = TestClient(
        create_app(token=TOKEN, capsule_dir=capsule.parent, db_path=capsule.parent / "r.db"),
    )
    response = client.request(
        method,
        f"/api/runs/{capsule.name}/{path}",
        headers={"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"},
    )
    assert response.status_code == 200, response.text
    return response.json()  # type: ignore[no-any-return]


def _key(tmp_path: Path) -> Path:
    pem = tmp_path / "signing.pem"
    pem.write_bytes(
        Ed25519PrivateKey.generate().private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return pem


def test_the_proof_readers_count_a_covered_proof(tmp_path: Path) -> None:
    from novafabric.compliance.euaiact import _proof_presence
    from novafabric.export_blob.service import _check_unsafe_skips
    from novafabric.trust.capsule_flags import flags_from_capsule

    capsule = _capsule(tmp_path, "covered")
    assert flags_from_capsule(capsule)["secret_scan_clean"] is True
    assert _check_unsafe_skips(capsule) == 0
    assert _proof_presence(capsule) == "present"
    assert runner.invoke(app, ["scan-secrets", str(capsule), "--fail-on", "high"]).exit_code == 0
    assert _served(capsule, "GET", "scan-secrets?fail_on=high")["triggered"] is False


@pytest.mark.parametrize("how", NOT_COVERED)
def test_no_proof_reader_counts_an_uncovered_proof(tmp_path: Path, how: str) -> None:
    from novafabric.compliance.euaiact import _proof_presence
    from novafabric.compliance.export.hipaa_safe_harbor import HIPAASafeHarborExporter
    from novafabric.export_blob.service import RedactionProofError, _check_unsafe_skips
    from novafabric.trust.capsule_flags import flags_from_capsule

    capsule = _capsule(tmp_path, how)

    flags = flags_from_capsule(capsule)
    assert (flags["secret_scan_clean"], flags["redaction_coverage"]) == (False, 0.0)

    with pytest.raises(RedactionProofError, match="does not cover"):
        _check_unsafe_skips(capsule)

    assert _proof_presence(capsule) == "not_covered_by_seal"

    gated = runner.invoke(app, ["scan-secrets", str(capsule), "--fail-on", "high"])
    assert gated.exit_code == 1
    assert "does not cover" in " ".join(gated.output.split())

    served = _served(capsule, "GET", "scan-secrets?fail_on=high")
    assert (served["proof_not_covered_by_seal"], served["triggered"]) == (True, True)

    _entries, used, unreadable = HIPAASafeHarborExporter()._load_redaction_evidence(capsule)
    assert PROOF not in used
    assert f"{PROOF}: not covered by the capsule's seal" in unreadable


@pytest.mark.real_opa  # where opa is installed, the built-in policy decides
def test_evidence_export_refuses_an_uncovered_proof_unless_waived(tmp_path: Path) -> None:
    """``unnamed`` is the case whose seal still verifies, so only this gate stops it."""
    capsule = _capsule(tmp_path, "unnamed")
    argv = ["export-evidence", str(capsule), "--key", str(_key(tmp_path)), "-o"]
    refused = runner.invoke(app, [*argv, str(tmp_path / "a.zip")])
    assert refused.exit_code != 0
    assert "does not cover" in " ".join(refused.output.split())
    assert not (tmp_path / "a.zip").exists()
    waived = runner.invoke(app, [*argv, str(tmp_path / "b.zip"), "--allow-unsafe-skips"])
    assert waived.exit_code == 0, waived.output


# -- nova verify ---------------------------------------------------------------


def _verify(capsule: Path, *extra: str) -> tuple[int, str]:
    config = str(capsule.parent.parent / "novaseal.yaml")
    result = runner.invoke(app, ["verify", str(capsule), "--seal-config", config, *extra])
    # `--seal-config` writes os.environ itself; monkeypatch does not track that.
    os.environ.pop("NOVAFABRIC_SEAL_CONFIG", None)
    return result.exit_code, result.stdout


def test_the_seal_files_are_not_listed_and_anything_else_under_seal_is(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, "covered")
    assert json.loads(_verify(capsule, "--json")[1])["not_covered_by_seal"] == []
    (capsule / ".seal" / "notes.txt").write_text("x\n")
    (capsule / ".seal" / "extra").mkdir()
    (capsule / ".seal" / "extra" / "manifest.dsse").write_text("x\n")
    code, out = _verify(capsule, "--json")
    assert code == 0, out
    assert json.loads(out)["not_covered_by_seal"] == [
        ".seal/extra/manifest.dsse",
        ".seal/notes.txt",
    ]


def test_strict_fails_on_an_uncovered_file_and_plain_verify_does_not(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, "covered")
    code, out = _verify(capsule, "--strict")
    assert code == 0, out
    (capsule / "outputs" / "added.txt").write_text("x\n")

    code, out = _verify(capsule)
    assert code == 0
    assert "not covered by the seal (1): outputs/added.txt" in " ".join(out.split())

    code, out = _verify(capsule, "--strict")
    assert code == 1
    assert "files the seal does not cover (files-not-covered)" in " ".join(out.split())
    assert "unanchored claims" not in out

    code, out = _verify(capsule, "--strict", "--json")
    assert code == 1
    assert json.loads(out)["unanchored_claims"] == ["files-not-covered"]
    assert "files-not-covered" in _served(capsule, "POST", "verify")["unanchored_claims"]


def test_strict_fails_on_a_seal_that_names_no_file(tmp_path: Path) -> None:
    capsule = _captured(tmp_path)
    _seal(capsule, tmp_path, with_digests=False)
    assert _verify(capsule)[0] == 0
    assert _verify(capsule, "--strict")[0] == 1


# -- a skipped proof says why, and no export turns it into evidence -------------


@pytest.mark.parametrize("how", ("added", "unnamed"))
def test_the_skip_says_the_redaction_proof_is_not_covered(tmp_path: Path, how: str) -> None:
    status, message = _checks(_capsule(tmp_path, how))["LLM02"]
    assert status == "skip"
    assert "redaction proof is not covered by the seal" in message


def test_plain_assure_exits_zero_on_a_skipped_proof(tmp_path: Path) -> None:
    result = runner.invoke(app, ["assure", str(_capsule(tmp_path, "unnamed"))])
    assert result.exit_code == 0, result.output


def _other(tmp_path: Path, how: str) -> Path:
    home = tmp_path / how
    home.mkdir()
    return _capsule(home, how)


def test_a_capsule_set_export_refuses_an_uncovered_proof(tmp_path: Path) -> None:
    from novafabric.evidence.bundle import CapsuleSetBundleBuilder, UnsafeSkipsError
    from novafabric.evidence.signing import LocalSigner

    capsules = [_other(tmp_path, "covered"), _other(tmp_path, "unnamed")]
    out = tmp_path / "set.zip"
    with pytest.raises(UnsafeSkipsError, match="does not cover"):
        CapsuleSetBundleBuilder(capsules, LocalSigner(_key(tmp_path)), out).build()
    assert not out.exists()


def _export_blob(capsule: Path, tmp_path: Path, **kwargs: Any) -> Any:
    from novafabric.evidence.signing import LocalSigner
    from novafabric.export_blob.destinations import LocalDirDestination
    from novafabric.export_blob.service import CapsuleSelection, export_batch

    dest = tmp_path / "blobs"
    selection = CapsuleSelection([capsule], query=None, query_resolved_at="2026-01-01T00:00:00Z")
    return export_batch(
        selection,
        LocalDirDestination(dest, uri=str(dest)),
        LocalSigner(_key(tmp_path)),
        **kwargs,
    ).manifest


def test_export_blob_refuses_an_uncovered_proof(tmp_path: Path) -> None:
    from novafabric.export_blob.service import RedactionProofError

    with pytest.raises(RedactionProofError, match="does not cover"):
        _export_blob(_capsule(tmp_path, "unnamed"), tmp_path)


def test_promotion_counts_an_uncovered_proof_as_unknown(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from novafabric.lineage._store import LineageStore
    from novafabric.lineage._types import LineageEdge
    from novafabric.registry.service import _recorded_unsafe_skips

    capsule = _capsule(tmp_path, "unnamed")
    monkeypatch.setenv("NOVAFABRIC_CAPSULE_DIR", str(capsule.parent))
    db = tmp_path / "lineage.db"
    with LineageStore(db) as store:
        store.insert_edge(
            LineageEdge(
                edge_type="consumed",
                source={"kind": "run", "run_id": capsule.name},
                target={"kind": "asset", "asset_ref": "a@1", "registry": "local"},
                confidence="high",
                capsule_run_id=capsule.name,
            )
        )
    count, why = _recorded_unsafe_skips("a", "1", db)
    assert count is None
    assert "does not cover" in why


def _bundle(path: Path) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """The manifest and the signed statements (by envelope path) of a bundle."""
    with zipfile.ZipFile(path) as zf:
        manifest = json.loads(zf.read("manifest.json"))
        statements = {
            name: json.loads(base64.b64decode(json.loads(zf.read(name))["payload"]))
            for name in zf.namelist()
            if name.endswith(".intoto.json")
        }
    return manifest, statements


def _export_cli(capsule: Path, tmp_path: Path, *extra: str) -> tuple[Path, str]:
    out = tmp_path / "bundle.zip"
    argv = ["export-evidence", str(capsule), "--key", str(_key(tmp_path)), "-o", str(out)]
    result = runner.invoke(app, [*argv, *extra])
    assert result.exit_code == 0, result.output
    return out, " ".join(result.output.split())


def test_a_waived_export_says_skipped_and_attests_nothing_about_the_proof(
    tmp_path: Path,
) -> None:
    out, output = _export_cli(_capsule(tmp_path, "unnamed"), tmp_path, "--allow-unsafe-skips")
    assert "LLM02 skipped (unsafe)" in output
    manifest, statements = _bundle(out)
    assert "attestations/redaction.intoto.json" not in statements
    assert not any("redaction" in a["path"] for a in manifest["attestations"])
    assert statements["attestations/run.intoto.json"]["predicate"]["redaction_check"] == {
        "check": "LLM02",
        "result": "skipped (unsafe)",
        "reason": "redaction proof is not covered by the seal",
    }
    covered_by = {a["path"]: a.get("covered_by") for a in manifest["artifacts"]}
    assert not [path for path in covered_by if path.endswith(PROOF)]

    verified = runner.invoke(app, ["verify", str(out)])
    assert verified.exit_code == 0, verified.output
    assert "LLM02 skipped (unsafe)" in " ".join(verified.output.split())


def test_a_waived_set_export_attests_only_the_covered_proof(tmp_path: Path) -> None:
    from novafabric.evidence.bundle import CapsuleSetBundleBuilder
    from novafabric.evidence.signing import LocalSigner

    covered, unnamed = _other(tmp_path, "covered"), _other(tmp_path, "unnamed")
    out = CapsuleSetBundleBuilder(
        [covered, unnamed],
        LocalSigner(_key(tmp_path)),
        tmp_path / "set.zip",
        allow_unsafe_skips=True,
    ).build()
    manifest, statements = _bundle(out)
    assert f"attestations/{covered.name}/redaction.intoto.json" in statements
    assert f"attestations/{unnamed.name}/redaction.intoto.json" not in statements
    covered_by = {a["path"]: a.get("covered_by") for a in manifest["artifacts"]}
    assert not [path for path in covered_by if path.endswith(f"{unnamed.name}/{PROOF}")]
    assert runner.invoke(app, ["verify", str(out)]).exit_code == 0


def test_a_waived_export_still_counts_as_a_skip_for_the_policy(tmp_path: Path) -> None:
    from unittest.mock import patch

    from novafabric.evidence.bundle import EvidenceBundleBuilder
    from novafabric.evidence.signing import LocalSigner
    from novafabric.policy._models import PolicyDecision

    seen: list[Any] = []

    class Engine:
        def evaluate(self, input_: Any) -> PolicyDecision:
            seen.append(input_.resource)
            return PolicyDecision(allow=True, reason="ok", decision_id="d")

    with patch("novafabric.evidence.bundle.get_policy_engine", return_value=Engine()):
        EvidenceBundleBuilder(
            _capsule(tmp_path, "unnamed"),
            LocalSigner(_key(tmp_path)),
            tmp_path / "b.zip",
            allow_unsafe_skips=True,
        ).build()
    assert (seen[0].unsafe_skips, seen[0].unsafe_skips_waived) == (1, True)
    # A waiver lets the capsule out; it does not make the proof count.
    assert (seen[0].redaction_proof_present, seen[0].redaction_proof_uncovered) == (False, True)


@pytest.mark.parametrize(("how", "present"), [("covered", True), ("unnamed", False)])
def test_a_set_export_has_a_proof_only_when_every_capsule_has_one(
    tmp_path: Path, how: str, present: bool
) -> None:
    from unittest.mock import patch

    from novafabric.evidence.bundle import CapsuleSetBundleBuilder
    from novafabric.evidence.signing import LocalSigner
    from novafabric.policy._models import PolicyDecision

    seen: list[Any] = []

    class Engine:
        def evaluate(self, input_: Any) -> PolicyDecision:
            seen.append(input_.resource)
            return PolicyDecision(allow=True, reason="ok", decision_id="d")

    (tmp_path / "second").mkdir()
    capsules = [_other(tmp_path, "covered"), _capsule(tmp_path / "second", how)]
    with patch("novafabric.evidence.bundle.get_policy_engine", return_value=Engine()):
        CapsuleSetBundleBuilder(
            capsules, LocalSigner(_key(tmp_path)), tmp_path / "s.zip", allow_unsafe_skips=True
        ).build()
    assert (seen[0].redaction_proof_present, seen[0].redaction_proof_uncovered) == (
        present,
        not present,
    )


def test_the_xray_of_a_covered_proof_reports_no_failure(tmp_path: Path) -> None:
    capsule = _capsule(tmp_path, "covered")
    result = runner.invoke(app, ["redaction-xray", "--capsule", str(capsule), "--json"])
    assert result.exit_code == 0, result.output
    assert json.loads(result.stdout)["masking_failures"] == []


@pytest.mark.parametrize("how", NOT_COVERED)
def test_the_xray_does_not_read_an_uncovered_proof(tmp_path: Path, how: str) -> None:
    capsule = _capsule(tmp_path, how)
    result = runner.invoke(app, ["redaction-xray", "--capsule", str(capsule), "--json"])
    assert result.exit_code == 0, result.output
    report = json.loads(result.stdout)
    assert [f["reason"] for f in report["masking_failures"]] == ["proof_not_covered_by_seal"]
    # Only the proof itself, as unknown: what the dashboard shows for the same capsule.
    assert report["fields"] == [{"path": PROOF, "state": "unknown"}]


def test_a_waived_export_blob_records_the_skip(tmp_path: Path) -> None:
    manifest = _export_blob(_capsule(tmp_path, "unnamed"), tmp_path, allow_unsafe_skips=True)
    assert manifest.extensions is not None
    [record] = manifest.extensions["dev.novafabric.seal_coverage"]
    assert record["content_hash"] == manifest.members[0].content_hash
    assert [item["path"] for item in record["not_covered_by_seal"]] == [PROOF]
    assert (record["check"], record["result"], record["reason"]) == (
        "LLM02",
        "skipped (unsafe)",
        "redaction proof is not covered by the seal",
    )


# -- a seal from before per-file digests: accepted, and said --------------------

PRE_DIGEST = "files not individually covered by the seal (seal predates per-file digests)"


def _pre_digest(tmp_path: Path) -> Path:
    capsule = _captured(tmp_path)
    _seal(capsule, tmp_path, with_digests=False)
    return capsule


def test_an_export_of_a_pre_digest_seal_records_it(tmp_path: Path) -> None:
    out, output = _export_cli(_pre_digest(tmp_path), tmp_path)
    assert PRE_DIGEST in output
    _manifest, statements = _bundle(out)
    assert statements["attestations/run.intoto.json"]["predicate"]["seal_coverage"] == PRE_DIGEST
    assert "attestations/redaction.intoto.json" in statements

    verified = runner.invoke(app, ["verify", str(out)])
    assert verified.exit_code == 0, verified.output
    assert PRE_DIGEST in " ".join(verified.output.split())


def test_the_served_bundle_verdict_carries_the_seal_note(tmp_path: Path) -> None:
    from novafabric.serve.evidence_verify import verify_bundle_file

    out, _output = _export_cli(_pre_digest(tmp_path), tmp_path)
    check = verify_bundle_file(
        out.parent, out.stem, trusted_public_pems=[], tsa_chain_check=lambda *_: None
    )
    notes = check.fields()["seal_notes"]
    assert len(notes) == 1 and PRE_DIGEST in notes[0]


def test_export_blob_records_a_pre_digest_seal(tmp_path: Path) -> None:
    manifest = _export_blob(_pre_digest(tmp_path), tmp_path)
    assert manifest.extensions is not None
    assert manifest.extensions["dev.novafabric.seal_coverage"] == [
        {"content_hash": manifest.members[0].content_hash, "note": PRE_DIGEST}
    ]


def _verify_batch(tmp_path: Path, **edit: Any) -> str:
    """``nova verify`` over the exported manifest, with its ``extensions`` replaced."""
    path = tmp_path / "blobs" / "export-manifest.json"
    raw = json.loads(path.read_text())
    raw.pop("extensions", None)
    raw.update(edit)
    path.write_text(json.dumps(raw))
    key = serialization.load_pem_private_key((tmp_path / "signing.pem").read_bytes(), None)
    public = tmp_path / "signing.pub"
    public.write_bytes(
        key.public_key().public_bytes(
            serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
        )
    )
    result = runner.invoke(app, ["verify", str(path), "--public-key", str(public)])
    assert result.exit_code == 0, result.output
    return " ".join(result.output.split())


def test_a_stripped_pre_digest_note_is_still_reported(tmp_path: Path) -> None:
    _export_blob(_pre_digest(tmp_path), tmp_path)
    assert PRE_DIGEST in _verify_batch(tmp_path)


def test_a_stripped_skip_note_is_still_reported(tmp_path: Path) -> None:
    _export_blob(_capsule(tmp_path, "unnamed"), tmp_path, allow_unsafe_skips=True)
    output = _verify_batch(tmp_path)
    assert "LLM02 skipped (unsafe): redaction proof is not covered by the seal" in output


def test_a_note_added_to_the_manifest_is_not_reported(tmp_path: Path) -> None:
    manifest = _export_blob(_capsule(tmp_path, "covered"), tmp_path)
    forged = {"content_hash": manifest.members[0].content_hash, "note": "forged-note"}
    output = _verify_batch(tmp_path, extensions={"dev.novafabric.seal_coverage": [forged]})
    assert "forged-note" not in output and PRE_DIGEST not in output


def test_an_export_of_a_covered_seal_carries_no_note(tmp_path: Path) -> None:
    out, output = _export_cli(_capsule(tmp_path, "covered"), tmp_path)
    assert PRE_DIGEST not in output and "skipped (unsafe)" not in output
    predicate = _bundle(out)[1]["attestations/run.intoto.json"]["predicate"]
    assert "seal_coverage" not in predicate and "redaction_check" not in predicate
    manifest = _export_blob(_other(tmp_path, "covered"), tmp_path)
    assert "dev.novafabric.seal_coverage" not in (manifest.extensions or {})


# -- every reader of the proof ------------------------------------------------


@pytest.mark.parametrize("how", ("covered", "unnamed"))
def test_the_served_proof_views_say_when_the_proof_is_not_covered(
    tmp_path: Path, how: str
) -> None:
    capsule = _capsule(tmp_path, how)
    uncovered = how != "covered"
    raw = _served(capsule, "GET", "redaction-proof")
    assert raw["proof_not_covered_by_seal"] is uncovered

    xray = _served(capsule, "GET", "redaction-xray")
    reasons = [f["reason"] for f in xray["masking_failures"]]
    assert reasons == (["proof_not_covered_by_seal"] if uncovered else [])


def test_replay_does_not_compare_streams_on_an_uncovered_proof(tmp_path: Path) -> None:
    from novafabric.replay._fidelity import StreamDigest, _stream_check, load_proof

    covered, uncovered = _other(tmp_path, "covered"), _other(tmp_path, "unnamed")
    redacted = StreamDigest("sha256:" + "0" * 64, redacted=True)
    plain = StreamDigest("sha256:" + "0" * 64)

    def equal(side: Any, recorded: Path, replayed: Path) -> bool | None:
        proofs = load_proof(recorded), load_proof(replayed)
        return _stream_check("stdout", side, side, *proofs).equal

    assert equal(redacted, covered, covered) is True
    for pair in ((uncovered, covered), (covered, uncovered), (uncovered, uncovered)):
        assert equal(redacted, *pair) is None
        # A proof that could have been emptied cannot say "not redacted" either.
        assert equal(plain, *pair) is None


# -- a broken seal covers nothing and is not an old one -----------------------

BROKEN = ("garbage", "empty", "missing", "not-a-directory")


def _broken(tmp_path: Path, how: str) -> Path:
    capsule = _capsule(tmp_path, "covered")
    dsse = capsule / ".seal" / "manifest.dsse"
    if how == "garbage":
        dsse.write_bytes(b"not an envelope")
    elif how == "empty":
        dsse.write_bytes(b"")
    else:
        dsse.unlink()
    if how == "not-a-directory":
        shutil.rmtree(capsule / ".seal")
        (capsule / ".seal").write_text("x")
    return capsule


def _assert_no_reader_counts_the_proof(capsule: Path, tmp_path: Path) -> None:
    from novafabric.compliance.euaiact import _proof_presence
    from novafabric.trust.capsule_flags import flags_from_capsule

    try:
        assert _checks(capsule)["LLM02"][0] != "pass"
    except CapsuleEntryError:
        pass  # assure refuses the capsule outright
    flags = flags_from_capsule(capsule)
    assert (flags["secret_scan_clean"], flags["redaction_coverage"]) != (True, 1.0)
    assert _proof_presence(capsule) != "present"
    with pytest.raises(Exception):  # noqa: B017, PT011 — refused, whatever it is called
        _export_blob(capsule, tmp_path)
    out = tmp_path / "bundle.zip"
    argv = ["export-evidence", str(capsule), "--key", str(_key(tmp_path)), "-o", str(out)]
    assert runner.invoke(app, argv).exit_code != 0
    assert not out.exists()


@pytest.mark.parametrize("how", BROKEN)
def test_a_broken_seal_covers_nothing(tmp_path: Path, how: str) -> None:
    from novafabric.trust.novaseal.capsule_verify import (
        redaction_proof_not_covered,
        seal_predates_file_digests,
    )

    capsule = _broken(tmp_path, how)
    assert redaction_proof_not_covered(capsule) is True
    assert seal_predates_file_digests(capsule) is False
    assert not any(status == "pass" for status, _ in _checks(capsule).values())
    _assert_no_reader_counts_the_proof(capsule, tmp_path)


@pytest.mark.parametrize("how", ("garbage", "changed-manifest"))
def test_export_blob_refuses_a_broken_seal_even_when_waived(tmp_path: Path, how: str) -> None:
    from novafabric.compliance.export._seal_guard import CapsuleSealInvalidError

    if how == "garbage":
        capsule = _broken(tmp_path, how)
    else:
        capsule = _capsule(tmp_path, "covered")
        manifest = (capsule / "capsule.yaml").read_text()
        (capsule / "capsule.yaml").write_text(manifest + "extra: 1\n")
    with pytest.raises(CapsuleSealInvalidError):
        _export_blob(capsule, tmp_path, allow_unsafe_skips=True)
    assert not (tmp_path / "blobs").exists()

    out = tmp_path / "cli-blobs"
    argv = ["export-blob", "--dest", str(out), "-c", str(capsule), "--key", str(_key(tmp_path))]
    result = runner.invoke(app, [*argv, "--allow-unsafe-skips"])
    assert result.exit_code == 2, result.output
    assert not (out / "export-manifest.json").exists()


@pytest.mark.parametrize("how", ("covered", "unnamed"))
def test_a_proof_replaced_by_a_link_is_counted_by_no_reader(tmp_path: Path, how: str) -> None:
    from novafabric.trust.novaseal.capsule_verify import redaction_proof_not_covered

    capsule = _capsule(tmp_path, how)
    target = tmp_path / "elsewhere.json"
    target.write_bytes((capsule / PROOF).read_bytes())
    (capsule / PROOF).unlink()
    (capsule / PROOF).symlink_to(target)
    assert redaction_proof_not_covered(capsule) is True
    _assert_no_reader_counts_the_proof(capsule, tmp_path)


# -- a seal from before per-file digests, in assure ---------------------------


def test_assure_skips_every_file_check_on_a_pre_digest_seal(tmp_path: Path) -> None:
    covered = _checks(_other(tmp_path, "covered"))
    old = _checks(_pre_digest(tmp_path))
    changed = {k for k in covered if covered[k][0] != old[k][0]}
    assert all(covered[k][0] == "pass" and old[k][0] == "skip" for k in changed)
    assert {"LLM02", "LLM03"} <= changed
    assert old["LLM10"][0] == "pass"  # reads capsule.yaml only
