"""Energy receipts + court-admissibility binding in Evidence Bundles.

Slice 1 (ADR-0093 A3): when a capsule carries `energy-receipts.jsonl`, the
Evidence Bundle gains a signed energy attestation.
Slice 2 (ADR-0095 C2): `with_custody` embeds the chain-of-custody +
self-authentication blocks into the manifest, covered by `manifest_hash`.
"""

from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

import jsonschema

from novafabric.audit._log import AuditLog
from novafabric.audit._models import AuditEventType
from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.energy._attribution import attest_capsule, write_receipts
from novafabric.evidence.admissibility import Custodian
from novafabric.evidence.bundle import PREDICATE_ENERGY, EvidenceBundleBuilder
from novafabric.evidence.signing import LocalSigner, generate_keypair

_SCHEMA = json.loads(
    (
        Path(__file__).parents[2]
        / "src/novafabric/schemas/evidence-bundle.schema.json"
    ).read_text()
)


def _capsule(tmp_path: Path, *, with_energy: bool) -> Path:
    cap = CaptureOrchestrator(base_dir=tmp_path / "runs").run(
        command=[sys.executable, "-c", "pass"]
    ).capsule_dir
    if with_energy:
        write_receipts(
            cap, attest_capsule(cap, rapl_base=tmp_path / "no-rapl", node_id="t")
        )
    return cap


def _signer(tmp_path: Path) -> LocalSigner:
    priv, _ = generate_keypair(tmp_path / "keys")
    return LocalSigner(priv)


def _manifest(zip_path: Path) -> dict:
    with zipfile.ZipFile(zip_path) as zf:
        return json.loads(zf.read("manifest.json"))


def test_bundle_includes_energy_attestation_when_receipts_present(tmp_path):
    cap = _capsule(tmp_path, with_energy=True)
    out = tmp_path / "e.zip"
    EvidenceBundleBuilder(cap, _signer(tmp_path), out).build()

    manifest = _manifest(out)
    predicate_types = [a["predicate_type"] for a in manifest["attestations"]]
    assert PREDICATE_ENERGY in predicate_types
    jsonschema.validate(manifest, _SCHEMA, format_checker=jsonschema.FormatChecker())


def test_bundle_has_no_energy_attestation_without_receipts(tmp_path):
    cap = _capsule(tmp_path, with_energy=False)
    out = tmp_path / "n.zip"
    EvidenceBundleBuilder(cap, _signer(tmp_path), out).build()

    manifest = _manifest(out)
    predicate_types = [a["predicate_type"] for a in manifest["attestations"]]
    assert PREDICATE_ENERGY not in predicate_types
    jsonschema.validate(manifest, _SCHEMA, format_checker=jsonschema.FormatChecker())


def test_bundle_with_custody_embeds_admissibility_block(tmp_path):
    cap = _capsule(tmp_path, with_energy=False)
    # an audit entry so the chain of custody has a witnessed event
    audit = tmp_path / "audit.jsonl"
    AuditLog(audit).append(
        AuditEventType.EVIDENCE_EXPORT, "alice@corp", cap.name, {"step": "captured"}
    )
    out = tmp_path / "c.zip"
    EvidenceBundleBuilder(
        cap,
        _signer(tmp_path),
        out,
        with_custody=True,
        custodian=Custodian(identity="alice@corp", provenance="oidc"),
        audit_log_path=audit,
    ).build()

    manifest = _manifest(out)
    assert "chain_of_custody" in manifest
    assert "admissibility_status" in manifest
    assert (
        manifest["self_authentication"]["certification"]["signature_verifies"] is True
    )
    # additive: the manifest still validates against the bundle schema
    jsonschema.validate(manifest, _SCHEMA, format_checker=jsonschema.FormatChecker())


def test_default_bundle_has_no_custody_block(tmp_path):
    cap = _capsule(tmp_path, with_energy=False)
    out = tmp_path / "d.zip"
    EvidenceBundleBuilder(cap, _signer(tmp_path), out).build()
    manifest = _manifest(out)
    assert "chain_of_custody" not in manifest
    jsonschema.validate(manifest, _SCHEMA, format_checker=jsonschema.FormatChecker())


def test_custody_of_a_bundled_renamed_capsule_passes_the_check(tmp_path):
    from mcp_evidence_server.conftest import seal

    from novafabric.evidence.admissibility import reverify_admissibility

    cap = _capsule(tmp_path, with_energy=False)
    seal(cap, tmp_path / "seal-work")
    renamed = cap.rename(tmp_path / "my-run")
    audit = tmp_path / "audit.jsonl"
    # Filed under the folder name by an earlier release: not known to be this run's.
    AuditLog(audit).append(AuditEventType.CAPSULE_REWRITE, "op", "my-run", {})
    signer = _signer(tmp_path)
    out = tmp_path / "r.zip"
    EvidenceBundleBuilder(
        renamed, signer, out, with_custody=True,
        custodian=Custodian(identity="alice@corp", provenance="oidc"), audit_log_path=audit,
    ).build()

    manifest = _manifest(out)
    jsonschema.validate(manifest, _SCHEMA, format_checker=jsonschema.FormatChecker())
    coc = manifest["chain_of_custody"]
    assert [e["event"] for e in coc["custody_events"]] == ["policy.allow"]
    assert [e["event"] for e in coc["unattributed_events"]] == ["capsule.rewrite"]
    result = reverify_admissibility(
        manifest, capsule_dir=renamed, trusted_public_pem=signer.public_pem,
        audit_log_path=audit, timestamp_ok=True,
    )
    assert result.status == "self-authenticating", result.reasons
