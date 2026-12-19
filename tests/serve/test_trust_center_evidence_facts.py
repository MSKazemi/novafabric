"""``POST /api/runs/{id}/verify`` reports redaction, recorded inputs and completeness (#271).

Counts and one digest only, never content. The digest and the capsule id the
Trust Center shows are the ones found in an exported Evidence Bundle.
"""

from __future__ import annotations

import hashlib
import json
import sys
import zipfile
from pathlib import Path
from typing import Any

import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from typer.testing import CliRunner

pytest.importorskip("fastapi")

from fastapi.testclient import TestClient  # noqa: E402
from tests.seal.test_uncovered_evidence import _captured, _seal  # noqa: E402

from novafabric.capture.orchestrator import CaptureOrchestrator  # noqa: E402
from novafabric.cli.main import app as cli_app  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "test-token-1234567890abcdef"
HEADERS = {"host": "127.0.0.1:4321", "Authorization": f"Bearer {TOKEN}"}
runner = CliRunner()


@pytest.fixture
def capsule(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A capsule written and sealed by the real capture path."""
    home = tmp_path / "nf"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_SEAL_CONFIG", raising=False)
    assert runner.invoke(cli_app, ["seal", "init", "--home", str(home)]).exit_code == 0
    orch = CaptureOrchestrator(base_dir=tmp_path / "runs")
    path = orch.run(command=[sys.executable, "-c", "print('hi')"]).capsule_dir
    assert (path / ".seal").is_dir()
    return path


def _verify(capsule: Path, tmp_path: Path) -> dict[str, Any]:
    app = create_app(
        token=TOKEN, capsule_dir=capsule.parent, db_path=tmp_path / "r.db", static_dir=None
    )
    with TestClient(app) as client:
        response = client.post(f"/api/runs/{capsule.name}/verify", headers=HEADERS)
    assert response.status_code == 200, response.text
    return response.json()  # type: ignore[no-any-return]


def _sha(data: bytes) -> str:
    return f"sha256:{hashlib.sha256(data).hexdigest()}"


def test_the_route_reports_the_three_facts(capsule: Path, tmp_path: Path) -> None:
    (capsule / "inputs" / "added.txt").write_text("after sealing\n")
    body = _verify(capsule, tmp_path)
    proof = json.loads((capsule / "redaction-proof.json").read_text())
    assert body["redaction_proof"] == {
        "present": True,
        "usable": True,
        "sha256": _sha((capsule / "redaction-proof.json").read_bytes()),
        "findings_total": len(proof["findings"]),
        "unsafe_skips": len(proof.get("unsafe_skips", [])),
    }
    assert body["recorded_inputs"]["input_files"] == 1
    assert body["recorded_inputs"]["asset_records"] >= 0
    assert body["capture_incomplete"] is None
    # Nothing capture itself writes after sealing: only the file added here.
    assert body["not_covered_by_seal"] == ["inputs/added.txt"]


def test_a_proof_added_after_sealing_is_never_a_covered_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The signed manifest names the proof, so the seal fails and lists it as unsealed."""
    monkeypatch.setenv("NOVAFABRIC_HOME", str(tmp_path / "nf"))
    monkeypatch.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(tmp_path / "audit.jsonl"))
    monkeypatch.delenv("NOVAFABRIC_SEAL_CONFIG", raising=False)
    capsule = _captured(tmp_path)
    proof = capsule / "redaction-proof.json"
    content = proof.read_bytes()
    proof.unlink()
    _seal(capsule, tmp_path)
    proof.write_bytes(content)

    body = _verify(capsule, tmp_path)

    assert body["valid"] is False
    # Not in not_covered_by_seal: a reader of that list alone would call it covered.
    assert proof.name in body["unsealed_refs"], body


def test_a_removed_proof_is_reported_absent_and_fails(capsule: Path, tmp_path: Path) -> None:
    (capsule / "redaction-proof.json").unlink()
    body = _verify(capsule, tmp_path)
    assert body["valid"] is False
    assert body["redaction_proof"]["present"] is False
    assert body["redaction_proof"]["sha256"] is None
    assert "evidence file missing: redaction-proof.json" in body["binding_errors"]


def test_a_link_in_place_of_the_proof_is_not_followed(capsule: Path, tmp_path: Path) -> None:
    outside = tmp_path / "outside.json"
    outside.write_text('{"findings": []}')
    (capsule / "redaction-proof.json").unlink()
    (capsule / "redaction-proof.json").symlink_to(outside)
    app = create_app(
        token=TOKEN, capsule_dir=capsule.parent, db_path=tmp_path / "r.db", static_dir=None
    )
    with TestClient(app) as client:
        response = client.post(f"/api/runs/{capsule.name}/verify", headers=HEADERS)
    assert response.status_code == 403  # the run is refused before anything is read


def test_the_digest_and_capsule_id_are_the_exported_ones(
    capsule: Path, tmp_path: Path
) -> None:
    body = _verify(capsule, tmp_path)
    pem = tmp_path / "signing.pem"
    pem.write_bytes(
        Ed25519PrivateKey.generate().private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    bundle = tmp_path / "bundle.zip"
    result = runner.invoke(
        cli_app, ["export-evidence", str(capsule), "--key", str(pem), "-o", str(bundle)]
    )
    assert result.exit_code == 0, result.output
    with zipfile.ZipFile(bundle) as archive:
        names = archive.namelist()
        [proof] = [n for n in names if n.endswith("redaction-proof.json") and "schemas" not in n]
        [entry] = [n for n in names if n.endswith(".seal/log-entry.json")]
        assert _sha(archive.read(proof)) == body["redaction_proof"]["sha256"]
        assert json.loads(archive.read(entry))["entry"]["capsule_id"] == body["capsule_id"]
