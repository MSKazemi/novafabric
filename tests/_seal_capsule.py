"""Seal an existing capsule directory with a genuine NovaSeal ``.seal/`` (local key, no TSA)."""

from __future__ import annotations

import datetime
import json
from pathlib import Path

import yaml
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

from novafabric.capture.finalize import evidence_digests
from novafabric.trust.novaseal import KeyConfig, NovaSeal


def seal_in_place(cap: Path, work: Path, *, bind_evidence: bool = True) -> None:
    """Seal the capsule (*work* holds the key); with ``bind_evidence`` its manifest names the
    digests of its evidence files, otherwise the seal covers the manifest only."""
    work.mkdir(parents=True, exist_ok=True)
    manifest = yaml.safe_load((cap / "capsule.yaml").read_text())
    if bind_evidence:
        manifest["evidence_digests"] = evidence_digests(cap)
    (cap / "capsule.yaml").write_text(yaml.safe_dump(manifest), encoding="utf-8")
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "measured-comparison-test")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (
        x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
        .public_key(key.public_key()).serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(days=1)).sign(key, hashes.SHA256())
    )
    key_path, cert_path = work / "seal.key", work / "seal.crt"
    key_path.write_bytes(key.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption(),
    ))
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    sealer = NovaSeal(
        config=KeyConfig(profile="local", key_path=str(key_path), cert_path=str(cert_path)),
        tsa_url="", db_path=str(work / "merkle.db"),
    )
    try:
        bundle = sealer.seal(manifest)
    finally:
        # A sqlite3 connection is in a reference cycle: left open, it is closed whenever
        # the cycle collector runs, and removes merkle.db-wal under a later test snapshot.
        sealer._merkle.close()
    seal_dir = cap / ".seal"
    seal_dir.mkdir()
    (seal_dir / "manifest.dsse").write_bytes(bundle.dsse_envelope)
    (seal_dir / "manifest.dsse.tsr").write_bytes(bundle.tsr)
    (seal_dir / "log-entry.json").write_text(json.dumps(bundle.log_entry), encoding="utf-8")
