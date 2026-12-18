"""What a capsule's seal does not cover is not evidence.

A file added or changed after sealing: ``nova assure`` never passes on it, the
readers of ``redaction-proof.json`` do not count it, anything under ``.seal/``
that is not part of the seal is listed, and ``nova verify --strict`` fails.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

pytest.importorskip("fastapi")

import yaml
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from typer.testing import CliRunner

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
    assert f"seal does not cover {name}" in message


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

    monkeypatch.setattr(module, "read_required_capsule_member", spy)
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
