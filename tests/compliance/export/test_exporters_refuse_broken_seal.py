"""Exporters that cite or carry a seal verify it first.

Each refusal has a control: the same export of the intact capsule succeeds.
"""

from __future__ import annotations

import base64
import functools
import hashlib
import json
from collections.abc import Callable
from pathlib import Path

import pytest
import yaml
from _adverse_action_capsule import make_capsule as make_credit_capsule
from _cat_capsule import make_capsule as make_cat_capsule
from seal._x509_pki import make_pki
from typer.testing import CliRunner

from novafabric.cli.main import app
from novafabric.compliance.export import _seal_guard
from novafabric.compliance.export._seal_guard import CapsuleSealInvalidError
from novafabric.compliance.export.finance.adverse_action import build_adverse_action_pack
from novafabric.compliance.export.finance.adverse_action_collect import (
    CorruptCapsuleError,
    collect_capsule_facts,
)
from novafabric.compliance.export.finance.cat_collect import collect_trail_facts
from novafabric.compliance.export.finance.cat_trail import build_cat_trail
from novafabric.compliance.export.ro_crate import export_ro_crate
from novafabric.evidence.c2pa_exporter import C2PAManifestExporter, export_c2pa
from novafabric.trust.novaseal.capsule_verify import SealVerdict


def _break_signature(cap: Path) -> None:
    path = cap / ".seal" / "manifest.dsse"
    envelope = json.loads(path.read_text())
    signature = bytearray(base64.b64decode(envelope["signatures"][0]["sig"]))
    signature[-1] ^= 1
    envelope["signatures"][0]["sig"] = base64.b64encode(bytes(signature)).decode()
    path.write_text(json.dumps(envelope))


def _seal_row(cap: Path) -> str:
    pack = build_adverse_action_pack(collect_capsule_facts(cap))
    return next(row.status for row in pack.rows if row.key == "seal")


def test_adverse_action_completes_the_seal_row_only_for_a_seal_that_verifies(
    tmp_path: Path,
) -> None:
    cap = make_credit_capsule(tmp_path)
    assert _seal_row(cap) == "complete"
    _break_signature(cap)
    with pytest.raises(CapsuleSealInvalidError, match="signature_invalid"):
        collect_capsule_facts(cap)


def test_adverse_action_seal_that_binds_no_files_is_partial(tmp_path: Path) -> None:
    calls = [{"model_call_id": "c1"}]
    assert _seal_row(make_credit_capsule(tmp_path, calls=calls, bind=False)) == "partial"


def test_cat_trail_refuses_a_seal_that_does_not_verify(tmp_path: Path) -> None:
    cap = make_cat_capsule(tmp_path)
    trail = build_cat_trail(collect_trail_facts(cap))
    assert trail.seal_ref == ".seal/manifest.dsse"
    assert "presence only" not in trail.seal_hint
    _break_signature(cap)
    with pytest.raises(CapsuleSealInvalidError, match="signature_invalid"):
        collect_trail_facts(cap)


@pytest.mark.parametrize(
    "export",
    [export_c2pa, functools.partial(export_ro_crate, allow_unsafe_skips=True)],
    ids=["c2pa", "ro-crate"],
)
def test_provenance_export_refuses_a_seal_that_does_not_verify(
    tmp_path: Path, export: Callable[[Path, Path], object]
) -> None:
    cap = make_cat_capsule(tmp_path)
    export(cap, tmp_path / "intact.out")
    assert (tmp_path / "intact.out").is_file()
    _break_signature(cap)
    with pytest.raises(CapsuleSealInvalidError):
        export(cap, tmp_path / "broken.out")
    assert not (tmp_path / "broken.out").exists()


@pytest.mark.parametrize(
    "export",
    [
        collect_capsule_facts,
        collect_trail_facts,
        lambda cap: export_c2pa(cap, cap.parent / "gate.c2pa"),
        # No redaction proof in this capsule; the seal is what is under test.
        lambda cap: export_ro_crate(cap, cap.parent / "gate.zip", allow_unsafe_skips=True),
    ],
    ids=["adverse-action", "cat", "c2pa", "ro-crate"],
)
def test_every_export_refusal_comes_from_the_shared_seal_guard(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    export: Callable[[Path], object],
) -> None:
    cap = make_cat_capsule(tmp_path) if export is collect_trail_facts else None
    cap = cap or make_credit_capsule(tmp_path)
    export(cap)  # the control: the intact capsule is exported
    monkeypatch.setattr(
        _seal_guard,
        "capsule_seal_verdict",
        lambda capsule_dir, **_: SealVerdict("invalid", "seal_failed"),
    )
    with pytest.raises(CapsuleSealInvalidError, match="seal_failed"):
        export(cap)


@pytest.mark.parametrize("command", ["export-adverse-action", "export-cat"])
def test_finance_export_cli_refuses_a_broken_seal_without_a_traceback(
    tmp_path: Path, command: str
) -> None:
    cap = make_credit_capsule(tmp_path) if command == "export-adverse-action" else (
        make_cat_capsule(tmp_path)
    )
    _break_signature(cap)
    out = tmp_path / "out.json"
    result = CliRunner().invoke(app, [command, "--run-id", str(cap), "--out", str(out)])
    assert result.exit_code == 2, result.output
    assert isinstance(result.exception, SystemExit), result.output
    assert "signature_invalid" in " ".join(result.output.split())
    assert not out.exists()


@pytest.mark.parametrize("command", ["export-c2pa", "export-rocrate"])
def test_provenance_export_cli_refuses_without_a_traceback(tmp_path: Path, command: str) -> None:
    cap = make_cat_capsule(tmp_path)
    _break_signature(cap)
    out = tmp_path / "out"
    result = CliRunner().invoke(app, [command, str(cap), "--output", str(out)])
    assert result.exit_code == 1, result.output
    assert isinstance(result.exception, SystemExit), result.output
    assert not out.exists()


