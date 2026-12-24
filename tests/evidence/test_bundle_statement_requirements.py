"""What a verified Evidence Bundle must carry, per ``VERIFIER_INSTRUCTIONS`` steps 4-5."""

from __future__ import annotations

import hashlib
import json
import sys
import zipfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from novafabric.capture.orchestrator import CaptureOrchestrator
from novafabric.evidence import bundle as bundle_mod
from novafabric.evidence import bundle_verify
from novafabric.evidence.bundle import EvidenceBundleBuilder, _canonical_manifest_hash
from novafabric.evidence.bundle_verify import (
    BundleVerification,
    load_trusted_public_keys,
    verify_bundle_archive,
)
from novafabric.evidence.signing import LocalSigner, generate_keypair

Edit = Callable[[dict[str, Any], dict[str, bytes]], None]


def _capsule(root: Path, name: str) -> Path:
    return (
        CaptureOrchestrator(base_dir=root / f"runs-{name}")
        .run(command=[sys.executable, "-c", f"print({name!r})"])
        .capsule_dir
    )


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    root = tmp_path_factory.mktemp("bundle-statements")
    mp = pytest.MonkeyPatch()
    mp.setenv("NOVAFABRIC_HOME", str(root / "home"))
    mp.setenv("NOVAFABRIC_AUDIT_LOG_PATH", str(root / "home" / "audit.jsonl"))
    for name in ("NOVAFABRIC_SEAL_CONFIG", "NOVAFABRIC_SEAL_DB_PATH", "NOVAFABRIC_CAPSULE_DIR"):
        mp.delenv(name, raising=False)
    try:
        cap_a, cap_b = _capsule(root, "a"), _capsule(root, "b")
        priv, pub = generate_keypair(root / "keys")
        signer = LocalSigner(priv)
        # Without a members statement, so that only the per-statement checks decide.
        mp.setattr(bundle_mod.EvidenceBundleBuilder, "_SIGN_MEMBERS", False)
        a = EvidenceBundleBuilder(cap_a, signer, root / "a.zip").build()
        b = EvidenceBundleBuilder(cap_b, signer, root / "b.zip").build()
    finally:
        mp.undo()
    return {"root": root, "a": a, "b": b, "trusted": load_trusted_public_keys(pub)}


def _members(path: Path) -> dict[str, bytes]:
    with zipfile.ZipFile(path) as zf:
        return {n: zf.read(n) for n in zf.namelist()}


def _rewrite(src: Path, dst: Path, edit: Edit) -> Path:
    members = _members(src)
    manifest = json.loads(members.pop("manifest.json"))
    edit(manifest, members)
    manifest["artifacts"] = [a for a in manifest["artifacts"] if a["path"] in members]
    for art in manifest["artifacts"]:
        art["sha256"] = "sha256:" + hashlib.sha256(members[art["path"]]).hexdigest()
    manifest["manifest_hash"] = _canonical_manifest_hash(manifest)
    with zipfile.ZipFile(dst, "w") as zf:
        zf.writestr("manifest.json", json.dumps(manifest))
        for name, data in members.items():
            zf.writestr(name, data)
    return dst


def _verify(path: Path, trusted: list[bytes]) -> BundleVerification:
    with zipfile.ZipFile(path) as zf:
        return verify_bundle_archive(zf, trusted_public_pems=trusted)


def test_the_unedited_bundle_passes(built: dict[str, Any]) -> None:
    outcome = _verify(built["a"], built["trusted"])
    assert outcome.ok, outcome.problems()


@pytest.mark.parametrize("kept", ["redaction", "lineage"])
def test_a_run_statement_is_required(built: dict[str, Any], kept: str) -> None:
    def edit(manifest: dict[str, Any], members: dict[str, bytes]) -> None:
        envelope = f"attestations/{kept}.intoto.json"
        manifest["attestations"] = [a for a in manifest["attestations"] if a["path"] == envelope]
        manifest["signatures"] = [
            s for s in manifest["signatures"] if s["envelope_path"] == envelope
        ]
        del manifest["subject"]
        for name in list(members):
            if name.startswith("run-capsule/") or (
                name.startswith(("attestations/", "signatures/"))
                and not Path(name).name.startswith(f"{kept}.")
            ):
                del members[name]

    out = _rewrite(built["a"], built["root"] / f"only-{kept}.zip", edit)
    outcome = _verify(out, built["trusted"])

    assert not outcome.ok
    assert any("no verified run attestation" in p for p in outcome.problems())


def test_a_redaction_statement_matches_the_bundled_proof(built: dict[str, Any]) -> None:
    other = _members(built["b"])
    other_manifest = json.loads(other["manifest.json"])
    envelope = "attestations/redaction.intoto.json"

    def edit(manifest: dict[str, Any], members: dict[str, bytes]) -> None:
        for name in (envelope, "signatures/redaction.sig"):
            members[name] = other[name]
        entry = next(a for a in other_manifest["attestations"] if a["path"] == envelope)
        manifest["attestations"] = [
            entry if a["path"] == envelope else a for a in manifest["attestations"]
        ]

    out = _rewrite(built["a"], built["root"] / "other-redaction.zip", edit)
    outcome = _verify(out, built["trusted"])

    assert not outcome.ok
    assert any("redaction-proof.json" in p for p in outcome.problems())


@pytest.mark.parametrize(
    ("proof", "digest", "matches"),
    [
        (b'{"chain_hash": "sha256:ab"}', "ab", True),
        (b"{}", "", False),
        (b'{"chain_hash": null}', "", False),
        (b'{"chain_hash": ""}', "", False),
        (b'{"chain_hash": "sha256:"}', "", False),
        (b'{"chain_hash": 7}', "7", False),
    ],
)
def test_a_proof_without_a_chain_hash_matches_no_digest(
    proof: bytes, digest: str, matches: bool
) -> None:
    name = "run-capsule/redaction-proof.json"
    statement = {
        "predicateType": bundle_verify.PREDICATE_REDACTION,
        "subject": [{"name": name, "digest": {"sha256": digest}}],
    }

    problem = bundle_verify._content_problem(
        statement, {name}, lambda _: proof, lambda _: [proof], [], {}
    )

    assert (problem == "") is matches, problem
