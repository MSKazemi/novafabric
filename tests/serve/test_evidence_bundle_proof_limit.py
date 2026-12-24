"""A shared server limits the redaction proof inside a bundle it verifies (ADR-0339)."""

from __future__ import annotations

import json
import sys
import tracemalloc
import zipfile
from pathlib import Path
from typing import Any

import pytest
from _sealed_capsule import seal_home
from assurance_challenge import corpus

pytest.importorskip("fastapi")
from fastapi.testclient import TestClient  # noqa: E402

from novafabric.capture.orchestrator import CaptureOrchestrator  # noqa: E402
from novafabric.diff._engine import ReadLimits  # noqa: E402
from novafabric.evidence.bundle import EvidenceBundleBuilder  # noqa: E402
from novafabric.evidence.bundle_verify import BundleTooLargeError  # noqa: E402
from novafabric.evidence.signing import LocalSigner, generate_keypair  # noqa: E402
from novafabric.serve import evidence_verify  # noqa: E402
from novafabric.serve.app import create_app  # noqa: E402

TOKEN = "bundle-proof-token-0123456789abcdefABCDEF"
AUTH = {"Authorization": f"Bearer {TOKEN}"}
LIMIT = 20_000
MEMBER = "run-capsule/redaction-proof.json"


@pytest.fixture
def evidence(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A home whose evidence directory holds ``big.zip`` with a padded proof."""
    home = tmp_path / "home"
    monkeypatch.setenv("NOVAFABRIC_HOME", str(home))
    capsule = (
        CaptureOrchestrator(base_dir=tmp_path / "runs")
        .run(command=[sys.executable, "-c", "print('hi')"])
        .capsule_dir
    )
    proof = json.loads((capsule / "redaction-proof.json").read_text())
    proof["pad"] = "x" * 100_000
    (capsule / "redaction-proof.json").write_text(json.dumps(proof))
    private, _public = generate_keypair(tmp_path / "keys")
    (home / "evidence").mkdir(parents=True)
    EvidenceBundleBuilder(capsule, LocalSigner(private), home / "evidence" / "big.zip").build()
    return tmp_path


@pytest.fixture
def proof_bytes(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """Bytes inflated from the proof member of any archive."""
    read_bytes = {"total": 0}
    read = zipfile.ZipExtFile.read

    def counted(self: Any, n: int = -1) -> bytes:
        data = read(self, n)
        if self.name == MEMBER:
            read_bytes["total"] += len(data)
        return data

    monkeypatch.setattr(zipfile.ZipExtFile, "read", counted)
    return read_bytes


def _client(tmp_path: Path, **kwargs: Any) -> TestClient:
    app = create_app(
        token=TOKEN, capsule_dir=tmp_path / "runs", db_path=tmp_path / "registry.db", **kwargs
    )
    return TestClient(app, base_url="http://127.0.0.1")


def test_verify_refuses_a_bundle_whose_proof_is_over_the_limit_unread(
    evidence: Path, proof_bytes: dict[str, int]
) -> None:
    with _client(evidence, loopback_bind=True, max_diff_bytes=LIMIT) as client:
        response = client.post("/api/evidence/big/verify", headers=AUTH)
    assert response.status_code == 413, response.text
    assert "--max-diff-bytes" in response.json()["detail"]
    assert "redaction-proof.json" in response.json()["detail"]
    assert proof_bytes["total"] == 0


@pytest.mark.parametrize(
    "route", ["/api/evidence", "/api/evidence/big", "/api/reports/evidence-inventory"]
)
def test_the_listed_verdict_does_not_load_a_proof_over_the_limit(
    evidence: Path, proof_bytes: dict[str, int], route: str
) -> None:
    with _client(evidence, loopback_bind=True, max_diff_bytes=LIMIT) as client:
        response = client.get(route, headers=AUTH)
    assert response.status_code == 200, response.text
    body = response.json()
    row = body["bundles"][0] if "bundles" in body else body["rows"][0] if "rows" in body else body
    assert row["verified"] is False
    assert proof_bytes["total"] == 0


def test_a_local_server_with_no_limit_set_verifies_a_large_proof(evidence: Path) -> None:
    with _client(evidence, loopback_bind=True) as client:
        response = client.post("/api/evidence/big/verify", headers=AUTH)
    assert response.status_code == 200, response.text
    assert response.json()["valid"] is True, response.text


@pytest.mark.parametrize(
    ("member", "limit"),
    [("capsule.yaml", "max_diff_manifest_bytes"), (".seal/manifest.dsse", "max_diff_bytes")],
)
def test_verify_refuses_a_bundle_whose_capture_record_is_over_the_limit_unread(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, member: str, limit: str
) -> None:
    """Both are loaded whole to see whether the capture finished."""
    seal_home(tmp_path / "home", monkeypatch)
    capsule = tmp_path / "runs" / "run-sealed"
    manifest = {**corpus.manifest(), "pad": "x" * 100_000}
    corpus.seal(capsule, corpus.write(capsule, corpus.files(), manifest))
    private, _public = generate_keypair(tmp_path / "keys")
    (tmp_path / "home" / "evidence").mkdir(parents=True)
    out = tmp_path / "home" / "evidence" / "big.zip"
    EvidenceBundleBuilder(capsule, LocalSigner(private), out).build()

    read_bytes = {"total": 0}
    read = zipfile.ZipExtFile.read

    def counted(self: Any, n: int = -1) -> bytes:
        data = read(self, n)
        if self.name == f"run-capsule/{member}":
            read_bytes["total"] += len(data)
        return data

    monkeypatch.setattr(zipfile.ZipExtFile, "read", counted)
    with _client(tmp_path, loopback_bind=True, **{limit: LIMIT}) as client:
        response = client.post("/api/evidence/big/verify", headers=AUTH)
    assert response.status_code == 413, response.text
    assert member in response.json()["detail"]
    assert read_bytes["total"] == 0


def test_the_declared_size_is_checked_before_any_proof_is_inflated(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, proof_bytes: dict[str, int]
) -> None:
    """MCP ``verify_bundle`` and the dashboard share this path."""
    archive = tmp_path / "big.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("manifest.json", "{}")
        zf.writestr(MEMBER, json.dumps({"pad": "x" * 10_000}))
    monkeypatch.setattr(evidence_verify, "MAX_VERIFY_UNCOMPRESSED_BYTES", 1_000)

    with archive.open("rb") as handle, pytest.raises(BundleTooLargeError):
        evidence_verify.verify_bundle_handle(
            handle,
            trusted_public_pems=[],
            tsa_chain_check=lambda _token, _data: None,
            proof_limits=ReadLimits(1_000_000, 1_000_000, 1_000_000, 100, 100),
        )
    assert proof_bytes["total"] == 0


def test_a_member_that_understates_its_size_is_not_inflated_whole(tmp_path: Path) -> None:
    """``zf.read`` inflates the whole stream and only then cuts it to the declared size."""
    real, told = 40 * 1024 * 1024, 10
    lying = (MEMBER, "attestations/run.intoto.json", "signatures/run.cert")
    manifest = {
        "attestations": [{"path": lying[1]}],
        "signatures": [{"envelope_path": lying[1], "certificate_path": lying[2]}],
    }
    archive = tmp_path / "lying.zip"
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest))
        zf.writestr("manifest.dsse.tsr", b"token")
        for name in lying:
            zf.writestr(name, b" " * real)
    raw = bytearray(archive.read_bytes())
    with zipfile.ZipFile(archive) as zf:
        for name in lying:  # the size in both headers: offset 22 local, 24 central
            info = zf.getinfo(name)
            central = raw.rindex(name.encode()) - 46
            for at in (info.header_offset + 22, central + 24):
                assert raw[at : at + 4] == real.to_bytes(4, "little")
                raw[at : at + 4] = told.to_bytes(4, "little")
    archive.write_bytes(bytes(raw))

    tracemalloc.start()
    try:
        with archive.open("rb") as handle:
            check = evidence_verify.verify_bundle_handle(
                handle,
                trusted_public_pems=[],
                tsa_chain_check=lambda _token, _data: None,
                proof_limits=ReadLimits(1_000_000, 1_000_000, 1_000_000, 100, 100),
            )
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()

    assert not check.ok
    assert peak < 8 * 1024 * 1024, peak