@pytest.mark.parametrize("route", ["rocrate", "c2pa"])
def test_serve_export_answers_409_for_a_seal_that_does_not_verify(
    tmp_path: Path, route: str
) -> None:
    pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from novafabric.serve.app import create_app

    base = tmp_path / "runs"
    cap = make_cat_capsule(base)
    client = TestClient(
        create_app(
            token="test-token-1234567890abcdef",
            capsule_dir=base,
            db_path=tmp_path / "registry.db",
            static_dir=None,
        )
    )
    headers = {"host": "127.0.0.1:4321", "Authorization": "Bearer test-token-1234567890abcdef"}
    url = f"/api/compliance/export/{route}"
    # No redaction proof in this capsule; only the crate route reads the waiver.
    body = {"run_id": cap.name, "allow_unsafe_skips": True}
    with client:
        intact = client.post(url, json=body, headers=headers)
        assert intact.status_code == 200, intact.text
        _break_signature(cap)
        refused = client.post(url, json=body, headers=headers)
    assert refused.status_code == 409, refused.text
    assert str(tmp_path) not in refused.text


_EXPORTS: dict[str, Callable[[Path], object]] = {
    "adverse-action": collect_capsule_facts,
    "cat": collect_trail_facts,
    "c2pa": lambda cap: export_c2pa(cap, cap.parent / "out.c2pa"),
    # These capsules hold no redaction proof; the seal is what is under test.
    "ro-crate": lambda cap: export_ro_crate(
        cap, cap.parent / "out.zip", allow_unsafe_skips=True
    ),
}
_REFUSALS = (CapsuleSealInvalidError, CorruptCapsuleError)


def _capsule_for(name: str, root: Path) -> Path:
    if name == "adverse-action":
        return make_credit_capsule(root, calls=[{"model_call_id": "c1"}])
    return make_cat_capsule(root)


def _edit_evidence(cap: Path, *, redigest: bool) -> None:
    """Edit a sealed record file; with *redigest*, make ``capsule.yaml`` agree with it."""
    path = cap / "model-calls.jsonl"
    path.write_text(path.read_text() + '{"model_call_id": "added"}\n')
    if redigest:
        manifest = yaml.safe_load((cap / "capsule.yaml").read_text())
        data = path.read_bytes()
        manifest["evidence_digests"]["model-calls.jsonl"] = {
            "sha256": "sha256:" + hashlib.sha256(data).hexdigest()
        }
        (cap / "capsule.yaml").write_text(yaml.safe_dump(manifest))


@pytest.mark.parametrize("redigest", [False, True], ids=["edited", "redigested"])
@pytest.mark.parametrize("name", list(_EXPORTS))
def test_export_refuses_an_edited_evidence_file(
    tmp_path: Path, name: str, redigest: bool
) -> None:
    cap = _capsule_for(name, tmp_path)
    _edit_evidence(cap, redigest=redigest)
    with pytest.raises(_REFUSALS):
        _EXPORTS[name](cap)


@pytest.mark.parametrize("name", list(_EXPORTS))
def test_export_refuses_a_signer_the_pinned_ca_did_not_issue(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    pki = make_pki("pinned")
    (tmp_path / "ca.pem").write_bytes(pki.intermediate.cert_pem + pki.root.cert_pem)
    (tmp_path / "seal.key").write_bytes(pki.leaf.key_pem)
    (tmp_path / "seal.crt").write_bytes(pki.leaf.cert_pem)
    config = tmp_path / "novaseal.yaml"
    config.write_text(
        f"profile: local\nkey_path: {tmp_path / 'seal.key'}\n"
        f"cert_path: {tmp_path / 'seal.crt'}\nca_bundle: {tmp_path / 'ca.pem'}\n"
    )
    cap = _capsule_for(name, tmp_path / "runs")  # sealed with a key of its own
    monkeypatch.setenv("NOVAFABRIC_SEAL_CONFIG", str(config))
    with pytest.raises(_REFUSALS):
        _EXPORTS[name](cap)


def test_the_c2pa_builder_refuses_a_broken_seal_and_builds_for_an_unsealed_capsule(
    tmp_path: Path,
) -> None:
    """Capture builds the manifest before it seals, so an unsealed capsule must build."""
    broken = make_cat_capsule(tmp_path / "broken")
    _break_signature(broken)
    for call in (
        lambda: C2PAManifestExporter().build_manifest(broken),
        lambda: C2PAManifestExporter().export(broken, tmp_path / "out.c2pa"),
    ):
        with pytest.raises(CapsuleSealInvalidError):
            call()
    assert not (tmp_path / "out.c2pa").exists()

    unsealed = make_cat_capsule(tmp_path / "unsealed", seal=False)
    document = C2PAManifestExporter().build_manifest(unsealed)
    ((manifest_id, entry),) = document["manifests"].items()
    assert document["active_manifest"] == manifest_id
    assert entry["title"] == "01RUNCAT"
    assertions = {a["label"]: a["data"] for a in entry["assertions"]}
    assert assertions["c2pa.metadata"].pop("xmp:CreateDate")
    assert assertions == {
        "c2pa.ai.generated": {"value": True},
        "c2pa.metadata": {"dc:title": "01RUNCAT", "dc:format": "application/json"},
        "novafabric.run": {
            "run_id": "01RUNCAT",
            "model": "order-router-v2",
            "provider": "openai",
            "created_at": "2026-09-01T10:00:00Z",
            "status": "success",
            "novafabric_version": "unknown",
        },
    }
